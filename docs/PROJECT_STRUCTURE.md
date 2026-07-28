# Project Structure

`grok-acc` keeps runnable entrypoints at the repository root for compatibility, and groups reusable implementation, operations, and web assets by role.

```text
grok-acc/
├── register_cli.py              # Batch registration CLI
├── grok_register_ttk.py         # Core registration flow and optional GUI
├── web_panel.py                 # Flask API for the local control panel
├── cpa_export.py                # CPA OIDC export/upload helpers
├── tab_pool.py                  # Browser tab/session pooling helpers
├── cpa_xai/                     # Device OAuth minting package
├── scripts/                     # Operational and reauth scripts
├── web/
│   ├── templates/panel.html     # Web panel HTML
│   └── static/                  # Web panel CSS/JS
├── turnstilePatch/              # Chromium extension loaded during auth
├── docs/                        # Maintainer-facing documentation
├── config.example.json          # Versioned config template
├── .env.example                 # Optional environment-variable template
├── pyproject.toml / uv.lock     # Python dependency metadata
└── Makefile                     # Local verification and common commands
```

## Runtime Files

The following files are local runtime state and must not be pushed:

- `config.json`, `.env`: secrets and machine-specific settings.
- `accounts_cli*.txt`: account ledger with credentials.
- `cpa_auths/`: generated OIDC documents.
- `logs/`: runner status, process ids, target caches, and worker logs.
- `panel_state.json`: local web panel preferences.
- `screenshots/`, `cookies/`: browser debug/runtime artifacts.

## Push Checklist

Before pushing a branch, run:

```bash
make check
git status --short
```

Then confirm `git status` does not include account ledgers, auth JSON files, logs, local config, screenshots, or browser cache output.
