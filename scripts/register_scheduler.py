#!/usr/bin/env python3
"""Run registrations on an interval, hot-loading prefs from panel_state.json.

Usage:
  .venv/bin/python scripts/register_scheduler.py
  INTERVAL_SEC=1800 JITTER_SEC=300 MAX_RUNS=0 EXTRA=1 \\
    .venv/bin/python scripts/register_scheduler.py

Stop:
  kill $(cat logs/register_every_30m.pid)
"""

from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "logs"
PID_FILE = LOG_DIR / "register_every_30m.pid"
STATUS_FILE = LOG_DIR / "scheduler_status.json"
PANEL_STATE_FILE = ROOT / "panel_state.json"
SCHED_LOG = LOG_DIR / "scheduler.log"
STOP_FLAG = LOG_DIR / "scheduler.stop"

MAX_RUNS = int(os.environ.get("MAX_RUNS", "0"))  # 0=forever

_current_proc: subprocess.Popen | None = None
_state: dict = {
    "running": True,
    "phase": "starting",
    "run_n": 0,
    "last_rc": None,
    "last_run_log": None,
    "last_started_at": None,
    "last_finished_at": None,
    "next_run_at": None,
    "sleep_sec": None,
    "message": "",
    "pid": os.getpid(),
}


def ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = f"[{ts()}] {msg}"
    print(line, flush=True)
    with SCHED_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def write_status(**kwargs) -> None:
    _state.update(kwargs)
    _state["updated_at"] = iso_now()
    _state["pid"] = os.getpid()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    STATUS_FILE.write_text(json.dumps(_state, ensure_ascii=False, indent=2), encoding="utf-8")


def load_prefs() -> dict:
    """Hot-load scheduler prefs each cycle.

    Priority: panel_state.json > process env > defaults.
    """
    st: dict = {}
    if PANEL_STATE_FILE.is_file():
        try:
            st = json.loads(PANEL_STATE_FILE.read_text(encoding="utf-8")) or {}
        except Exception as e:
            log(f"warn: read panel_state failed: {e}")
            st = {}

    def pick_int(key: str, env_key: str, default: int) -> int:
        if key in st and st.get(key) is not None and str(st.get(key)).strip() != "":
            try:
                return int(st.get(key))
            except Exception:
                pass
        if os.environ.get(env_key):
            try:
                return int(os.environ.get(env_key) or default)
            except Exception:
                pass
        return default

    interval = max(60, pick_int("interval_sec", "INTERVAL_SEC", 1800))
    jitter = max(0, pick_int("jitter_sec", "JITTER_SEC", 300))
    extra = max(1, pick_int("extra", "EXTRA", 1))
    threads = min(10, max(1, pick_int("threads", "THREADS", 1)))
    mint_workers = pick_int("mint_workers", "MINT_WORKERS", threads)
    mint_workers = min(10, max(0, mint_workers))
    return {
        "interval_sec": interval,
        "jitter_sec": jitter,
        "extra": extra,
        "threads": threads,
        "mint_workers": mint_workers,
        "auto_rotate_node": bool(st.get("auto_rotate_node", False)),
        "preferred_group": st.get("preferred_group") or "🚀 节点选择",
        "clash_api": st.get("clash_api") or "http://127.0.0.1:9090",
        "clash_secret": st.get("clash_secret") or "",
    }


def already_running() -> int | None:
    if not PID_FILE.is_file():
        return None
    try:
        pid = int(PID_FILE.read_text().strip() or "0")
    except Exception:
        return None
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def write_pid() -> None:
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")


def stop_current_register() -> None:
    global _current_proc
    proc = _current_proc
    if proc and proc.poll() is None:
        log(f"terminating active register pid={proc.pid}")
        try:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except Exception:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    proc.kill()
                proc.wait(timeout=3)
        except Exception as e:
            log(f"terminate failed: {e}")
    _current_proc = None


def cleanup(*_args) -> None:
    write_status(phase="stopping", message="stopping")
    stop_current_register()
    try:
        if PID_FILE.is_file() and PID_FILE.read_text().strip() == str(os.getpid()):
            PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    try:
        STOP_FLAG.unlink(missing_ok=True)
    except Exception:
        pass
    write_status(running=False, phase="stopped", message="stopped", next_run_at=None)
    log("scheduler stopped")
    sys.exit(0)


def pick_python() -> str:
    venv_py = ROOT / ".venv" / "bin" / "python"
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable


def maybe_rotate_from_prefs(prefs: dict) -> None:
    if not prefs.get("auto_rotate_node"):
        return
    try:
        # Reuse panel helper if available
        sys.path.insert(0, str(ROOT))
        import web_panel as panel  # type: ignore

        result = panel.maybe_rotate_node(
            {
                "auto_rotate_node": True,
                "clash_api": prefs.get("clash_api"),
                "clash_secret": prefs.get("clash_secret"),
                "preferred_group": prefs.get("preferred_group"),
            }
        )
        log(f"clash rotate: {result}")
    except Exception as e:
        log(f"clash rotate skipped/failed: {e}")


