#!/usr/bin/env python3
"""One-shot reauth test: mint one email from accounts_cli and upload to CPA."""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cpa_export import resolve_cpa_proxy, upload_cpa_auth_file  # noqa: E402
from cpa_xai import mint_and_export, parse_accounts_file  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--mgmt-base", default="http://127.0.0.1:8318")
    ap.add_argument("--mgmt-key", default="")
    ap.add_argument("--timeout", type=float, default=300.0)
    args = ap.parse_args()

    email = args.email.strip()
    mgmt_key = args.mgmt_key.strip()
    if not mgmt_key:
        # fallback: cpa-plus .env
        env_path = Path("/Users/will/Project/study/cpa-plus/.env")
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("CPA_MANAGEMENT_KEY="):
                    mgmt_key = line.split("=", 1)[1].strip().strip("'\"")
                    break
    if not mgmt_key:
        print("missing --mgmt-key / CPA_MANAGEMENT_KEY", file=sys.stderr)
        return 2

    cfg_path = ROOT / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg = {
        k: v
        for k, v in cfg.items()
        if not (isinstance(k, str) and (k.startswith("//") or k.startswith("#")))
    }
    proxy = resolve_cpa_proxy(cfg)
    print(f"[test] email={email} proxy={proxy or '(none)'}", flush=True)

    accs = {a.email.lower(): a for a in parse_accounts_file(ROOT / "accounts_cli.txt")}
    acc = accs.get(email.lower())
    if not acc:
        print(f"account not found in accounts_cli: {email}", file=sys.stderr)
        return 2
    print(f"[test] password_len={len(acc.password)} sso_len={len(acc.sso)}", flush=True)

    def log(msg: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    t0 = time.time()
    result = mint_and_export(
        email=acc.email,
        password=acc.password,
        auth_dir=ROOT / "cpa_auths",
        proxy=proxy or None,
        headless=False,
        probe=True,
        probe_chat=False,
        browser_timeout_sec=args.timeout,
        force_standalone=True,
        cookies=acc.sso or None,
        log=log,
    )
    print(
        f"[test] mint ok={result.get('ok')} path={result.get('path')} error={result.get('error')}",
        flush=True,
    )
    print(f"[test] elapsed_sec={round(time.time() - t0, 1)}", flush=True)
    if not result.get("ok") or not result.get("path"):
        return 2

    up = upload_cpa_auth_file(
        result["path"],
        {
            "cpa_management_base": args.mgmt_base,
            "cpa_management_key": mgmt_key,
        },
        log_callback=log,
    )
    print(f"[test] upload ok={up.get('ok')} status={up.get('status')}", flush=True)

    req2 = urllib.request.Request(
        f"{args.mgmt_base.rstrip('/')}/v0/management/auth-files",
        headers={
            "Authorization": f"Bearer {mgmt_key}",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req2, timeout=30) as resp:
        files = json.loads(resp.read().decode()).get("files") or []
    match = next(
        (
            f
            for f in files
            if (f.get("email") or f.get("account") or "").lower() == email.lower()
        ),
        None,
    )
    if not match:
        print("[test] not found in CPA after upload", flush=True)
        return 3
    print(
        "[test] cpa file=",
        {
            k: match.get(k)
            for k in [
                "name",
                "email",
                "failed",
                "disabled",
                "status",
                "auth_index",
                "last_refresh",
            ]
        },
        flush=True,
    )

    auth_index = str(match.get("auth_index") or "")
    if auth_index:
        body = json.dumps({"auth_index": auth_index}).encode()
        req = urllib.request.Request(
            f"{args.mgmt_base.rstrip('/')}/v0/management/reset-quota",
            data=body,
            headers={
                "Authorization": f"Bearer {mgmt_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                print(
                    f"[test] reset-quota {resp.status} {resp.read()[:200].decode(errors='replace')}",
                    flush=True,
                )
        except Exception as e:  # noqa: BLE001
            print(f"[test] reset-quota err {e}", flush=True)

    print("[test] DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
