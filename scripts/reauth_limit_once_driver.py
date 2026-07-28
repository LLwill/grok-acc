#!/usr/bin/env python3
"""Resilient serial reauth driver: one --once child at a time, records progress itself."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "logs"
PY = ROOT / ".venv" / "bin" / "python"
if not PY.is_file():
    PY = Path(sys.executable)
SCRIPT = ROOT / "scripts" / "reauth_failed_cpa.py"
PROGRESS_FILE = LOG_DIR / "reauth_failed_progress.json"
SUCCESS_LOG = LOG_DIR / "reauth_failed_success.txt"
FAIL_LOG = LOG_DIR / "reauth_failed_fail.txt"
STATUS_FILE = LOG_DIR / "reauth_limit3_status.json"
RESULT_JSONL = LOG_DIR / "reauth_limit3_results.jsonl"
DRIVER_LOG = LOG_DIR / "reauth_limit3_driver.log"


def ts() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = f"[{ts()}] {msg}"
    print(line, flush=True)
    with DRIVER_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def write_status(**kwargs) -> None:
    cur = {}
    if STATUS_FILE.is_file():
        try:
            cur = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
    cur.update(kwargs)
    cur["updated_at"] = iso()
    cur["pid"] = os.getpid()
    STATUS_FILE.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_progress() -> dict:
    if not PROGRESS_FILE.is_file():
        return {"success": {}, "failed": {}, "skipped": {}}
    try:
        data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"success": {}, "failed": {}, "skipped": {}}
    if not isinstance(data, dict):
        return {"success": {}, "failed": {}, "skipped": {}}
    data.setdefault("success", {})
    data.setdefault("failed", {})
    data.setdefault("skipped", {})
    return data


def save_progress(data: dict) -> None:
    data["updated_at"] = iso()
    PROGRESS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_emails(path: Path, limit: int) -> list[str]:
    emails: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        email = line.split("----", 1)[0].strip().lower()
        if email and "@" in email:
            emails.append(email)
        if limit > 0 and len(emails) >= limit:
            break
    return emails


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--emails-file", default=str(LOG_DIR / "reauth_billing_test3.txt"))
    ap.add_argument("--limit", type=int, default=3)
    ap.add_argument("--sleep", type=float, default=8.0)
    ap.add_argument("--timeout", type=float, default=300.0)
    args = ap.parse_args()

    emails_path = Path(args.emails_file).expanduser()
    if not emails_path.is_absolute():
        emails_path = (ROOT / emails_path).resolve()
    emails = load_emails(emails_path, args.limit)
    if not emails:
        log(f"no emails in {emails_path}")
        return 2

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    RESULT_JSONL.write_text("", encoding="utf-8")
    progress = load_progress()
    ok_n = fail_n = 0
    hard_timeout = max(120.0, float(args.timeout) + 90.0)

    log(f"driver start emails={len(emails)} file={emails_path}")
    write_status(phase="starting", running=True, ok=0, fail=0, total=len(emails), message="starting")

    for i, email in enumerate(emails, 1):
        log(f"=== [{i}/{len(emails)}] once {email} ===")
        write_status(
            phase="working",
            running=True,
            current_email=email,
            index=i,
            total=len(emails),
            ok=ok_n,
            fail=fail_n,
            message=f"reauth {email}",
        )
        wlog = LOG_DIR / f"reauth_limit3_worker_{email.replace('@', '_at_')}_{int(time.time())}.log"
        cmd = [
            "/usr/bin/caffeinate",
            "-dims",
            str(PY),
            "-u",
            str(SCRIPT),
            "--once",
            "--email",
            email,
            "--timeout",
            str(args.timeout),
        ]
        t0 = time.time()
        rc = 1
        result = None
        try:
            with wlog.open("w", encoding="utf-8") as lf:
                lf.write(f"# once {email} started {iso()}\n")
                lf.flush()
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(ROOT),
                    stdout=lf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env={**os.environ, "PYTHONUNBUFFERED": "1"},
                )
                write_status(worker_pid=proc.pid, worker_log=str(wlog))
                try:
                    rc = proc.wait(timeout=hard_timeout)
                except subprocess.TimeoutExpired:
                    log(f"[{email}] timeout >{hard_timeout}s — kill")
                    try:
                        os.killpg(proc.pid, 15)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    try:
                        rc = proc.wait(timeout=10)
                    except Exception:
                        rc = 124
                    result = {"email": email, "ok": False, "error": f"timeout after {hard_timeout}s"}
        except Exception as e:  # noqa: BLE001
            result = {"email": email, "ok": False, "error": f"spawn failed: {e}"}
            rc = 1

        if result is None:
            text = wlog.read_text(encoding="utf-8", errors="replace")
            for line in reversed(text.splitlines()):
                if line.startswith("REAUTH_RESULT "):
                    try:
                        result = json.loads(line[len("REAUTH_RESULT ") :])
                    except Exception as e:  # noqa: BLE001
                        result = {"email": email, "ok": False, "error": f"bad result json: {e}"}
                    break
            if result is None:
                result = {
                    "email": email,
                    "ok": rc == 0,
                    "error": None if rc == 0 else f"worker rc={rc} (no REAUTH_RESULT)",
                }

        result.setdefault("elapsed_sec", round(time.time() - t0, 1))
        result["worker_rc"] = rc
        result["worker_log"] = str(wlog)
        with RESULT_JSONL.open("a", encoding="utf-8") as rf:
            rf.write(json.dumps(result, ensure_ascii=False) + "\n")

        if result.get("ok"):
            ok_n += 1
            progress.setdefault("success", {})[email.lower()] = {
                "at": iso(),
                "path": result.get("path"),
                "auth_index": result.get("auth_index"),
                "elapsed_sec": result.get("elapsed_sec"),
                "note": "limit3-once-driver",
            }
            progress.get("failed", {}).pop(email.lower(), None)
            with SUCCESS_LOG.open("a", encoding="utf-8") as sf:
                sf.write(f"{iso()}----{email}----{result.get('path') or ''}----{result.get('elapsed_sec')}\n")
            log(f"[{email}] SUCCESS elapsed={result.get('elapsed_sec')}s")
        else:
            fail_n += 1
            progress.setdefault("failed", {})[email.lower()] = {
                "at": iso(),
                "error": result.get("error"),
                "worker_rc": rc,
                "worker_log": str(wlog),
                "note": "limit3-once-driver",
            }
            with FAIL_LOG.open("a", encoding="utf-8") as ff:
                ff.write(f"{iso()}----{email}----{result.get('error') or rc}----{wlog}\n")
            log(f"[{email}] FAIL error={result.get('error')} rc={rc}")

        save_progress(progress)
        write_status(
            phase="account_done",
            running=True,
            current_email=email,
            last_result=("ok" if result.get("ok") else "fail"),
            ok=ok_n,
            fail=fail_n,
            index=i,
            total=len(emails),
            message=f"done {email} ok={ok_n} fail={fail_n}",
        )
        if i < len(emails):
            time.sleep(max(0.0, float(args.sleep)))

    log(f"driver done ok={ok_n} fail={fail_n}")
    write_status(phase="stopped", running=False, ok=ok_n, fail=fail_n, message=f"done ok={ok_n} fail={fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
