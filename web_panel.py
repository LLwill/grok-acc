#!/usr/bin/env python3
"""Local web control panel for grok-acc registrar."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"
PID_FILE = LOG_DIR / "register_every_30m.pid"
STATUS_FILE = LOG_DIR / "scheduler_status.json"
STOP_FLAG = LOG_DIR / "scheduler.stop"
REAUTH_PID_FILE = LOG_DIR / "reauth_failed.pid"
REAUTH_STATUS_FILE = LOG_DIR / "reauth_failed_status.json"
REAUTH_STOP_FLAG = LOG_DIR / "reauth_failed.stop"
REAUTH_RUNNER = ROOT / "scripts" / "reauth_failed_runner.sh"
ACCOUNTS_FILE = ROOT / "accounts_cli.txt"
CONFIG_FILE = ROOT / "config.json"
PANEL_STATE_FILE = ROOT / "panel_state.json"
CPA_DIR = ROOT / "cpa_auths"
SCHEDULER = ROOT / "scripts" / "register_scheduler.py"
VENV_PY = ROOT / ".venv" / "bin" / "python"

DEFAULT_CLASH_API = os.environ.get("CLASH_API", "http://127.0.0.1:9090")
DEFAULT_CLASH_SECRET = os.environ.get("CLASH_SECRET", "")

app = Flask(
    __name__,
    template_folder=str(ROOT / "web" / "templates"),
    static_folder=str(ROOT / "web" / "static"),
    static_url_path="/static",
)


PANEL_TEMPLATE = "panel.html"


def py_bin() -> str:
    return str(VENV_PY if VENV_PY.is_file() else Path(os.sys.executable))


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_config_raw() -> dict[str, Any]:
    return load_json(CONFIG_FILE, {})


def public_config() -> dict[str, Any]:
    raw = load_config_raw()
    return {
        k: v
        for k, v in raw.items()
        if not (isinstance(k, str) and (k.startswith("//") or k.startswith("#")))
    }


def save_config_updates(updates: dict[str, Any]) -> dict[str, Any]:
    raw = load_config_raw()
    for k, v in updates.items():
        if str(k).startswith("//") or str(k).startswith("#"):
            continue
        raw[k] = v
    save_json(CONFIG_FILE, raw)
    return public_config()


def default_panel_state() -> dict[str, Any]:
    return {
        "clash_api": DEFAULT_CLASH_API,
        "clash_secret": DEFAULT_CLASH_SECRET,
        "auto_rotate_node": False,
        "preferred_group": "🚀 节点选择",
        "node_whitelist": [],
        # scheduler prefs (editable independently of running process status)
        "interval_sec": 1800,
        "jitter_sec": 300,
        "extra": 1,
        "threads": 1,
        "mint_workers": 1,
        # reauth prefs
        "reauth_limit": 0,
        "reauth_offset": 0,
        "reauth_sleep": 25,
        "reauth_jitter": 8,
        "reauth_timeout": 300,
        "reauth_no_resume": False,
        "reauth_fallback_cache": True,
        "reauth_use_terminal": False,
    }


def load_panel_state() -> dict[str, Any]:
    st = default_panel_state()
    st.update(load_json(PANEL_STATE_FILE, {}))
    return st


def save_panel_state(updates: dict[str, Any]) -> dict[str, Any]:
    st = load_panel_state()
    st.update(updates or {})
    save_json(PANEL_STATE_FILE, st)
    return st


def pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_scheduler_status() -> dict[str, Any]:
    status = load_json(STATUS_FILE, {})
    pid = None
    if PID_FILE.is_file():
        try:
            pid = int(PID_FILE.read_text().strip() or "0")
        except Exception:
            pid = None
    alive = bool(pid and pid_alive(pid))
    status["pid"] = pid if alive else (pid if pid_alive(pid or 0) else None)
    status["alive"] = alive
    if not alive:
        status.setdefault("phase", "stopped")
        status["running"] = False
    return status


def read_reauth_status() -> dict[str, Any]:
    status = load_json(REAUTH_STATUS_FILE, {})
    pid = None
    if REAUTH_PID_FILE.is_file():
        try:
            pid = int(REAUTH_PID_FILE.read_text().strip() or "0")
        except Exception:
            pid = None
    alive = bool(pid and pid_alive(pid))
    status["pid"] = pid if alive else (pid if pid_alive(pid or 0) else None)
    status["alive"] = alive
    status["stop_requested"] = REAUTH_STOP_FLAG.is_file()
    if not alive:
        status.setdefault("phase", "stopped")
        status["running"] = False
    return status


def reauth_config_view() -> dict[str, Any]:
    cfg = public_config()
    return {
        "reauth_target_source": cfg.get("reauth_target_source", ""),
        "cpamp_inspect_base": cfg.get("cpamp_inspect_base", "https://cpamp.example.com/"),
        "cpamp_inspect_path": cfg.get("cpamp_inspect_path", ""),
        "cpamp_inspect_timeout": cfg.get("cpamp_inspect_timeout", 6),
        "cpamp_reauth_states": cfg.get("cpamp_reauth_states", "reauth"),
        "grok2api_inspect_base": cfg.get("grok2api_inspect_base", "http://127.0.0.1:8000"),
        "grok2api_inspect_provider": cfg.get("grok2api_inspect_provider", "grok_build"),
        "grok2api_inspect_status": cfg.get("grok2api_inspect_status", "reauthRequired"),
        "grok2api_inspect_timeout": cfg.get("grok2api_inspect_timeout", 6),
    }


def reauth_panel_prefs() -> dict[str, Any]:
    st = load_panel_state()
    return {
        "reauth_limit": int(st.get("reauth_limit", 0) or 0),
        "reauth_offset": int(st.get("reauth_offset", 0) or 0),
        "reauth_sleep": float(st.get("reauth_sleep", 25) or 25),
        "reauth_jitter": float(st.get("reauth_jitter", 8) or 0),
        "reauth_timeout": float(st.get("reauth_timeout", 300) or 300),
        "reauth_no_resume": bool(st.get("reauth_no_resume", False)),
        "reauth_fallback_cache": bool(st.get("reauth_fallback_cache", True)),
        "reauth_use_terminal": bool(st.get("reauth_use_terminal", False)),
    }


def save_reauth_panel_prefs(data: dict[str, Any]) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    for key in ("reauth_limit", "reauth_offset"):
        if key in data:
            try:
                updates[key] = max(0, int(data[key]))
            except Exception:
                pass
    for key in ("reauth_sleep", "reauth_jitter", "reauth_timeout"):
        if key in data:
            try:
                updates[key] = max(0.0, float(data[key]))
            except Exception:
                pass
    for key in ("reauth_no_resume", "reauth_fallback_cache", "reauth_use_terminal"):
        if key in data:
            updates[key] = bool(data[key])
    if "reauth_timeout" in updates:
        updates["reauth_timeout"] = max(30.0, updates["reauth_timeout"])
    save_panel_state(updates)
    return reauth_panel_prefs()


def save_reauth_config(data: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "reauth_target_source",
        "cpamp_inspect_base",
        "cpamp_inspect_path",
        "cpamp_inspect_timeout",
        "cpamp_reauth_states",
        "grok2api_inspect_base",
        "grok2api_inspect_provider",
        "grok2api_inspect_status",
        "grok2api_inspect_timeout",
    }
    updates = {k: data[k] for k in allowed if k in data}
    for key in ("cpamp_inspect_timeout", "grok2api_inspect_timeout"):
        if key in updates:
            try:
                updates[key] = max(1.0, float(updates[key]))
            except Exception:
                updates.pop(key, None)
    source = str(updates.get("reauth_target_source", "")).strip().lower()
    if source in {"local", "none"}:
        updates["reauth_target_source"] = ""
    elif source in {"cpamp", "grok2api", ""}:
        updates["reauth_target_source"] = source
    elif "reauth_target_source" in updates:
        updates.pop("reauth_target_source", None)
    save_config_updates(updates)
    return reauth_config_view()


def _parse_reauth_states(raw: str) -> set[str]:
    text = (raw or "").strip()
    if not text:
        return {"reauth"}
    if text.lower() in {"*", "all"}:
        return set()
    return {x.strip().lower() for x in text.split(",") if x.strip()}


def preview_reauth_targets(data: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data or {}
    # Persist first, so preview reflects exactly what Start will use.
    if data:
        save_reauth_config(data)
        save_reauth_panel_prefs(data)
    cfg = public_config()
    source = str(cfg.get("reauth_target_source") or data.get("reauth_target_source") or "").strip().lower()
    if source in {"", "local", "none"}:
        return {
            "ok": True,
            "source": "local",
            "count": 0,
            "sample": [],
            "message": "local source uses CPA failed>0 or explicit email file; remote preview is not available",
        }
    try:
        if source == "cpamp":
            from scripts.reauth_targets import fetch_cpamp_targets

            targets, meta = fetch_cpamp_targets(
                cfg,
                states=_parse_reauth_states(str(cfg.get("cpamp_reauth_states") or "reauth")),
                timeout=float(cfg.get("cpamp_inspect_timeout") or 6),
                fallback_cache=bool(reauth_panel_prefs().get("reauth_fallback_cache")),
            )
        elif source == "grok2api":
            from scripts.reauth_targets import fetch_grok2api_targets

            targets, meta = fetch_grok2api_targets(
                cfg,
                timeout=float(cfg.get("grok2api_inspect_timeout") or 6),
                fallback_cache=bool(reauth_panel_prefs().get("reauth_fallback_cache")),
            )
        else:
            return {"ok": False, "error": f"unsupported source: {source}"}
    except Exception as e:
        return {"ok": False, "source": source, "error": str(e)}
    return {
        "ok": True,
        "source": meta.get("source") or source,
        "meta": {
            k: v
            for k, v in meta.items()
            if k not in {"username", "url"}
        },
        "count": len(targets),
        "sample": [t.get("email") for t in targets[:20] if t.get("email")],
    }


def parse_accounts() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not ACCOUNTS_FILE.is_file():
        return items
    cpa_names = {p.name for p in CPA_DIR.glob("xai-*.json")} if CPA_DIR.is_dir() else set()
    for line in ACCOUNTS_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("----")
        email = parts[0] if parts else ""
        password = parts[1] if len(parts) > 1 else ""
        sso = parts[2] if len(parts) > 2 else ""
        cpa_name = f"xai-{email}.json"
        items.append(
            {
                "email": email,
                "password": password,
                "sso": sso,
                "has_cpa": cpa_name in cpa_names,
                "cpa_file": cpa_name if cpa_name in cpa_names else "",
            }
        )
    return items


def list_logs() -> list[dict[str, Any]]:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    files = []
    for p in LOG_DIR.iterdir():
        if not p.is_file():
            continue
        if not (
            p.name.startswith("register_")
            or p.name.startswith("manual_")
            or p.name.startswith("scheduler")
            or p.name.startswith("panel")
            or p.name.startswith("reauth_")
        ):
            continue
        files.append(
            {
                "name": p.name,
                "size": p.stat().st_size,
                "mtime": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
            }
        )
    files.sort(key=lambda x: x["mtime"], reverse=True)
    return files


def clash_request(
    method: str,
    path: str,
    *,
    api: str | None = None,
    secret: str | None = None,
    body: dict | None = None,
    timeout: float = 4.0,
) -> Any:
    base = (api or load_panel_state().get("clash_api") or DEFAULT_CLASH_API).rstrip("/")
    sec = secret if secret is not None else (load_panel_state().get("clash_secret") or "")
    url = base + path
    data = None
    headers = {"Content-Type": "application/json"}
    if sec:
        headers["Authorization"] = f"Bearer {sec}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw:
                return {}
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Clash HTTP {e.code}: {raw[:200]}") from e
    except Exception as e:
        raise RuntimeError(str(e)) from e


def clash_status(api: str | None = None, secret: str | None = None) -> dict[str, Any]:
    try:
        ver = clash_request("GET", "/version", api=api, secret=secret)
        proxies = clash_request("GET", "/proxies", api=api, secret=secret).get("proxies") or {}
    except Exception as e:
        return {"ok": False, "error": str(e), "groups": {}, "current": {}}

    groups: dict[str, Any] = {}
    for name, info in proxies.items():
        if info.get("type") in {"Selector", "URLTest", "Fallback", "LoadBalance"}:
            groups[name] = {
                "type": info.get("type"),
                "now": info.get("now"),
                "all": info.get("all") or [],
            }

    preferred = load_panel_state().get("preferred_group") or "🚀 节点选择"
    current_group = preferred if preferred in groups else (
        "🚀 节点选择" if "🚀 节点选择" in groups else (next(iter(groups), "") or "")
    )
    current_node = (groups.get(current_group) or {}).get("now") or ""
    # if preferred group points to another selector, surface leaf if possible
    leaf = current_node
    if leaf in groups:
        leaf = groups[leaf].get("now") or leaf

    return {
        "ok": True,
        "version": (ver or {}).get("version"),
        "meta": (ver or {}).get("meta"),
        "groups": groups,
        "current": {"group": current_group, "node": current_node, "leaf": leaf},
        "exit_ip": "",
    }


def clash_switch(group: str, node: str, api: str | None = None, secret: str | None = None) -> dict[str, Any]:
    enc = urllib.parse.quote(group, safe="")
    clash_request("PUT", f"/proxies/{enc}", api=api, secret=secret, body={"name": node})
    st = load_panel_state()
    st["preferred_group"] = group
    st["last_node"] = node
    st["last_switch_at"] = now_iso()
    save_panel_state(st)
    return {"ok": True, "group": group, "node": node}


def clash_exit_ip(api: str | None = None, secret: str | None = None) -> dict[str, Any]:
    # Use system path through local mixed port if possible; simplest: request ip API via urllib direct
    # Prefer common IP echo services through local proxy 7890 from config.
    cfg = public_config()
    proxy = str(cfg.get("proxy") or "http://127.0.0.1:7890").strip()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    )
    for url in (
        "https://api.ipify.org?format=json",
        "https://ifconfig.me/ip",
        "https://ipinfo.io/ip",
    ):
        try:
            with opener.open(url, timeout=6) as resp:
                text = resp.read().decode("utf-8", errors="replace").strip()
            if text.startswith("{"):
                ip = json.loads(text).get("ip") or ""
            else:
                ip = text.split()[0]
            if ip:
                return {"ok": True, "ip": ip, "via_proxy": proxy}
        except Exception:
            continue
    return {"ok": False, "error": "exit ip probe failed", "via_proxy": proxy}


def maybe_rotate_node(payload: dict[str, Any] | None = None) -> dict[str, Any] | None:
    payload = payload or {}
    st = load_panel_state()
    auto = payload.get("auto_rotate_node")
    if auto is None:
        auto = st.get("auto_rotate_node")
    if not auto:
        return None
    api = payload.get("clash_api") or st.get("clash_api")
    secret = payload.get("clash_secret") if "clash_secret" in payload else st.get("clash_secret")
    info = clash_status(api=api, secret=secret)
    if not info.get("ok"):
        return {"ok": False, "error": info.get("error")}
    group = payload.get("preferred_group") or st.get("preferred_group") or info["current"].get("group")
    ginfo = (info.get("groups") or {}).get(group) or {}
    nodes = list(ginfo.get("all") or [])
    # if group points to region selectors, and whitelist empty, rotate among group options
    whitelist = st.get("node_whitelist") or []
    if whitelist:
        nodes = [n for n in nodes if n in whitelist]
    if not nodes:
        return {"ok": False, "error": f"no nodes in group {group}"}
    current = ginfo.get("now")
    # pick next
    try:
        idx = nodes.index(current)
        nxt = nodes[(idx + 1) % len(nodes)]
    except Exception:
        nxt = nodes[0]
    if nxt == current and len(nodes) > 1:
        nxt = nodes[1]
    clash_switch(group, nxt, api=api, secret=secret)
    return {"ok": True, "group": group, "node": nxt, "previous": current}


def start_scheduler(env_extra: dict[str, str] | None = None, rotate_payload: dict | None = None) -> dict[str, Any]:
    st = read_scheduler_status()
    if st.get("alive"):
        return {"ok": True, "message": "already running", "pid": st.get("pid")}
    if rotate_payload is not None:
        try:
            maybe_rotate_node(rotate_payload)
        except Exception:
            pass
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        STOP_FLAG.unlink(missing_ok=True)
    except Exception:
        pass
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    out = (LOG_DIR / "scheduler.nohup.out").open("a", encoding="utf-8")
    proc = subprocess.Popen(
        [py_bin(), "-u", str(SCHEDULER)],
        cwd=str(ROOT),
        stdout=out,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
    )
    for _ in range(25):
        time.sleep(0.15)
        st = read_scheduler_status()
        if st.get("alive"):
            break
    return {"ok": True, "launcher_pid": proc.pid, "status": read_scheduler_status()}


def stop_scheduler() -> dict[str, Any]:
    st = read_scheduler_status()
    pid = st.get("pid")
    STOP_FLAG.write_text("1", encoding="utf-8")
    if pid and pid_alive(int(pid)):
        try:
            try:
                os.killpg(int(pid), signal.SIGTERM)
            except Exception:
                os.kill(int(pid), signal.SIGTERM)
        except Exception as e:
            return {"ok": False, "error": str(e), "status": read_scheduler_status()}
    try:
        subprocess.run(
            ["pkill", "-f", str(ROOT / "register_cli.py")],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass
    time.sleep(0.7)
    st2 = read_scheduler_status()
    pid2 = st2.get("pid")
    if pid2 and pid_alive(int(pid2)):
        try:
            os.kill(int(pid2), signal.SIGKILL)
        except Exception:
            pass
        time.sleep(0.2)
    return {"ok": True, "status": read_scheduler_status()}


def build_reauth_args(data: dict[str, Any] | None = None) -> tuple[list[str], dict[str, str]]:
    data = data or {}
    if data:
        save_reauth_config(data)
        save_reauth_panel_prefs(data)
    cfg = public_config()
    prefs = reauth_panel_prefs()
    source = str(
        data.get("reauth_target_source")
        or cfg.get("reauth_target_source")
        or ""
    ).strip().lower()
    args: list[str] = []
    if source in {"cpamp", "grok2api"}:
        args += ["--target-source", source]
        if prefs.get("reauth_fallback_cache"):
            args.append("--fallback-cache")
    else:
        # Keep at least one explicit argument so the shell wrapper does not
        # auto-expand config.json's reauth_target_source.
        args += ["--offset", str(int(prefs.get("reauth_offset") or 0))]

    if prefs.get("reauth_no_resume"):
        args.append("--no-resume")
    limit = int(prefs.get("reauth_limit") or 0)
    offset = int(prefs.get("reauth_offset") or 0)
    if limit > 0:
        args += ["--limit", str(limit)]
    if offset > 0 and source in {"cpamp", "grok2api"}:
        args += ["--offset", str(offset)]

    env = {
        "SLEEP_SEC": str(float(prefs.get("reauth_sleep") or 25)),
        "JITTER_SEC": str(float(prefs.get("reauth_jitter") or 0)),
        "TIMEOUT_SEC": str(float(prefs.get("reauth_timeout") or 300)),
    }
    if prefs.get("reauth_use_terminal"):
        env["REAUTH_USE_TERMINAL"] = "1"
    return args, env


def start_reauth(data: dict[str, Any] | None = None) -> dict[str, Any]:
    st = read_reauth_status()
    if st.get("alive"):
        return {"ok": True, "message": "already running", "status": st}
    args, env_extra = build_reauth_args(data)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        REAUTH_STOP_FLAG.unlink(missing_ok=True)
    except Exception:
        pass
    env = os.environ.copy()
    env.update(env_extra)
    launcher_log = LOG_DIR / "reauth_panel_launcher.log"
    out = launcher_log.open("a", encoding="utf-8")
    out.write(f"[{now_iso()}] start {' '.join(args)} env={env_extra}\n")
    out.flush()
    proc = subprocess.Popen(
        ["bash", str(REAUTH_RUNNER), *args],
        cwd=str(ROOT),
        stdout=out,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
    )
    for _ in range(40):
        time.sleep(0.25)
        st = read_reauth_status()
        if st.get("alive") or st.get("phase") in {"starting", "working", "sleeping"}:
            break
    return {
        "ok": True,
        "launcher_pid": proc.pid,
        "args": args,
        "launcher_log": launcher_log.name,
        "status": read_reauth_status(),
    }


def request_stop_reauth() -> dict[str, Any]:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    REAUTH_STOP_FLAG.write_text("1", encoding="utf-8")
    return {"ok": True, "message": "stop requested", "status": read_reauth_status()}


def run_once(extra: int = 1, threads: int = 1, mint_workers: int = 1, rotate_payload: dict | None = None) -> dict[str, Any]:
    rotate_result = None
    if rotate_payload is not None:
        try:
            rotate_result = maybe_rotate_node(rotate_payload)
        except Exception as e:
            rotate_result = {"ok": False, "error": str(e)}
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_log = LOG_DIR / f"manual_{stamp}.log"
    cmd = [
        py_bin(),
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
        f.write(f"# manual cmd: {' '.join(cmd)}\n")
        if rotate_result:
            f.write(f"# clash_rotate: {json.dumps(rotate_result, ensure_ascii=False)}\n")
        f.flush()
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdout=f,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    return {"ok": True, "pid": proc.pid, "log": run_log.name, "clash_rotate": rotate_result}


@app.get("/")
def index():
    return render_template(PANEL_TEMPLATE)


@app.get("/api/status")
def api_status():
    accounts = parse_accounts()
    cpa_count = len(list(CPA_DIR.glob("xai-*.json"))) if CPA_DIR.is_dir() else 0
    panel_state = load_panel_state()
    try:
        clash = clash_status(api=panel_state.get("clash_api"), secret=panel_state.get("clash_secret"))
    except Exception as e:
        clash = {"ok": False, "error": str(e), "groups": {}, "current": {}}
    return jsonify(
        {
            "scheduler": read_scheduler_status(),
            "reauth": read_reauth_status(),
            "counts": {
                "accounts": len(accounts),
                "cpa_auths": cpa_count,
                "logs": len(list_logs()),
            },
            "panel_state": panel_state,
            "clash": clash,
            "time": now_iso(),
        }
    )


@app.get("/api/accounts")
def api_accounts():
    return jsonify({"items": parse_accounts()})


@app.get("/api/logs")
def api_logs():
    return jsonify({"files": list_logs()})


@app.get("/api/logs/<name>")
def api_log_content(name: str):
    safe = Path(name).name
    path = LOG_DIR / safe
    if not path.is_file():
        return jsonify({"error": "not found"}), 404
    tail = int(request.args.get("tail", "300"))
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return jsonify({"name": safe, "content": "\n".join(lines[-max(tail, 1) :]), "lines": len(lines)})


@app.get("/api/config")
def api_config_get():
    return jsonify({"config": public_config()})


@app.post("/api/config")
def api_config_post():
    data = request.get_json(force=True, silent=True) or {}
    allowed = {
        "email_provider",
        "defaultDomains",
        "cloudflare_api_base",
        "cloudflare_api_key",
        "cloudflare_auth_mode",
        "cloudflare_path_accounts",
        "cloudflare_path_messages",
        "proxy",
        "cpa_proxy",
        "cpa_export_enabled",
        "cpa_headless",
        "enable_nsfw",
        "resin_sticky_enabled",
        "reauth_target_source",
        "cpamp_inspect_base",
        "cpamp_inspect_path",
        "cpamp_inspect_timeout",
        "cpamp_reauth_states",
        "grok2api_inspect_base",
        "grok2api_inspect_provider",
        "grok2api_inspect_status",
        "grok2api_inspect_timeout",
    }
    updates = {k: data[k] for k in allowed if k in data}
    return jsonify({"ok": True, "config": save_config_updates(updates)})


@app.get("/api/panel-state")
def api_panel_state_get():
    return jsonify(load_panel_state())


@app.post("/api/panel-state")
def api_panel_state_post():
    data = request.get_json(force=True, silent=True) or {}
    allowed = {
        "clash_api",
        "clash_secret",
        "auto_rotate_node",
        "preferred_group",
        "node_whitelist",
        "interval_sec",
        "jitter_sec",
        "extra",
        "threads",
        "mint_workers",
        "reauth_limit",
        "reauth_offset",
        "reauth_sleep",
        "reauth_jitter",
        "reauth_timeout",
        "reauth_no_resume",
        "reauth_fallback_cache",
        "reauth_use_terminal",
    }
    updates = {k: data[k] for k in allowed if k in data}
    # normalize numeric scheduler fields
    for nk in ("interval_sec", "jitter_sec", "extra", "threads", "mint_workers", "reauth_limit", "reauth_offset"):
        if nk in updates:
            try:
                updates[nk] = int(updates[nk])
            except Exception:
                updates.pop(nk, None)
    for nk in ("reauth_sleep", "reauth_jitter", "reauth_timeout"):
        if nk in updates:
            try:
                updates[nk] = float(updates[nk])
            except Exception:
                updates.pop(nk, None)
    return jsonify({"ok": True, "state": save_panel_state(updates)})


@app.get("/api/reauth")
def api_reauth_get():
    return jsonify({
        "status": read_reauth_status(),
        "config": reauth_config_view(),
        "prefs": reauth_panel_prefs(),
    })


@app.post("/api/reauth/config")
def api_reauth_config_post():
    data = request.get_json(force=True, silent=True) or {}
    return jsonify({
        "ok": True,
        "config": save_reauth_config(data),
        "prefs": save_reauth_panel_prefs(data),
    })


@app.post("/api/reauth/preview")
def api_reauth_preview():
    data = request.get_json(force=True, silent=True) or {}
    result = preview_reauth_targets(data)
    status = 200 if result.get("ok") else 500
    return jsonify(result), status


@app.post("/api/reauth/start")
def api_reauth_start():
    data = request.get_json(force=True, silent=True) or {}
    return jsonify(start_reauth(data))


@app.post("/api/reauth/stop")
def api_reauth_stop():
    return jsonify(request_stop_reauth())


@app.get("/api/scheduler/prefs")
def api_scheduler_prefs_get():
    st = load_panel_state()
    return jsonify({
        "interval_sec": int(st.get("interval_sec", 1800) or 1800),
        "jitter_sec": int(st.get("jitter_sec", 300) or 0),
        "extra": int(st.get("extra", 1) or 1),
        "threads": int(st.get("threads", 1) or 1),
        "mint_workers": int(st.get("mint_workers", 1) or 1),
    })


@app.post("/api/scheduler/prefs")
def api_scheduler_prefs_post():
    data = request.get_json(force=True, silent=True) or {}
    updates = {}
    for k in ("interval_sec", "jitter_sec", "extra", "threads", "mint_workers"):
        if k in data:
            try:
                updates[k] = max(0, int(data[k]))
            except Exception:
                pass
    if "interval_sec" in updates:
        updates["interval_sec"] = max(60, updates["interval_sec"])
    if "extra" in updates:
        updates["extra"] = max(1, updates["extra"])
    if "threads" in updates:
        updates["threads"] = min(10, max(1, updates["threads"]))
    if "mint_workers" in updates:
        updates["mint_workers"] = min(10, max(0, updates["mint_workers"]))
    st = save_panel_state(updates)
    return jsonify({"ok": True, "prefs": {
        "interval_sec": st.get("interval_sec", 1800),
        "jitter_sec": st.get("jitter_sec", 300),
        "extra": st.get("extra", 1),
        "threads": st.get("threads", 1),
        "mint_workers": st.get("mint_workers", 1),
    }})


@app.get("/api/clash/status")
def api_clash_status():
    api = request.args.get("api") or None
    secret = request.args.get("secret")
    if secret is None:
        secret = load_panel_state().get("clash_secret")
    return jsonify(clash_status(api=api, secret=secret))


@app.post("/api/clash/switch")
def api_clash_switch():
    data = request.get_json(force=True, silent=True) or {}
    group = str(data.get("group") or "").strip()
    node = str(data.get("node") or "").strip()
    if not group or not node:
        return jsonify({"error": "group/node required"}), 400
    try:
        result = clash_switch(group, node, api=data.get("api"), secret=data.get("secret"))
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/clash/exit-ip")
def api_clash_exit_ip():
    return jsonify(clash_exit_ip(api=request.args.get("api"), secret=request.args.get("secret")))


@app.post("/api/scheduler/start")
def api_scheduler_start():
    data = request.get_json(force=True, silent=True) or {}
    st = load_panel_state()
    # merge request over saved prefs
    interval = int(data.get("interval_sec", st.get("interval_sec", 1800)) or 1800)
    jitter = int(data.get("jitter_sec", st.get("jitter_sec", 300)) or 0)
    extra = int(data.get("extra", st.get("extra", 1)) or 1)
    threads = int(data.get("threads", st.get("threads", 1)) or 1)
    mint_workers = int(data.get("mint_workers", st.get("mint_workers", threads)) or threads)
    interval = max(60, interval)
    extra = max(1, extra)
    threads = min(10, max(1, threads))
    mint_workers = min(10, max(0, mint_workers))

    save_panel_state({
        "interval_sec": interval,
        "jitter_sec": jitter,
        "extra": extra,
        "threads": threads,
        "mint_workers": mint_workers,
        **{
            k: data[k]
            for k in ("clash_api", "clash_secret", "auto_rotate_node", "preferred_group")
            if k in data
        },
    })
    env = {
        "INTERVAL_SEC": str(interval),
        "JITTER_SEC": str(jitter),
        "EXTRA": str(extra),
        "THREADS": str(threads),
        "MINT_WORKERS": str(mint_workers),
        "MAX_RUNS": str(int(data.get("max_runs", 0))),
    }
    data = {**data, "interval_sec": interval, "jitter_sec": jitter, "extra": extra, "threads": threads, "mint_workers": mint_workers}
    return jsonify(start_scheduler(env, rotate_payload=data))


@app.post("/api/scheduler/stop")
def api_scheduler_stop():
    return jsonify(stop_scheduler())


@app.post("/api/run-once")
def api_run_once():
    data = request.get_json(force=True, silent=True) or {}
    st = load_panel_state()
    extra = int(data.get("extra", st.get("extra", 1)) or 1)
    threads = int(data.get("threads", st.get("threads", 1)) or 1)
    mint_workers = int(data.get("mint_workers", st.get("mint_workers", threads)) or threads)
    extra = max(1, extra)
    threads = min(10, max(1, threads))
    mint_workers = min(10, max(0, mint_workers))
    save_panel_state({
        "extra": extra,
        "threads": threads,
        "mint_workers": mint_workers,
        **{
            k: data[k]
            for k in ("clash_api", "clash_secret", "auto_rotate_node", "preferred_group", "interval_sec", "jitter_sec")
            if k in data
        },
    })
    data = {**data, "extra": extra, "threads": threads, "mint_workers": mint_workers}
    return jsonify(
        run_once(
            extra=extra,
            threads=threads,
            mint_workers=mint_workers,
            rotate_payload=data,
        )
    )


def main() -> None:
    host = os.environ.get("PANEL_HOST", "127.0.0.1")
    port = int(os.environ.get("PANEL_PORT", "8787"))
    print(f"Grok-Acc panel: http://{host}:{port}", flush=True)
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
