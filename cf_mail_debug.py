#!/usr/bin/env python
# -*- coding: utf-8 -*-

import argparse
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from curl_cffi import requests


def extract_code(text: str, subject: str = "") -> Optional[str]:
    if subject:
        m = re.search(r"\b([A-Z0-9]{3}-[A-Z0-9]{3})\b", subject, re.IGNORECASE)
        if m:
            return m.group(1)
    m = re.search(r"\b([A-Z0-9]{3}-[A-Z0-9]{3})\b", text, re.IGNORECASE)
    if m:
        return m.group(1)
    for p in [
        r"verification\s+code[:\s]+(\d{4,8})",
        r"your\s+code[:\s]+(\d{4,8})",
        r"confirm(?:ation)?\s+code[:\s]+(\d{4,8})",
    ]:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            return m.group(1)
    return None


def json_or_text(resp: requests.Response) -> Tuple[Optional[Dict[str, Any]], str]:
    try:
        data = resp.json()
        return data, ""
    except Exception:
        return None, (resp.text or "")[:400]


def _load_config_defaults() -> Dict[str, Any]:
    """Optional defaults from local config.json (// comment keys ignored)."""
    cfg_path = Path(__file__).with_name("config.json")
    if not cfg_path.is_file():
        return {}
    try:
        import json

        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        return {
            k: v
            for k, v in raw.items()
            if not (isinstance(k, str) and (k.startswith("//") or k.startswith("#")))
        }
    except Exception:
        return {}


def _request_proxies() -> Optional[Dict[str, str]]:
    proxy = str(_load_config_defaults().get("proxy") or "").strip()
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


def _validate_jwt_credential(credential: str) -> str:
    """JWT must be ASCII; reject Chinese placeholders / smart quotes."""
    cred = (credential or "").strip()
    for q in ('"', "'", "`", "“", "”", "‘", "’"):
        if len(cred) >= 2 and cred.startswith(q) and cred.endswith(q):
            cred = cred[1:-1].strip()
    if not cred:
        raise SystemExit("缺少 --credential / jwt")
    if cred.count(".") < 2 or not cred.startswith("eyJ"):
        raise SystemExit(
            "credential 不是有效 JWT。\n"
            "请使用创建邮箱时返回的 jwt（通常以 eyJ 开头），不要填中文占位符。\n"
            "正确流程：\n"
            "  1) python cf_mail_debug.py\n"
            "  2) 复制输出里的 [NEW] credential(jwt)=eyJ...\n"
            "  3) python cf_mail_debug.py --address 'user@example.com' --credential 'eyJ...'"
        )
    try:
        cred.encode("latin-1")
    except UnicodeEncodeError as e:
        raise SystemExit(
            "credential 含非 ASCII 字符，无法放入 HTTP Header。\n"
            f"请重新复制完整 jwt。详情: {e}"
        ) from e
    return cred


def create_address(
    api_base: str,
    path: str = "/api/new_address",
    api_key: str = "",
    auth_mode: str = "none",
    domain: str = "",
) -> Tuple[str, str]:
    """创建临时邮箱。path 可为 /api/new_address 或 /admin/new_address。"""
    if not path.startswith("/"):
        path = "/" + path
    headers = {"Content-Type": "application/json"}
    mode = (auth_mode or "none").lower()
    if api_key:
        if mode == "x-api-key":
            headers["X-API-Key"] = api_key
        elif mode == "x-custom-auth":
            headers["x-custom-auth"] = api_key
        elif mode in ("x-admin-auth", "admin"):
            headers["x-admin-auth"] = api_key
        elif mode != "none":
            headers["Authorization"] = f"Bearer {api_key}"
    payload: Dict[str, Any] = {}
    if domain:
        payload["domain"] = domain
    if "admin" in path:
        payload.setdefault("enablePrefix", True)
        payload.setdefault("name", "grok" + __import__("secrets").token_hex(4))
    params: Dict[str, Any] = {}
    if api_key and mode == "query-key":
        params["key"] = api_key
    proxies = _request_proxies()
    resp = requests.post(
        f"{api_base.rstrip('/')}{path}",
        json=payload,
        headers=headers,
        params=params or None,
        timeout=20,
        proxies=proxies or {},
    )
    resp.raise_for_status()
    data, raw = json_or_text(resp)
    if not data:
        raise RuntimeError(f"{path} 非JSON: {raw}")
    address = str(data.get("address", "")).strip()
    jwt = str(data.get("jwt", "")).strip()
    if not address or not jwt:
        raise RuntimeError(f"{path} 缺少 address/jwt: {data}")
    return address, jwt