def run_once(run_n: int, prefs: dict) -> int:
    global _current_proc
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_log = LOG_DIR / f"register_{stamp}.log"
    extra = prefs["extra"]
    threads = prefs["threads"]
    mint_workers = prefs["mint_workers"]
    log(
        f"=== run #{run_n} start extra={extra} threads={threads} "
        f"mint_workers={mint_workers} -> {run_log} ==="
    )
    maybe_rotate_from_prefs(prefs)
    write_status(
        phase="registering",
        run_n=run_n,
        last_run_log=str(run_log),
        last_started_at=iso_now(),
        message=f"registering run #{run_n} extra={extra} threads={threads}",
        next_run_at=None,
        interval_sec=prefs["interval_sec"],
        jitter_sec=prefs["jitter_sec"],
        extra=extra,
        threads=threads,
        mint_workers=mint_workers,
    )
    py = pick_python()
    cmd = [
        py,
        "-u",
        str(ROOT / "register_cli.py"),
        "--extra",
        str(extra),
        "--threads",
        str(threads),
        "--mint-workers",
        str(mint_workers),
    ]
    with run_log.open("w", encoding="utf-8") as f:
        f.write(f"# cmd: {' '.join(cmd)}\n")
        f.write(f"# prefs: {json.dumps(prefs, ensure_ascii=False)}\n")
        f.flush()
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdout=f,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        _current_proc = proc
        rc = proc.wait()
        _current_proc = None
    rc = int(rc or 0)
    log(f"=== run #{run_n} done rc={rc} ===")
    write_status(
        phase="idle",
        last_rc=rc,
        last_finished_at=iso_now(),
        message=f"run #{run_n} finished rc={rc}",
    )
    try:
        tail = run_log.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
        for line in tail:
            log(f"[runlog] {line}")
    except Exception as e:
        log(f"read run log failed: {e}")
    return rc


def should_stop() -> bool:
    return STOP_FLAG.is_file()


def sleep_with_jitter(prefs: dict) -> None:
    interval = int(prefs["interval_sec"])
    jitter_sec = int(prefs["jitter_sec"])
    jitter = random.randint(-jitter_sec, jitter_sec) if jitter_sec > 0 else 0
    sleep_sec = max(60, interval + jitter)
    next_at = datetime.now() + timedelta(seconds=sleep_sec)
    next_s = next_at.strftime("%Y-%m-%d %H:%M:%S")
    log(f"sleep {sleep_sec}s (interval {interval} + jitter {jitter}); next around {next_s}")
    write_status(
        phase="sleeping",
        sleep_sec=sleep_sec,
        next_run_at=next_at.isoformat(timespec="seconds"),
        message=f"sleeping until ~{next_s}",
        interval_sec=interval,
        jitter_sec=jitter_sec,
        extra=prefs["extra"],
        threads=prefs["threads"],
        mint_workers=prefs["mint_workers"],
    )
    end = time.time() + sleep_sec
    while time.time() < end:
        if should_stop():
            log("stop flag detected during sleep")
            cleanup()
        # every 5s re-check prefs file existence is enough; stop flag is main interrupt
        time.sleep(1)


def main() -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    existing = already_running()
    if existing and existing != os.getpid():
        log(f"already running pid={existing}")
        return 0

    try:
        STOP_FLAG.unlink(missing_ok=True)
    except Exception:
        pass

    write_pid()
    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    prefs = load_prefs()
    log(
        f"scheduler start root={ROOT} interval={prefs['interval_sec']}s "
        f"jitter=±{prefs['jitter_sec']}s max_runs={MAX_RUNS or 'forever'} "
        f"extra={prefs['extra']} threads={prefs['threads']} "
        f"mint_workers={prefs['mint_workers']} py={pick_python()} "
        f"(hot-load panel_state.json each cycle)"
    )
    write_status(
        running=True,
        phase="started",
        message="scheduler started (hot-load prefs)",
        **{k: prefs[k] for k in ("interval_sec", "jitter_sec", "extra", "threads", "mint_workers")},
    )

    run_n = 0
    while True:
        if should_stop():
            cleanup()
        prefs = load_prefs()  # hot load every cycle
        write_status(
            **{k: prefs[k] for k in ("interval_sec", "jitter_sec", "extra", "threads", "mint_workers")}
        )
        run_n += 1
        try:
            run_once(run_n, prefs)
        except Exception as e:
            log(f"run #{run_n} exception: {e}")
            write_status(phase="error", message=str(e), last_finished_at=iso_now())
        if MAX_RUNS > 0 and run_n >= MAX_RUNS:
            log(f"reached MAX_RUNS={MAX_RUNS}, exit")
            break
        if should_stop():
            cleanup()
        # reload again before sleep so interval change applies immediately after a run
        prefs = load_prefs()
        sleep_with_jitter(prefs)

    cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
