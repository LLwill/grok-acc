#!/usr/bin/env python3
"""Serial reauth for CPA failed accounts — register-like, slow, stable.

Stability model (important):
  - Always 1 account at a time
  - Parent only schedules; each account runs in a **fresh child process**
    so a dead Chromium cannot take down the whole queue
  - Progress file supports resume after crash/restart
  - Sleep + jitter between accounts (default 25s + 0..8s)

Usage:
  # stable long run (preferred via shell wrapper)
  .venv/bin/python -u scripts/reauth_failed_cpa.py --sleep 25 --jitter 8

  # CPAMP-style billing reauth list (preferred over failed>0)
  .venv/bin/python -u scripts/reauth_failed_cpa.py \
    --emails-file logs/reauth_billing_targets.txt --limit 3

  # one account only (used by parent as child worker)
  .venv/bin/python -u scripts/reauth_failed_cpa.py --email a@b.com --once

  # dry-run
  .venv/bin/python -u scripts/reauth_failed_cpa.py --dry-run --limit 10

Stop:
  touch logs/reauth_failed.stop
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cpa_export import resolve_cpa_proxy, upload_cpa_auth_file  # noqa: E402
from cpa_xai import mint_and_export, parse_accounts_file  # noqa: E402
from scripts.reauth_targets import fetch_cpamp_targets, fetch_grok2api_targets  # noqa: E402

try:
    from cpa_xai.browser_confirm import shutdown_mint_browsers  # noqa: E402
except Exception:  # noqa: BLE001
    def shutdown_mint_browsers() -> None:  # type: ignore[misc]
        return None

LOG_DIR = ROOT / "logs"
STOP_FLAG = LOG_DIR / "reauth_failed.stop"
PROGRESS_FILE = LOG_DIR / "reauth_failed_progress.json"
STATUS_FILE = LOG_DIR / "reauth_failed_status.json"
SUCCESS_LOG = LOG_DIR / "reauth_failed_success.txt"
FAIL_LOG = LOG_DIR / "reauth_failed_fail.txt"
DEFAULT_MGMT_BASE = "http://127.0.0.1:8318"


def ts() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = f"[{ts()}] {msg}"
    print(line, flush=True)
    with (LOG_DIR / "reauth_failed.log").open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def write_status(**kwargs: Any) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    cur: dict[str, Any] = {}
    if STATUS_FILE.is_file():
        try:
            cur = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
    cur.update(kwargs)
    cur["updated_at"] = iso_now()
    cur["pid"] = os.getpid()
    STATUS_FILE.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")


def load_progress() -> dict[str, Any]:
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


def save_progress(progress: dict[str, Any]) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    progress["updated_at"] = iso_now()
    PROGRESS_FILE.write_text(json.dumps(progress, ensure_ascii=False, indent=2), encoding="utf-8")


def append_line(path: Path, line: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(line.rstrip() + "\n")


def load_config() -> dict[str, Any]:
    path = ROOT / "config.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        k: v
        for k, v in raw.items()
        if not (isinstance(k, str) and (k.startswith("//") or k.startswith("#")))
    }


def resolve_mgmt(cfg: dict[str, Any], base: str, key: str) -> tuple[str, str]:
    base = (base or cfg.get("cpa_management_base") or DEFAULT_MGMT_BASE).strip().rstrip("/")
    key = (
        key
        or cfg.get("cpa_management_key")
        or os.environ.get("CPA_MANAGEMENT_KEY")
        or ""
    ).strip()
    if not key:
        env_path = Path("/Users/will/Project/study/cpa-plus/.env")
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("CPA_MANAGEMENT_KEY="):
                    key = line.split("=", 1)[1].strip().strip("'\"")
                    break
    if base.endswith("/v0/management"):
        base = base[: -len("/v0/management")]
    return base, key


def http_json(
    method: str,
    url: str,
    *,
    key: str,
    body: dict | None = None,
    timeout: float = 60.0,
) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {raw[:300]}") from e
    if not raw.strip():
        return {"status": status}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"status": status, "raw": raw}


def _auth_files_payload(mgmt_base: str, mgmt_key: str) -> list[Any]:
    data = http_json("GET", f"{mgmt_base}/v0/management/auth-files", key=mgmt_key, timeout=60)
    if isinstance(data, dict):
        return data.get("files") or data.get("Items") or []
    if isinstance(data, list):
        return data
    return []


def _email_from_auth_file(f: dict[str, Any]) -> str:
    email = str(f.get("email") or f.get("account") or "").strip()
    if email:
        return email
    name = str(f.get("name") or f.get("id") or "")
    if name.startswith("xai-") and name.endswith(".json"):
        return name[len("xai-") : -len(".json")]
    return ""


def index_cpa_accounts(mgmt_base: str, mgmt_key: str) -> dict[str, dict[str, Any]]:
    """Map email.lower() -> CPA auth-file summary (single management fetch)."""
    out: dict[str, dict[str, Any]] = {}
    for f in _auth_files_payload(mgmt_base, mgmt_key):
        if not isinstance(f, dict):
            continue
        email = _email_from_auth_file(f)
        if not email:
            continue
        try:
            failed_n = int(f.get("failed") or 0)
        except Exception:
            failed_n = 1 if f.get("failed") else 0
        out[email.lower()] = {
            "email": email,
            "name": str(f.get("name") or f.get("id") or f"xai-{email}.json"),
            "auth_index": str(f.get("auth_index") or ""),
            "failed": failed_n,
        }
    return out


def list_failed_accounts(mgmt_base: str, mgmt_key: str) -> list[dict[str, Any]]:
    out = [row for row in index_cpa_accounts(mgmt_base, mgmt_key).values() if int(row.get("failed") or 0) > 0]
    out.sort(key=lambda x: x["email"].lower())
    return out


def load_emails_file(path: Path) -> list[str]:
    if not path.is_file():
        raise FileNotFoundError(f"emails file not found: {path}")
    emails: list[str] = []
    seen: set[str] = set()
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        # allow email----... or pure email
        email = line.split("----", 1)[0].strip().lower()
        if not email or "@" not in email or email in seen:
            continue
        seen.add(email)
        emails.append(email)
    return emails


def list_accounts_from_emails(
    emails: list[str],
    cpa_index: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for email in emails:
        em = email.strip().lower()
        if not em:
            continue
        match = cpa_index.get(em) or {
            "email": em,
            "name": f"xai-{em}.json",
            "auth_index": "",
            "failed": -1,
        }
        # preserve original casing from CPA when present
        row = dict(match)
        row["email"] = str(match.get("email") or em)
        row["source"] = "emails-file"
        out.append(row)
    return out


def find_cpa_account(mgmt_base: str, mgmt_key: str, email: str) -> dict[str, Any] | None:
    return index_cpa_accounts(mgmt_base, mgmt_key).get(email.lower())


def should_stop() -> bool:
    return STOP_FLAG.is_file()


def sleep_between(sec: float, jitter: float) -> None:
    wait = max(0.0, float(sec) + random.uniform(0, max(0.0, float(jitter))))
    if wait <= 0:
        return
    log(f"sleep {wait:.1f}s before next account")
    write_status(phase="sleeping", sleep_sec=round(wait, 1), message=f"sleep {wait:.1f}s")
    end = time.time() + wait
    while time.time() < end:
        if should_stop():
            return
        time.sleep(min(1.0, end - time.time()))


def reauth_one(
    *,
    email: str,
    password: str,
    sso: str,
    proxy: str | None,
    out_dir: Path,
    mgmt_base: str,
    mgmt_key: str,
    timeout: float,
    auth_index: str,
    do_upload: bool,
    do_reset: bool,
) -> dict[str, Any]:
    def _log(msg: str) -> None:
        log(f"[{email}] {msg}")

    t0 = time.time()
    result = mint_and_export(
        email=email,
        password=password,
        auth_dir=out_dir,
        proxy=proxy,
        headless=False,
        probe=True,
        probe_chat=False,
        browser_timeout_sec=timeout,
        force_standalone=True,
        cookies=sso or None,
        # Fresh browser per account process is enough; disable long-lived reuse here.
        reuse_browser=False,
        recycle_every=1,
        log=_log,
    )
    out: dict[str, Any] = {
        "email": email,
        "ok": bool(result.get("ok")),
        "path": result.get("path"),
        "error": result.get("error"),
        "elapsed_sec": round(time.time() - t0, 1),
        "auth_index": auth_index,
    }
    if not out["ok"] or not out.get("path"):
        return out

    if do_upload:
        try:
            up = upload_cpa_auth_file(
                out["path"],
                {
                    "cpa_management_base": mgmt_base,
                    "cpa_management_key": mgmt_key,
                },
                log_callback=_log,
            )
            out["upload_ok"] = bool(up.get("ok"))
            out["upload_status"] = up.get("status")
            if not out["upload_ok"]:
                out["ok"] = False
                out["error"] = f"upload failed status={up.get('status')}"
                return out
        except Exception as e:  # noqa: BLE001
            out["upload_ok"] = False
            out["upload_error"] = str(e)
            out["ok"] = False
            out["error"] = f"upload failed: {e}"
            _log(out["error"])
            return out

    # refresh auth_index if empty
    if do_reset:
        idx = auth_index
        if not idx:
            try:
                match = find_cpa_account(mgmt_base, mgmt_key, email)
                idx = str((match or {}).get("auth_index") or "")
                out["auth_index"] = idx
            except Exception as e:  # noqa: BLE001
                _log(f"lookup auth_index failed: {e}")
        if idx:
            try:
                reset = http_json(
                    "POST",
                    f"{mgmt_base}/v0/management/reset-quota",
                    key=mgmt_key,
                    body={"auth_index": idx},
                    timeout=30,
                )
                out["reset"] = reset
                _log(f"reset-quota ok")
            except Exception as e:  # noqa: BLE001
                out["reset_error"] = str(e)
                _log(f"reset-quota failed: {e}")
    return out


def run_once_worker(args: argparse.Namespace) -> int:
    """Run exactly one account inside this process, then exit."""
    email = args.email.strip()
    cfg = load_config()
    proxy = resolve_cpa_proxy(cfg) or None
    mgmt_base, mgmt_key = resolve_mgmt(cfg, args.mgmt_base, args.mgmt_key)
    if not mgmt_key:
        log("ERROR: CPA management key missing")
        return 2

    accounts = {a.email.lower(): a for a in parse_accounts_file(ROOT / "accounts_cli.txt")}
    acc = accounts.get(email.lower())
    if not acc:
        log(f"ERROR: {email} not in accounts_cli.txt")
        return 2

    out_dir = Path(cfg.get("cpa_auth_dir") or (ROOT / "cpa_auths")).expanduser()
    if not out_dir.is_absolute():
        out_dir = (ROOT / out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    match = find_cpa_account(mgmt_base, mgmt_key, email)
    auth_index = str((match or {}).get("auth_index") or "")
    failed = int((match or {}).get("failed") or -1)
    log(f"worker start email={email} failed={failed} auth_index={auth_index or '-'}")
    write_status(
        phase="working",
        current_email=email,
        message=f"reauth {email}",
        auth_index=auth_index,
    )

    try:
        result = reauth_one(
            email=acc.email,
            password=acc.password,
            sso=acc.sso,
            proxy=proxy,
            out_dir=out_dir,
            mgmt_base=mgmt_base,
            mgmt_key=mgmt_key,
            timeout=args.timeout,
            auth_index=auth_index,
            do_upload=not args.no_upload,
            do_reset=not args.no_reset,
        )
    except Exception as e:  # noqa: BLE001
        log(f"[{email}] worker exception: {e}")
        result = {"email": email, "ok": False, "error": str(e)}
    finally:
        try:
            shutdown_mint_browsers()
        except Exception:
            pass

    # emit machine-readable trailer for parent
    print("REAUTH_RESULT " + json.dumps(result, ensure_ascii=False), flush=True)
    if result.get("ok"):
        log(f"[{email}] WORKER SUCCESS elapsed={result.get('elapsed_sec')}s")
        return 0
    log(f"[{email}] WORKER FAIL error={result.get('error')}")
    return 1


def build_todo(args: argparse.Namespace, mgmt_base: str, mgmt_key: str) -> list[dict[str, Any]]:
    accounts = {a.email.lower(): a for a in parse_accounts_file(ROOT / "accounts_cli.txt")}
    progress = load_progress()
    success_map = progress.get("success") or {}

    todo: list[dict[str, Any]] = []
    missing_cred = 0
    skipped_done = 0
    source = "failed"

    if args.email:
        email = args.email.strip()
        acc = accounts.get(email.lower())
        if not acc:
            raise SystemExit(f"{email} not in accounts_cli.txt")
        match = find_cpa_account(mgmt_base, mgmt_key, email) or {
            "email": email,
            "name": f"xai-{email}.json",
            "auth_index": "",
            "failed": -1,
        }
        todo.append({**match, "password": acc.password, "sso": acc.sso})
        source = "email"
    else:
        cpa_index = index_cpa_accounts(mgmt_base, mgmt_key)
        emails_file = str(getattr(args, "emails_file", "") or "").strip()
        target_source = str(getattr(args, "target_source", "") or "").strip().lower()
        if target_source in {"cpamp", "remote-cpamp"}:
            cfg = load_config()
            raw_states = str(
                getattr(args, "cpamp_states", "")
                or cfg.get("cpamp_reauth_states")
                or "reauth"
            ).strip()
            states = set() if raw_states.lower() in {"*", "all"} else {
                x.strip().lower() for x in raw_states.split(",") if x.strip()
            }
            targets, meta = fetch_cpamp_targets(
                cfg,
                base=getattr(args, "cpamp_base", "") or "",
                key=getattr(args, "cpamp_key", "") or "",
                path=getattr(args, "cpamp_path", "") or "",
                states=states,
                timeout=float(
                    getattr(args, "cpamp_timeout", 0.0)
                    or cfg.get("cpamp_inspect_timeout")
                    or 6.0
                ),
                fallback_cache=bool(getattr(args, "fallback_cache", False)),
            )
            source = f"cpamp:{meta.get('path') or meta.get('source')}"
            log(
                f"CPAMP targets count={len(targets)} base={meta.get('base') or '-'} "
                f"path={meta.get('path') or '-'} states={','.join(sorted(states)) or 'all'}"
            )
            selected = []
            for t in targets:
                em = str(t.get("email") or "").lower()
                match = cpa_index.get(em) or {}
                merged = {**match, **t}
                for key in ("auth_index", "name"):
                    if not merged.get(key) and match.get(key):
                        merged[key] = match[key]
                if (not merged.get("failed")) and match.get("failed"):
                    merged["failed"] = match["failed"]
                selected.append(merged)
        elif target_source in {"grok2api", "remote-grok2api"}:
            cfg = load_config()
            targets, meta = fetch_grok2api_targets(
                cfg,
                base=getattr(args, "grok2api_base", "") or "",
                token=getattr(args, "grok2api_token", "") or "",
                username=getattr(args, "grok2api_username", "") or "",
                password=getattr(args, "grok2api_password", "") or "",
                provider=getattr(args, "grok2api_provider", "") or "",
                status=getattr(args, "grok2api_status", "") or "",
                timeout=float(
                    getattr(args, "grok2api_timeout", 0.0)
                    or cfg.get("grok2api_inspect_timeout")
                    or 6.0
                ),
                fallback_cache=bool(getattr(args, "fallback_cache", False)),
            )
            source = f"grok2api:{meta.get('provider') or '-'}:{meta.get('status') or '-'}"
            log(
                f"grok2api targets count={len(targets)} base={meta.get('base') or '-'} "
                f"provider={meta.get('provider') or '-'} status={meta.get('status') or '-'}"
            )
            selected = []
            for t in targets:
                em = str(t.get("email") or "").lower()
                match = cpa_index.get(em) or {}
                merged = {**match, **t}
                for key in ("auth_index", "name"):
                    if not merged.get(key) and match.get(key):
                        merged[key] = match[key]
                if (not merged.get("failed")) and match.get("failed"):
                    merged["failed"] = match["failed"]
                selected.append(merged)
        elif emails_file:
            path = Path(emails_file).expanduser()
            if not path.is_absolute():
                path = (ROOT / path).resolve()
            emails = load_emails_file(path)
            source = f"emails-file:{path.name}"
            log(f"emails-file {path} count={len(emails)} cpa_index={len(cpa_index)}")
            selected = list_accounts_from_emails(emails, cpa_index)
        else:
            selected = [row for row in cpa_index.values() if int(row.get("failed") or 0) > 0]
            selected.sort(key=lambda x: x["email"].lower())
            source = "failed>0"
            log(f"CPA failed count={len(selected)}")

        for f in selected:
            em = f["email"].lower()
            if (not args.no_resume) and em in success_map:
                skipped_done += 1
                continue
            acc = accounts.get(em)
            if not acc:
                missing_cred += 1
                continue
            todo.append({**f, "password": acc.password, "sso": acc.sso})

    todo = todo[args.offset :]
    if args.limit and args.limit > 0:
        todo = todo[: args.limit]
    log(
        f"source={source} todo={len(todo)} missing_cred={missing_cred} "
        f"skipped_already_success={skipped_done} sleep={args.sleep}s jitter={args.jitter}s"
    )
    return todo


def run_parent(args: argparse.Namespace) -> int:
    # Survive launcher shell exit; children are separate sessions.
    try:
        import signal
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    except Exception:
        pass
    if STOP_FLAG.exists():
        try:
            STOP_FLAG.unlink()
        except Exception:
            pass

    cfg = load_config()
    mgmt_base, mgmt_key = resolve_mgmt(cfg, args.mgmt_base, args.mgmt_key)
    if not mgmt_key:
        log("ERROR: CPA management key missing")
        return 2

    log(
        "reauth parent start mode=serial child-per-account "
        f"py={sys.executable} resume={not args.no_resume}"
    )
    write_status(
        phase="starting",
        running=True,
        message="starting",
        mode="serial-child",
        ok=0,
        fail=0,
    )

    try:
        todo = build_todo(args, mgmt_base, mgmt_key)
    except SystemExit as e:
        log(f"ERROR: {e}")
        return 2
    except Exception as e:  # noqa: BLE001
        log(f"ERROR: build todo failed: {e}")
        write_status(phase="error", running=False, message=f"build todo failed: {e}")
        return 2

    if args.dry_run:
        for i, item in enumerate(todo, 1):
            log(
                f"dry-run [{i}/{len(todo)}] {item['email']} "
                f"failed={item.get('failed')} auth_index={item.get('auth_index')}"
            )
        write_status(phase="dry_run", running=False, message=f"dry-run {len(todo)}")
        return 0

    if not todo:
        log("nothing to do")
        write_status(phase="idle", running=False, message="nothing to do")
        return 0

    progress = load_progress()
    ok_n = fail_n = 0
    py = sys.executable
    script = str(Path(__file__).resolve())

    for i, item in enumerate(todo, 1):
        if should_stop():
            log("stop flag detected — exit parent")
            break

        email = item["email"]
        log(
            f"=== [{i}/{len(todo)}] spawn worker {email} "
            f"failed={item.get('failed')} auth_index={item.get('auth_index') or '-'} ==="
        )
        write_status(
            phase="spawning",
            running=True,
            current_email=email,
            index=i,
            total=len(todo),
            ok=ok_n,
            fail=fail_n,
            message=f"[{i}/{len(todo)}] {email}",
        )

        cmd = [
            py,
            "-u",
            script,
            "--once",
            "--email",
            email,
            "--timeout",
            str(args.timeout),
            "--mgmt-base",
            mgmt_base,
            "--mgmt-key",
            mgmt_key,
        ]
        if args.no_upload:
            cmd.append("--no-upload")
        if args.no_reset:
            cmd.append("--no-reset")

        # Hard timeout: browser timeout + upload margin
        hard_timeout = max(120.0, float(args.timeout) + 90.0)
        child_log = LOG_DIR / f"reauth_worker_{email.replace('@','_at_')}_{int(time.time())}.log"
        t0 = time.time()
        rc = 1
        result: dict[str, Any] | None = None
        try:
            with child_log.open("w", encoding="utf-8") as lf:
                lf.write(f"# worker {email} started {iso_now()}\n")
                lf.flush()
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(ROOT),
                    stdout=lf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,  # isolate signals; still same user GUI session
                    env={
                        **os.environ,
                        # Prefer non-empty PATH; keep user GUI env if present
                        "PYTHONUNBUFFERED": "1",
                    },
                )
                write_status(
                    phase="working",
                    current_email=email,
                    worker_pid=proc.pid,
                    worker_log=str(child_log),
                    message=f"worker pid={proc.pid} {email}",
                )
                try:
                    rc = proc.wait(timeout=hard_timeout)
                except subprocess.TimeoutExpired:
                    log(f"[{email}] worker timeout >{hard_timeout}s — kill process group")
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
                    result = {
                        "email": email,
                        "ok": False,
                        "error": f"worker timeout after {hard_timeout}s",
                    }
        except Exception as e:  # noqa: BLE001
            log(f"[{email}] spawn failed: {e}")
            result = {"email": email, "ok": False, "error": f"spawn failed: {e}"}
            rc = 1

        # parse trailer from child log
        if result is None:
            try:
                text = child_log.read_text(encoding="utf-8", errors="replace")
                for line in reversed(text.splitlines()):
                    if line.startswith("REAUTH_RESULT "):
                        result = json.loads(line[len("REAUTH_RESULT ") :])
                        break
            except Exception as e:  # noqa: BLE001
                log(f"[{email}] parse worker result failed: {e}")
            if result is None:
                result = {
                    "email": email,
                    "ok": rc == 0,
                    "error": None if rc == 0 else f"worker rc={rc} (no REAUTH_RESULT)",
                    "worker_log": str(child_log),
                }

        elapsed = round(time.time() - t0, 1)
        result.setdefault("elapsed_sec", elapsed)
        result["worker_rc"] = rc
        result["worker_log"] = str(child_log)

        if result.get("ok"):
            ok_n += 1
            progress.setdefault("success", {})[email.lower()] = {
                "at": iso_now(),
                "path": result.get("path"),
                "auth_index": result.get("auth_index"),
                "elapsed_sec": result.get("elapsed_sec"),
            }
            # clear prior fail mark
            progress.get("failed", {}).pop(email.lower(), None)
            append_line(
                SUCCESS_LOG,
                f"{iso_now()}----{email}----{result.get('path') or ''}----{result.get('elapsed_sec')}",
            )
            log(f"[{email}] SUCCESS elapsed={result.get('elapsed_sec')}s log={child_log.name}")
        else:
            fail_n += 1
            progress.setdefault("failed", {})[email.lower()] = {
                "at": iso_now(),
                "error": result.get("error"),
                "worker_rc": rc,
                "worker_log": str(child_log),
            }
            append_line(
                FAIL_LOG,
                f"{iso_now()}----{email}----{result.get('error') or rc}----{child_log}",
            )
            log(f"[{email}] FAIL error={result.get('error')} log={child_log.name}")

        save_progress(progress)
        write_status(
            phase="account_done",
            running=True,
            current_email=email,
            last_result=("ok" if result.get("ok") else "fail"),
            ok=ok_n,
            fail=fail_n,
            index=i,
            total=len(todo),
            message=f"done {email} ok={ok_n} fail={fail_n}",
        )

        if i < len(todo) and not should_stop():
            sleep_between(args.sleep, args.jitter)

    log(f"parent done ok={ok_n} fail={fail_n}")
    write_status(
        phase="stopped",
        running=False,
        ok=ok_n,
        fail=fail_n,
        message=f"done ok={ok_n} fail={fail_n}",
    )
    return 0 if ok_n > 0 or not todo else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--email", default="", help="Only this email")
    ap.add_argument(
        "--once",
        action="store_true",
        help="Worker mode: reauth only --email in this process and exit",
    )
    ap.add_argument("--limit", type=int, default=0, help="0 = all matched failed")
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=25.0, help="Seconds between accounts")
    ap.add_argument("--jitter", type=float, default=8.0, help="Extra random sleep 0..jitter")
    ap.add_argument("--timeout", type=float, default=300.0, help="Per-account browser timeout")
    ap.add_argument("--mgmt-base", default="")
    ap.add_argument("--mgmt-key", default="")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--no-reset", action="store_true")
    ap.add_argument(
        "--emails-file",
        default="",
        help="Reauth only emails from this file (billing/CPAMP reauth list). "
        "One email per line. Preferred over CPA failed>0 selection.",
    )
    ap.add_argument(
        "--target-source",
        default="",
        choices=["", "cpamp", "remote-cpamp", "grok2api", "remote-grok2api"],
        help="Fetch reauth targets from a remote inspection source instead of local failed/auth files.",
    )
    ap.add_argument("--cpamp-base", default="", help="CPAMP inspection base URL")
    ap.add_argument("--cpamp-key", default="", help="CPAMP inspection token; default resolves env/.env")
    ap.add_argument("--cpamp-path", default="", help="CPAMP inspection API path; empty tries known defaults")
    ap.add_argument(
        "--cpamp-states",
        default="",
        help="Comma-separated CPAMP states/actions to reauth; default reauth, use all or * to include every returned row",
    )
    ap.add_argument("--cpamp-timeout", type=float, default=0.0)
    ap.add_argument("--grok2api-base", default="", help="grok2api admin root URL, e.g. http://127.0.0.1:8000")
    ap.add_argument("--grok2api-token", default="", help="grok2api admin access token; default resolves env/config")
    ap.add_argument("--grok2api-username", default="", help="grok2api admin username; default resolves env/config")
    ap.add_argument("--grok2api-password", default="", help="grok2api admin password; default resolves env/config")
    ap.add_argument("--grok2api-provider", default="", help="grok2api provider filter; default grok_build")
    ap.add_argument("--grok2api-status", default="", help="grok2api status filter; default reauthRequired")
    ap.add_argument("--grok2api-timeout", type=float, default=0.0)
    ap.add_argument(
        "--fallback-cache",
        action="store_true",
        help="If remote target fetch fails, use the matching logs/reauth_*_targets.json when available",
    )
    ap.add_argument(
        "--no-resume",
        action="store_true",
        help="Do not skip emails already marked success in progress file",
    )
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.once:
        if not args.email.strip():
            log("--once requires --email")
            return 2
        return run_once_worker(args)
    return run_parent(args)


if __name__ == "__main__":
    raise SystemExit(main())