def fetch_box(
    api_base: str,
    jwt: str,
    path: str,
    params: Dict[str, Any],
    *,
    proxies: Optional[Dict[str, str]] = None,
    verbose: bool = False,
) -> List[Dict[str, Any]]:
    try:
        resp = requests.get(
            f"{api_base.rstrip('/')}{path}",
            params=params,
            headers={"Authorization": f"Bearer {jwt}"},
            timeout=20,
            proxies=proxies or {},
        )
    except Exception as e:
        if verbose:
            print(f"[ERR] GET {path}: {e}")
        return []
    if resp.status_code >= 400:
        if verbose:
            print(f"[HTTP {resp.status_code}] {path} -> {(resp.text or '')[:200]}")
        return []
    data, raw = json_or_text(resp)
    if not isinstance(data, dict):
        if verbose:
            print(f"[WARN] {path} non-json: {raw[:200]}")
        return []
    if isinstance(data.get("results"), list):
        return data["results"]
    if isinstance(data.get("data"), list):
        return data["data"]
    if isinstance(data.get("messages"), list):
        return data["messages"]
    return []


def probe_all_boxes(
    api_base: str,
    jwt: str,
    *,
    proxies: Optional[Dict[str, str]] = None,
    verbose: bool = False,
) -> List[Tuple[str, List[Dict[str, Any]]]]:
    probes = [
        ("/api/mails", {"limit": 20, "offset": 0}),
        ("/api/sendbox", {"limit": 20, "offset": 0}),
        ("/api/mails", {"limit": 20, "offset": 0, "box": "trash"}),
        ("/api/mails", {"limit": 20, "offset": 0, "folder": "trash"}),
        ("/api/mails", {"limit": 20, "offset": 0, "deleted": "1"}),
        ("/api/mails", {"limit": 20, "offset": 0, "status": "deleted"}),
    ]
    out: List[Tuple[str, List[Dict[str, Any]]]] = []
    for path, params in probes:
        mails = fetch_box(api_base, jwt, path, params, proxies=proxies, verbose=verbose)
        out.append((f"{path}?{params}", mails))
    return out


