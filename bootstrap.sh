#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f config.json ]]; then
  cp config.example.json config.json
  echo "[+] created config.json — 请填写 Cloudflare 邮箱与确认 proxy=7890"
else
  echo "[=] config.json exists"
fi

if command -v uv >/dev/null 2>&1; then
  uv sync
  PY="uv run python"
elif [[ -x .venv/bin/python ]]; then
  PY=".venv/bin/python"
else
  python3 -m venv .venv
  # shellcheck disable=SC1091
  source .venv/bin/activate
  pip install -U pip
  pip install 'DrissionPage>=4.1' 'curl_cffi>=0.7' 'flask>=3.0'
  PY=".venv/bin/python"
fi

$PY - <<'PY'
import json, sys
from pathlib import Path
cfg = json.loads(Path('config.json').read_text(encoding='utf-8'))
cfg = {k:v for k,v in cfg.items() if not (isinstance(k,str) and (k.startswith('//') or k.startswith('#')))}
print('email_provider =', cfg.get('email_provider'))
print('proxy          =', cfg.get('proxy'))
print('cf_api_base    =', cfg.get('cloudflare_api_base'))
print('defaultDomains =', cfg.get('defaultDomains'))
missing = []
if cfg.get('email_provider') == 'cloudflare':
    for k in ('cloudflare_api_base','cloudflare_api_key','defaultDomains'):
        v = str(cfg.get(k) or '')
        if not v or v.startswith('YOUR_'):
            missing.append(k)
if missing:
    print('[!] 请先编辑 config.json 填写:', ', '.join(missing))
    sys.exit(2)
print('[+] config looks ready enough to try mail debug / register')
PY

echo
echo "Next:"
echo "  1) edit config.json"
echo "  2) $PY cf_mail_debug.py"
echo "  3) $PY register_cli.py --extra 1 --threads 1"
