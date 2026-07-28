#!/usr/bin/env python3
"""Resolve remote reauth target lists.

The reauth worker only needs email/auth metadata. This module keeps remote
inspection APIs behind a small, tolerant adapter so CPAMP/grok2api can evolve
without changing the browser reauth loop.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "logs"
CPAMP_CACHE = LOG_DIR / "reauth_cpamp_targets.json"
CPAMP_EMAILS_CACHE = LOG_DIR / "reauth_cpamp_targets.txt"
GROK2API_CACHE = LOG_DIR / "reauth_grok2api_targets.json"
GROK2API_EMAILS_CACHE = LOG_DIR / "reauth_grok2api_targets.txt"

DEFAULT_CPAMP_BASE = "https://cpamp.example.com/"
DEFAULT_CPAMP_RUNS_PATH = "/v0/management/codex-inspection/runs?limit=20"
DEFAULT_CPAMP_DETAIL_PATH = "/v0/management/codex-inspection/runs/{id}"
DEFAULT_GROK2API_BASE = "http://127.0.0.1:8000"
DEFAULT_GROK2API_PROVIDER = "grok_build"
DEFAULT_GROK2API_STATUS = "reauthRequired"
DEFAULT_CPAMP_PATHS = [
    DEFAULT_CPAMP_RUNS_PATH,
    "/api/accounts?refresh=false",
    "/api/accounts",
    "/api/codex-inspection/accounts",
    "/api/inspection/accounts",
    "/api/reauth-targets",
    "/api/auths",
]
DEFAULT_REAUTH_STATES = {"reauth"}


def iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def load_config(path: str | Path = ROOT / "config.json") -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if not (isinstance(k, str) and (k.startswith("//") or k.startswith("#")))
    }


def _read_env_file_value(path: Path, names: tuple[str, ...]) -> str:
    if not path.is_file():
        return ""
    wanted = set(names)
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() in wanted:
            return value.strip().strip("'\"")
    return ""


def resolve_cpamp_key(cfg: dict[str, Any], explicit: str = "") -> str:
    """Resolve CPAMP inspection token without persisting secrets in config."""
    key = (
        explicit
        or os.environ.get("CPAMP_INSPECT_KEY")
        or os.environ.get("CPAMP_ADMIN_KEY")
        or str(cfg.get("cpamp_inspect_key") or "")
        or str(cfg.get("cpamp_admin_key") or "")
        or ""
    ).strip()
    if key:
        return key

    env_path = Path("/Users/will/Project/study/cpa-plus/.env")
    key = _read_env_file_value(env_path, ("CPAMP_ADMIN_KEY", "CPAMP_INSPECT_KEY"))
    if key:
        return key

    # Last resort for grok-ops style endpoints that proxy CPA management.
    key = (
        os.environ.get("CPA_MANAGEMENT_KEY")
        or str(cfg.get("cpa_management_key") or "")
        or _read_env_file_value(env_path, ("CPA_MANAGEMENT_KEY",))
    )
    return str(key or "").strip()


def _headers(key: str) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 AppleWebKit/537.36 Chrome/126 Safari/537.36",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
        headers["X-Admin-Auth"] = key
    return headers


def _grok2api_headers(token: str = "") -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "grok-acc-reauth/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _join_url(base: str, path: str) -> str:
    base = (base or DEFAULT_CPAMP_BASE).strip()
    if not base:
        base = DEFAULT_CPAMP_BASE
    if not path:
        return base
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return base.rstrip("/") + "/" + path.lstrip("/")


def http_json(url: str, *, key: str, timeout: float = 12.0) -> Any:
    """GET JSON, using curl_cffi when available to survive Cloudflare fronting."""
    headers = _headers(key)
    try:
        from curl_cffi import requests  # type: ignore

        resp = requests.get(
            url,
            headers=headers,
            timeout=timeout,
            impersonate="chrome",
        )
        text = resp.text
        if resp.status_code < 200 or resp.status_code >= 300:
            raise RuntimeError(f"HTTP {resp.status_code}: {text[:300]}")
        return resp.json()
    except ImportError:
        pass

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {raw[:300]}") from e
    if status < 200 or status >= 300:
        raise RuntimeError(f"HTTP {status}: {raw[:300]}")
    return json.loads(raw)


def http_json_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    timeout: float = 12.0,
) -> Any:
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    try:
        from curl_cffi import requests  # type: ignore

        resp = requests.request(
            method,
            url,
            headers=headers,
            data=data,
            timeout=timeout,
            impersonate="chrome",
        )
        text = resp.text
        if resp.status_code < 200 or resp.status_code >= 300:
            raise RuntimeError(f"HTTP {resp.status_code}: {text[:300]}")
        return resp.json()
    except ImportError:
        pass

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = int(getattr(resp, "status", 200) or 200)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code}: {raw[:300]}") from e
    if status < 200 or status >= 300:
        raise RuntimeError(f"HTTP {status}: {raw[:300]}")
    return json.loads(raw)


def _data_envelope(payload: Any) -> Any:
    if isinstance(payload, dict) and "data" in payload and len(payload) <= 2:
        return payload.get("data")
    return payload


def _dig_lists(value: Any) -> list[list[dict[str, Any]]]:
    """Find likely account lists in a permissive JSON payload."""
    lists: list[list[dict[str, Any]]] = []
    if isinstance(value, list):
        rows = [x for x in value if isinstance(x, dict)]
        if rows:
            lists.append(rows)
        return lists
    if not isinstance(value, dict):
        return lists

    for key in ("accounts", "targets", "items", "results", "files", "data", "list"):
        child = value.get(key)
        if isinstance(child, list):
            rows = [x for x in child if isinstance(x, dict)]
            if rows:
                lists.append(rows)
        elif isinstance(child, dict):
            lists.extend(_dig_lists(child))
    return lists


def _first(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row.get(key) not in (None, ""):
            return row.get(key)
    return ""


def _int_from(row: dict[str, Any], *keys: str) -> int | None:
    val = _first(row, *keys)
    if val in (None, ""):
        return None
    try:
        return int(val)
    except Exception:
        return None


def _email_from_row(row: dict[str, Any]) -> str:
    for key in (
        "email",
        "account",
        "mail",
        "username",
        "label",
        "displayAccount",
        "display_account",
        "accountKey",
        "account_key",
    ):
        val = str(row.get(key) or "").strip()
        if "@" in val:
            return val
    name = str(_first(row, "fileName", "file_name", "name", "id") or "").strip()
    if name.startswith("xai-") and name.endswith(".json"):
        return name[len("xai-") : -len(".json")]
    match = re.search(r"[\w.+-]+@[\w.-]+", name)
    return match.group(0) if match else ""


def _state_of(row: dict[str, Any]) -> str:
    for key in (
        "action",
        "state",
        "status",
        "errorKind",
        "error_kind",
        "error_class",
        "class",
        "reason",
    ):
        val = str(row.get(key) or "").strip().lower()
        if val:
            return val
    return ""


def _reason_of(row: dict[str, Any]) -> str:
    for key in (
        "actionReason",
        "action_reason",
        "reason",
        "errorDetail",
        "error_detail",
        "error_summary",
        "error",
        "error_label",
        "state_label",
        "note",
        "errorKind",
        "error_kind",
    ):
        val = str(row.get(key) or "").strip()
        if val:
            return val[:240]
    state = _state_of(row)
    return state or "cpamp_target"


def _row_tokens(row: dict[str, Any]) -> set[str]:
    tokens: set[str] = set()
    for key in (
        "action",
        "state",
        "status",
        "actionStatus",
        "action_status",
        "errorKind",
        "error_kind",
        "error_class",
        "class",
    ):
        val = str(row.get(key) or "").strip().lower()
        if val:
            tokens.add(val)
    code = _int_from(row, "statusCode", "status_code", "httpStatus", "http_status")
    if code is not None:
        tokens.add(str(code))
    return tokens


def _is_reauth_evidence(row: dict[str, Any]) -> bool:
    action = str(_first(row, "action") or "").strip().lower()
    if action == "reauth":
        return True
    if _int_from(row, "statusCode", "status_code", "httpStatus", "http_status") == 401:
        return True
    error_kind = str(_first(row, "errorKind", "error_kind", "error_class") or "").strip().lower()
    if error_kind in {
        "auth_invalid",
        "invalid_auth",
        "invalid_credentials",
        "credentials_invalid",
        "token_revoked",
        "token_invalid",
        "unauthorized",
    }:
        return True
    blob = " ".join(
        str(_first(row, key) or "")
        for key in ("actionReason", "action_reason", "reason", "error", "errorDetail", "error_detail")
    ).lower()
    return any(
        marker in blob
        for marker in (
            "reauth",
            "re-author",
            "relogin",
            "signing in again",
            "认证失败",
            "重新登录",
            "登录已过期",
            "令牌已失效",
        )
    )


def _matches_states(row: dict[str, Any], states: set[str]) -> bool:
    if not states:
        return True
    normalized = {x.strip().lower() for x in states if x.strip()}
    tokens = _row_tokens(row)
    if tokens.intersection(normalized):
        return True
    if normalized.intersection({"reauth", "reauth_required", "auth_invalid", "401"}):
        return _is_reauth_evidence(row)
    return False


def normalize_cpamp_targets(payload: Any, *, states: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for found in _dig_lists(payload):
        rows.extend(found)

    for row in rows:
        state = _state_of(row)
        if not _matches_states(row, states):
            continue
        email = _email_from_row(row).lower()
        if not email or "@" not in email or email in seen:
            continue
        seen.add(email)
        try:
            failed = int(row.get("cpa_failed") if row.get("cpa_failed") is not None else row.get("failed") or 0)
        except Exception:
            failed = 1 if row.get("failed") else 0
        out.append(
            {
                "email": email,
                "source": "cpamp",
                "reason": _reason_of(row),
                "state": state or "unknown",
                "failed": failed,
                "auth_index": str(_first(row, "authIndex", "auth_index") or ""),
                "name": str(_first(row, "fileName", "file_name", "name", "id") or f"xai-{email}.json"),
                "raw": row,
            }
        )
    return out


def _list_payload_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("items", "runs", "data", "list"):
            child = payload.get(key)
            if isinstance(child, list):
                return [x for x in child if isinstance(x, dict)]
            if isinstance(child, dict):
                nested = _list_payload_items(child)
                if nested:
                    return nested
    return []


def _run_sort_key(run: dict[str, Any]) -> tuple[int, int]:
    ts_ms = _int_from(run, "finishedAtMs", "updatedAtMs", "startedAtMs", "createdAtMs") or 0
    run_id = _int_from(run, "id") or 0
    return ts_ms, run_id


def _run_targets_xai(run: dict[str, Any]) -> bool:
    settings = run.get("settings")
    if not isinstance(settings, dict):
        return False
    target_types = settings.get("targetTypes")
    if isinstance(target_types, list) and any(str(x).strip().lower() == "xai" for x in target_types):
        return True
    return str(settings.get("targetType") or "").strip().lower() == "xai"


def _pick_cpamp_run(runs: list[dict[str, Any]]) -> dict[str, Any]:
    completed = [
        r
        for r in runs
        if str(r.get("status") or "").strip().lower() == "completed"
    ]
    candidates = completed or runs
    if not candidates:
        raise RuntimeError("no codex-inspection runs returned")
    xai_runs = [r for r in candidates if _run_targets_xai(r)]
    pool = xai_runs or candidates
    return sorted(pool, key=_run_sort_key, reverse=True)[0]


def _path_without_query(path: str) -> str:
    return urllib.parse.urlsplit(path).path.rstrip("/")


def _is_cpamp_runs_list_path(path: str) -> bool:
    clean = _path_without_query(path)
    return clean == "/v0/management/codex-inspection/runs"


def _is_cpamp_run_detail_path(path: str) -> bool:
    clean = _path_without_query(path)
    prefix = "/v0/management/codex-inspection/runs/"
    tail = clean[len(prefix) :] if clean.startswith(prefix) else ""
    return tail.isdigit()


def _fetch_cpamp_payload(
    *,
    base: str,
    key: str,
    path: str,
    timeout: float,
) -> tuple[Any, dict[str, Any]]:
    if not _is_cpamp_runs_list_path(path):
        payload = http_json(_join_url(base, path), key=key, timeout=timeout)
        meta: dict[str, Any] = {"path": path}
        if _is_cpamp_run_detail_path(path) and isinstance(payload, dict):
            run = payload.get("run")
            if isinstance(run, dict):
                meta["run_id"] = run.get("id")
                meta["run_status"] = run.get("status")
        return payload, meta

    runs_url = _join_url(base, path)
    runs_payload = http_json(runs_url, key=key, timeout=timeout)
    runs = _list_payload_items(runs_payload)
    run = _pick_cpamp_run(runs)
    run_id = _int_from(run, "id")
    if not run_id:
        raise RuntimeError("latest codex-inspection run has no id")
    detail_path = DEFAULT_CPAMP_DETAIL_PATH.format(id=run_id)
    detail = http_json(_join_url(base, detail_path), key=key, timeout=timeout)
    return detail, {
        "path": path,
        "detail_path": detail_path,
        "run_id": run_id,
        "run_status": run.get("status"),
        "run_finished_at_ms": run.get("finishedAtMs"),
        "run_target_types": (run.get("settings") or {}).get("targetTypes")
        if isinstance(run.get("settings"), dict)
        else None,
    }


def _configured_paths(cfg: dict[str, Any], explicit_path: str = "") -> list[str]:
    if explicit_path:
        return [explicit_path]
    raw = cfg.get("cpamp_inspect_path") or cfg.get("cpamp_inspect_paths") or ""
    if isinstance(raw, str) and raw.strip():
        return [x.strip() for x in raw.split(",") if x.strip()]
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return list(DEFAULT_CPAMP_PATHS)


def fetch_cpamp_targets(
    cfg: dict[str, Any],
    *,
    base: str = "",
    key: str = "",
    path: str = "",
    states: set[str] | None = None,
    timeout: float = 6.0,
    cache_path: Path = CPAMP_CACHE,
    emails_cache_path: Path = CPAMP_EMAILS_CACHE,
    fallback_cache: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    base = (base or str(cfg.get("cpamp_inspect_base") or "") or DEFAULT_CPAMP_BASE).strip()
    key = resolve_cpamp_key(cfg, key)
    states = states if states is not None else set(DEFAULT_REAUTH_STATES)
    errors: list[str] = []

    for candidate in _configured_paths(cfg, path):
        url = _join_url(base, candidate)
        try:
            payload, fetch_meta = _fetch_cpamp_payload(
                base=base,
                key=key,
                path=candidate,
                timeout=timeout,
            )
            targets = normalize_cpamp_targets(payload, states=states)
            meta = {
                "ok": True,
                "source": "cpamp",
                "base": base,
                "path": candidate,
                "url": url,
                "target_count": len(targets),
                "states": sorted(states),
                "fetched_at": iso_now(),
                **fetch_meta,
            }
            write_target_cache(targets, meta, cache_path, emails_cache_path)
            return targets, meta
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{candidate}: {exc}")

    if fallback_cache and cache_path.is_file():
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        targets = data.get("targets") if isinstance(data, dict) else []
        if isinstance(targets, list):
            meta = {
                "ok": True,
                "source": "cpamp-cache",
                "target_count": len(targets),
                "cache_path": str(cache_path),
                "errors": errors[-5:],
                "fetched_at": iso_now(),
            }
            return [x for x in targets if isinstance(x, dict)], meta

    raise RuntimeError("CPAMP target fetch failed: " + " | ".join(errors[-6:]))


def _strip_known_admin_path(base: str) -> str:
    value = (base or DEFAULT_GROK2API_BASE).strip().rstrip("/")
    if value.endswith("/api/admin/v1"):
        return value[: -len("/api/admin/v1")]
    if value.endswith("/admin/api"):
        return value[: -len("/admin/api")]
    return value or DEFAULT_GROK2API_BASE


def _grok2api_url(base: str, path: str) -> str:
    root = _strip_known_admin_path(base)
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return root.rstrip("/") + "/api/admin/v1/" + path.lstrip("/")


def _read_simple_yaml_section_value(path: Path, section: str, name: str) -> str:
    if not path.is_file():
        return ""
    current = ""
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not raw.startswith((" ", "\t")) and line.endswith(":"):
            current = line[:-1].strip()
            continue
        if current != section or ":" not in line:
            continue
        key, value = line.strip().split(":", 1)
        if key.strip() == name:
            return value.strip().strip("'\"")
    return ""


def resolve_grok2api_login(
    cfg: dict[str, Any],
    *,
    username: str = "",
    password: str = "",
) -> tuple[str, str]:
    user = (
        username
        or os.environ.get("GROK2API_ADMIN_USERNAME")
        or os.environ.get("GROK2API_USERNAME")
        or str(cfg.get("grok2api_inspect_username") or "")
        or str(cfg.get("grok2api_admin_username") or "")
    ).strip()
    pwd = (
        password
        or os.environ.get("GROK2API_ADMIN_PASSWORD")
        or os.environ.get("GROK2API_PASSWORD")
        or str(cfg.get("grok2api_inspect_password") or "")
        or str(cfg.get("grok2api_admin_password") or "")
    ).strip()
    if user and pwd:
        return user, pwd

    config_path = Path(
        os.environ.get("GROK2API_CONFIG")
        or str(cfg.get("grok2api_config_path") or "")
        or "/Users/will/Project/study/grok2api/config.yaml"
    )
    if not user:
        user = _read_simple_yaml_section_value(config_path, "bootstrapAdmin", "username")
    if not pwd:
        pwd = _read_simple_yaml_section_value(config_path, "bootstrapAdmin", "password")
    return user.strip(), pwd.strip()


def resolve_grok2api_token(
    cfg: dict[str, Any],
    *,
    base: str,
    token: str = "",
    username: str = "",
    password: str = "",
    timeout: float = 6.0,
) -> tuple[str, dict[str, Any]]:
    raw = (
        token
        or os.environ.get("GROK2API_ADMIN_TOKEN")
        or os.environ.get("GROK2API_ACCESS_TOKEN")
        or str(cfg.get("grok2api_inspect_token") or "")
        or str(cfg.get("grok2api_admin_token") or "")
        or str(cfg.get("grok2api_access_token") or "")
    ).strip()
    if raw:
        return raw, {"auth": "token"}

    user, pwd = resolve_grok2api_login(cfg, username=username, password=password)
    if not user or not pwd:
        raise RuntimeError(
            "grok2api auth missing: set GROK2API_ADMIN_TOKEN or "
            "GROK2API_ADMIN_USERNAME/GROK2API_ADMIN_PASSWORD"
        )

    payload = http_json_request(
        "POST",
        _grok2api_url(base, "/auth/login"),
        headers=_grok2api_headers(),
        body={"username": user, "password": pwd},
        timeout=timeout,
    )
    data = _data_envelope(payload)
    tokens = data.get("tokens") if isinstance(data, dict) else {}
    access = tokens.get("accessToken") if isinstance(tokens, dict) else ""
    if not access:
        raise RuntimeError("grok2api login succeeded but accessToken is missing")
    return str(access), {"auth": "login", "username": user}


def normalize_grok2api_targets(payload: Any) -> list[dict[str, Any]]:
    data = _data_envelope(payload)
    rows: list[dict[str, Any]]
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        rows = [x for x in data["items"] if isinstance(x, dict)]
    elif isinstance(data, list):
        rows = [x for x in data if isinstance(x, dict)]
    else:
        rows = []

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        email = _email_from_row(row).lower()
        if not email or "@" not in email or email in seen:
            continue
        seen.add(email)
        state = str(_first(row, "authStatus", "status") or "").strip()
        reason = str(_first(row, "lastError", "lastRefreshErrorCode", "authStatus") or "reauthRequired").strip()
        failed = _int_from(row, "failureCount", "refreshFailureCount") or 0
        out.append(
            {
                "email": email,
                "source": "grok2api",
                "reason": reason[:240],
                "state": state or "unknown",
                "failed": failed,
                "auth_index": "",
                "name": str(_first(row, "name") or f"xai-{email}.json"),
                "grok2api_id": str(_first(row, "id") or ""),
                "provider": str(_first(row, "provider") or ""),
                "raw": row,
            }
        )
    return out


def fetch_grok2api_targets(
    cfg: dict[str, Any],
    *,
    base: str = "",
    token: str = "",
    username: str = "",
    password: str = "",
    provider: str = "",
    status: str = "",
    timeout: float = 6.0,
    page_size: int = 2000,
    cache_path: Path = GROK2API_CACHE,
    emails_cache_path: Path = GROK2API_EMAILS_CACHE,
    fallback_cache: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    base = (
        base
        or str(cfg.get("grok2api_inspect_base") or "")
        or str(cfg.get("grok2api_admin_base") or "")
        or str(cfg.get("grok2api_remote_base") or "")
        or DEFAULT_GROK2API_BASE
    ).strip()
    base = _strip_known_admin_path(base)
    provider = (
        provider
        or os.environ.get("GROK2API_REAUTH_PROVIDER")
        or str(cfg.get("grok2api_inspect_provider") or "")
        or DEFAULT_GROK2API_PROVIDER
    ).strip()
    status = (
        status
        or os.environ.get("GROK2API_REAUTH_STATUS")
        or str(cfg.get("grok2api_inspect_status") or "")
        or DEFAULT_GROK2API_STATUS
    ).strip()
    page_size = max(1, min(int(page_size or 2000), 2000))

    try:
        access, auth_meta = resolve_grok2api_token(
            cfg,
            base=base,
            token=token,
            username=username,
            password=password,
            timeout=timeout,
        )
        all_targets: list[dict[str, Any]] = []
        total = 0
        page = 1
        while True:
            query = {
                "page": str(page),
                "pageSize": str(page_size),
            }
            if provider and provider.lower() not in {"*", "all"}:
                query["provider"] = provider
            if status and status.lower() not in {"*", "all"}:
                query["status"] = status
            url = _grok2api_url(base, "/accounts") + "?" + urllib.parse.urlencode(query)
            payload = http_json_request(
                "GET",
                url,
                headers=_grok2api_headers(access),
                timeout=timeout,
            )
            data = _data_envelope(payload)
            targets = normalize_grok2api_targets(data)
            all_targets.extend(targets)
            if isinstance(data, dict):
                try:
                    total = int(data.get("total") or 0)
                except Exception:
                    total = 0
                items = data.get("items")
                item_count = len(items) if isinstance(items, list) else len(targets)
            else:
                item_count = len(targets)
            if item_count <= 0:
                break
            if total and len(all_targets) >= total:
                break
            if item_count < page_size:
                break
            page += 1

        # Deduplicate across pages defensively.
        deduped: list[dict[str, Any]] = []
        seen: set[str] = set()
        for target in all_targets:
            email = str(target.get("email") or "").lower()
            if email and email not in seen:
                seen.add(email)
                deduped.append(target)

        meta = {
            "ok": True,
            "source": "grok2api",
            "base": base,
            "provider": provider,
            "status": status,
            "target_count": len(deduped),
            "total": total,
            "page_size": page_size,
            "fetched_at": iso_now(),
            **auth_meta,
        }
        write_target_cache(deduped, meta, cache_path, emails_cache_path)
        return deduped, meta
    except Exception as exc:  # noqa: BLE001
        if fallback_cache and cache_path.is_file():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            targets = data.get("targets") if isinstance(data, dict) else []
            if isinstance(targets, list):
                meta = {
                    "ok": True,
                    "source": "grok2api-cache",
                    "target_count": len(targets),
                    "cache_path": str(cache_path),
                    "error": str(exc),
                    "fetched_at": iso_now(),
                }
                return [x for x in targets if isinstance(x, dict)], meta
        raise RuntimeError(f"grok2api target fetch failed: {exc}") from exc


def write_target_cache(
    targets: list[dict[str, Any]],
    meta: dict[str, Any],
    cache_path: Path = CPAMP_CACHE,
    emails_cache_path: Path = CPAMP_EMAILS_CACHE,
) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps({"meta": meta, "targets": targets}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    emails_cache_path.write_text(
        "".join(f"{t.get('email','')}\n" for t in targets if t.get("email")),
        encoding="utf-8",
    )


def _parse_states(raw: str) -> set[str]:
    if not raw.strip():
        return set(DEFAULT_REAUTH_STATES)
    if raw.strip().lower() in {"all", "*"}:
        return set()
    return {x.strip().lower() for x in raw.split(",") if x.strip()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", default="cpamp", choices=["cpamp", "grok2api"])
    ap.add_argument("--base", default="")
    ap.add_argument("--key", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--username", default="")
    ap.add_argument("--password", default="")
    ap.add_argument("--path", default="")
    ap.add_argument("--states", default="reauth")
    ap.add_argument("--provider", default="")
    ap.add_argument("--status", default="")
    ap.add_argument("--timeout", type=float, default=6.0)
    ap.add_argument("--fallback-cache", action="store_true")
    ap.add_argument("--format", choices=["json", "txt"], default="txt")
    args = ap.parse_args()

    cfg = load_config()
    if args.source == "grok2api":
        targets, meta = fetch_grok2api_targets(
            cfg,
            base=args.base,
            token=args.token or args.key,
            username=args.username,
            password=args.password,
            provider=args.provider,
            status=args.status,
            timeout=args.timeout,
            fallback_cache=args.fallback_cache,
        )
    else:
        targets, meta = fetch_cpamp_targets(
            cfg,
            base=args.base,
            key=args.key,
            path=args.path,
            states=_parse_states(args.states),
            timeout=args.timeout,
            fallback_cache=args.fallback_cache,
        )
    if args.format == "json":
        print(json.dumps({"meta": meta, "targets": targets}, ensure_ascii=False, indent=2))
    else:
        for t in targets:
            print(t["email"])
        detail = meta.get("path") or meta.get("provider") or "-"
        print(f"# count={len(targets)} source={meta.get('source')} detail={detail}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