def get_detail(
    api_base: str,
    jwt: str,
    mail_id: Any,
    *,
    proxies: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    for url in [
        f"{api_base.rstrip('/')}/api/mail/{mail_id}",
        f"{api_base.rstrip('/')}/api/mails/{mail_id}",
    ]:
        try:
            resp = requests.get(
                url,
                headers={"Authorization": f"Bearer {jwt}"},
                timeout=20,
                proxies=proxies or {},
            )
            if resp.status_code >= 400:
                continue
            data, _ = json_or_text(resp)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return {}


def flatten_mail_text(item: Dict[str, Any], detail: Dict[str, Any]) -> Tuple[str, str]:
    subject = str(item.get("subject") or detail.get("subject") or "")
    parts: List[str] = []
    for src in (item, detail):
        for k in ("text", "raw", "content", "intro", "body", "snippet"):
            v = src.get(k)
            if isinstance(v, str) and v.strip():
                parts.append(v)
        html_val = src.get("html")
        if isinstance(html_val, str):
            html_val = [html_val]
        if isinstance(html_val, list):
            for h in html_val:
                if isinstance(h, str):
                    parts.append(re.sub(r"<[^>]+>", " ", h))
    return subject, "\n".join(parts)


def main() -> None:
    cfg = _load_config_defaults()
    domains = [
        x.strip()
        for x in re.split(r"[,，\s]+", str(cfg.get("defaultDomains", "") or ""))
        if x.strip()
    ]
    ap = argparse.ArgumentParser(
        description="Cloudflare temp-mail debug. Reads config.json defaults when flags omitted."
    )
    ap.add_argument(
        "--api-base",
        default=str(cfg.get("cloudflare_api_base", "") or ""),
        help="Cloudflare API base (default: config.json cloudflare_api_base)",
    )
    ap.add_argument(
        "--path",
        default=str(cfg.get("cloudflare_path_accounts", "/admin/new_address") or "/admin/new_address"),
        help="create path: /api/new_address or /admin/new_address",
    )
    ap.add_argument(
        "--api-key",
        default=str(cfg.get("cloudflare_api_key", "") or ""),
        help="auth key for create (admin password when using x-admin-auth)",
    )
    ap.add_argument(
        "--auth-mode",
        default=str(cfg.get("cloudflare_auth_mode", "x-admin-auth") or "x-admin-auth"),
        help="none|bearer|x-api-key|query-key|x-admin-auth|x-custom-auth",
    )
    ap.add_argument(
        "--domain",
        default=(domains[0] if domains else ""),
        help="optional domain for create payload (default: first defaultDomains)",
    )
    ap.add_argument("--address", default="")
    ap.add_argument("--credential", default="")
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--interval", type=int, default=3)
    args = ap.parse_args()
    if not args.api_base:
        raise SystemExit("缺少 --api-base / config.json cloudflare_api_base")

    address = args.address.strip()
    credential = args.credential.strip()
    proxies = _request_proxies()
    if proxies:
        print(f"[PROXY] {proxies.get('http')}")

    if not credential:
        address, credential = create_address(
            args.api_base,
            path=args.path,
            api_key=args.api_key,
            auth_mode=args.auth_mode,
            domain=args.domain,
        )
        print(f"[NEW] address={address}")
        print(f"[NEW] credential(jwt)={credential}")
        print("[HINT] 请立刻给上面地址发一封测试邮件；本脚本不会自动发信。")
        print("[HINT] 复用命令:")
        print(f"  python cf_mail_debug.py --address '{address}' --credential '{credential}'")
    else:
        credential = _validate_jwt_credential(credential)
        print(f"[USE] address={address or '(unknown, from credential)'}")
        print(f"[USE] jwt_prefix={credential[:20]}... len={len(credential)}")

    deadline = time.time() + max(args.timeout, 1)
    seen_ids = set()
    first = True
    while time.time() < deadline:
        boxes = probe_all_boxes(
            args.api_base,
            credential,
            proxies=proxies,
            verbose=first,
        )
        first = False
        total = 0
        for name, mails in boxes:
            if mails:
                print(f"[BOX] {name} -> {len(mails)}")
            total += len(mails)
            for m in mails:
                mail_id = m.get("id") or m.get("mail_id")
                if not mail_id or mail_id in seen_ids:
                    continue
                seen_ids.add(mail_id)
                detail = get_detail(args.api_base, credential, mail_id, proxies=proxies)
                subj, body = flatten_mail_text(m, detail)
                code = extract_code(body, subj)
                print(f"[MAIL] id={mail_id} subject={subj!r} code={code!r}")
                if code:
                    print(f"[FOUND] {code}")
                    return
        if total == 0:
            print(f"[INFO] no mails yet  address={address or '?'}")
        time.sleep(max(args.interval, 1))
    print("[TIMEOUT] no code found")
    if address:
        print(
            f"[HINT] 若一直为空，检查 Cloudflare Email Routing 是否把邮件转到 Worker，并确认已向 {address} 发信。"
        )


if __name__ == "__main__":
    main()
