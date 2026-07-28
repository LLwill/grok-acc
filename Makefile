.PHONY: check panel reauth-preview status clean-pyc

PY ?= .venv/bin/python
ifeq ($(wildcard $(PY)),)
PY := python3
endif

check:
	$(PY) -m py_compile \
		grok_register_ttk.py \
		register_cli.py \
		cpa_export.py \
		tab_pool.py \
		web_panel.py \
		cpa_xai/*.py \
		scripts/*.py

panel:
	PANEL_HOST=127.0.0.1 PANEL_PORT=8787 $(PY) -u web_panel.py

reauth-preview:
	$(PY) scripts/reauth_targets.py --source cpamp --format txt --fallback-cache

status:
	$(PY) -m json.tool logs/reauth_failed_status.json

clean-pyc:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete
