# grok-acc · 稳定开箱 Grok 注册机

基于两份现有项目（`grok_reg-share` + `grok_bytao`）合并的 **开箱即用** 版本。

默认场景：

- **邮箱**：Cloudflare 自定义域名邮箱（`cloudflare_temp_email` admin API）
- **代理**：本机 **Clash** `http://127.0.0.1:7890`
- **产物**：
  - `accounts_cli.txt` → `email----password----sso`
  - `cpa_auths/xai-*.json` → 免费 Grok 4.5 / CLIProxyAPI OIDC

> SSO ≠ OIDC。免费 Grok 4.5 必须再 mint OIDC，不能只用 sso JWT。

---

## 合并了什么

| 来源 | 保留能力 |
|------|----------|
| **reg-share** | 更完整的 OIDC mint、cookie banner 处理、网络瞬时错误重试、debug 截图 |
| **bytao** | 认证代理本地桥接、Resin 粘性会话、CPA management 上传、`cpa_proxy=direct` |

稳定性默认：

- 注册并发建议先 `1`
- mint workers 默认 `1`
- 有头浏览器（`cpa_headless=false`）
- mint 独立 Chromium + turnstilePatch
- Clash 本地代理，不默认开 sticky

---

## 环境要求

- macOS / Linux（OIDC 建议有桌面 `DISPLAY`；纯 headless 易被 CF 拦）
- Python **3.12 / 3.13**（推荐 3.13）
- Chromium / Chrome
- Clash 已开系统/HTTP 代理，常见端口 **7890**
- Cloudflare 邮箱 Worker API（可创建地址 + 读信）

可选工具：

```bash
# 推荐
brew install mise uv chromium   # macOS 示例
# 或只用 uv + 系统 python3.13
```

---

## 5 分钟开箱

### 1) 安装依赖

```bash
cd /path/to/grok-acc
cp config.example.json config.json
# 没有 mise 时：
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install 'DrissionPage>=4.1' 'curl_cffi>=0.7'
# 或
uv sync
```

### 2) 填 `config.json`（你的场景）

只改这几项就能跑：

```json
{
  "email_provider": "cloudflare",
  "cloudflare_api_base": "https://你的邮箱API域名",
  "cloudflare_api_key": "你的admin密码",
  "cloudflare_auth_mode": "x-admin-auth",
  "cloudflare_path_accounts": "/admin/new_address",
  "cloudflare_path_messages": "/api/mails",
  "defaultDomains": "mail.yourdomain.com",
  "proxy": "http://127.0.0.1:7890",
  "cpa_proxy": "http://127.0.0.1:7890",
  "cpa_export_enabled": true,
  "cpa_auth_dir": "./cpa_auths",
  "cpa_headless": false
}
```

说明：

| 字段 | 你怎么填 |
|------|----------|
| `cloudflare_api_base` | CF 临时邮 Worker/API 根，不要末尾 `/` |
| `cloudflare_api_key` | admin 密码（`x-admin-auth`） |
| `defaultDomains` | 你的收信域名；多个用逗号分隔，会轮换 |
| `proxy` | Clash HTTP 端口，默认 `7890` |
| `cpa_proxy` | mint 代理；一般与 Clash 相同。若 mint 想直连填 `"direct"` |

若你的 CF 接口是公开创建而不是 admin：

```json
"cloudflare_auth_mode": "bearer",
"cloudflare_path_accounts": "/api/new_address",
"cloudflare_path_messages": "/api/mails"
```

### 3) 确认 Clash

```bash
# 代理要能访问 accounts.x.ai / grok.com
curl -I --proxy http://127.0.0.1:7890 https://accounts.x.ai
```

### 4) 先测邮箱

```bash
uv run python cf_mail_debug.py
# 或
python cf_mail_debug.py
```

### 5) 注册 1 个号（稳）

```bash
# macOS 一般不需要 DISPLAY；Linux 桌面：
export DISPLAY=${DISPLAY:-:0}

uv run python register_cli.py --extra 1 --threads 1
```

成功后看：

```text
accounts_cli.txt
cpa_auths/xai-<email>.json
```

批量：

```bash
uv run python register_cli.py --extra 5 --threads 1 --mint-workers 1
# 机器稳了再试 threads=2
```

GUI（可选）：

```bash
uv run python grok_register_ttk.py
```

Web 控制台（可选）：

```bash
uv run python web_panel.py
# http://127.0.0.1:8787
```

Web 控制台可管理注册调度、Clash 节点、关键配置、日志查看，以及 CPAMP/grok2api 补号目标源的预览与启动/停止。

---

## 产物链路

```text
Cloudflare 域名邮箱
   → accounts.x.ai 注册
   → accounts_cli.txt (SSO)
   → device-auth OIDC mint（独立有头 Chromium + turnstilePatch）
   → cpa_auths/xai-*.json
   → 可选：复制到 CPA hotload / management 上传
   → CLIProxyAPI model=grok-4.5
```

---

## 常用命令

```bash
# 再注册 N 个（推荐，不覆盖已有账本计数逻辑）
uv run python register_cli.py --extra 3 --threads 1

# 只补 OIDC（已有 accounts_cli.txt）
uv run python scripts/backfill_cpa_xai_from_accounts.py

# 按远端 CPAMP 巡检结果补重新登录号
uv run python scripts/reauth_targets.py --source cpamp --format txt
uv run python scripts/reauth_failed_cpa.py --target-source cpamp --dry-run --limit 10

# 按 grok2api reauthRequired 账号补重新登录号
uv run python scripts/reauth_targets.py --source grok2api --format txt
uv run python scripts/reauth_failed_cpa.py --target-source grok2api --dry-run --limit 10

# 语法检查
make check
```

---

## 可选增强

### 1) 带账号密码的代理

`proxy` 支持：

```json
"proxy": "http://user:pass@host:port"
```

Chromium 本身不能把 user:pass 塞进 `--proxy-server`，本项目会自动起 **本地认证桥**。

### 2) Resin 粘性会话

仅当上游代理支持 `platform.account` 用户名格式时：

```json
"resin_sticky_enabled": true,
"resin_account_prefix": "grok"
```

Clash 本地通常保持 `false`。

### 3) 自动上传到 CLIProxyAPI

```json
"cpa_management_upload_enabled": true,
"cpa_management_base": "http://127.0.0.1:8317",
"cpa_management_key": "你的管理密码"
```

### 4) 推远端 grok2api SSO 池

```json
"grok2api_auto_add_remote": true,
"grok2api_remote_base": "http://127.0.0.1:8000/admin/api",
"grok2api_remote_app_key": "xxx",
"grok2api_pool_name": "ssoBasic"
```

### 5) 远端巡检/过滤结果补号

```json
"reauth_target_source": "cpamp",
"cpamp_inspect_base": "https://cpamp.example.com/",
"cpamp_inspect_path": "",
"cpamp_reauth_states": "reauth",
"grok2api_inspect_base": "http://127.0.0.1:8000",
"grok2api_inspect_provider": "grok_build",
"grok2api_inspect_status": "reauthRequired"
```

`reauth_target_source=cpamp` 后，nightly/runner 无参数启动会优先从 CPAMP 最新完成的 `/v0/management/codex-inspection/runs` 巡检详情中取 `action=reauth` 的账号；如果暂时没有完成态 run，会使用最新 run 已产出的结果。筛选同时兼容 `statusCode=401`、`errorKind=auth_invalid` 这类认证失效证据；手工传 `--emails-file` 时仍走本地文件。拉取成功会缓存到 `logs/reauth_cpamp_targets.json` 和 `logs/reauth_cpamp_targets.txt`，夜跑带 `--fallback-cache` 时远端短暂失败可用上次缓存。

`reauth_target_source=grok2api` 后，会登录 grok2api 管理 API，读取 `/api/admin/v1/accounts?provider=grok_build&status=reauthRequired&pageSize=2000`。认证优先使用 `GROK2API_ADMIN_TOKEN` / `GROK2API_ACCESS_TOKEN`；没有 token 时使用 `GROK2API_ADMIN_USERNAME` + `GROK2API_ADMIN_PASSWORD` 登录；本机开发环境可从 `/Users/will/Project/study/grok2api/config.yaml` 的 bootstrap admin 读取。拉取结果缓存到 `logs/reauth_grok2api_targets.json` 和 `logs/reauth_grok2api_targets.txt`。

---

## 目录结构

```text
grok-acc/
├── register_cli.py          # 主 CLI：多线程注册 + 异步 mint
├── grok_register_ttk.py     # 核心注册逻辑 + GUI
├── cpa_export.py            # 注册成功后 OIDC 导出 / CPA 上传
├── cpa_xai/                 # device-auth mint 库
├── scripts/                 # 调度、补号、导出与运维脚本
├── web/                     # Web 控制台模板与静态资源
├── docs/                    # 项目结构与维护说明
├── tab_pool.py              # 单浏览器多 tab / 会话清理
├── turnstilePatch/          # Cloudflare Turnstile 扩展
├── config.example.json      # 配置模板（复制为 config.json）
├── Makefile                 # 本地检查和常用命令
└── cf_mail_debug.py         # 邮箱联调
```

更完整的推送前结构说明见 [`docs/PROJECT_STRUCTURE.md`](docs/PROJECT_STRUCTURE.md)。

---

## 故障排查

| 现象 | 处理 |
|------|------|
| 打不开 accounts.x.ai | 先确认 Clash 7890；`curl --proxy http://127.0.0.1:7890 https://accounts.x.ai` |
| 创建邮箱失败 | 查 `cloudflare_api_base/key/path/auth_mode`；admin 模式必须配 `defaultDomains` |
| 收不到验证码 | 域名 DNS/路由、Worker 收信；换 `defaultDomains` 轮换域名 |
| Turnstile 卡住 | 保持有头；确认 `turnstilePatch` 被加载；降并发到 1 |
| mint 失败但注册成功 | 正常：`cpa_mint_required=false` 时 SSO 仍会落盘；再跑 backfill |
| Chromium 认证代理无效 | 用 `http://user:pass@host:port`，项目会本地桥接；HTTPS 上游代理暂不支持桥接 |
| Python 3.14 异常 | 换 3.12/3.13 |

---

## 推荐稳态参数

```json
{
  "register_threads": 1,
  "cpa_mint_workers": 1,
  "cpa_mint_queue_max": 2,
  "cpa_headless": false,
  "cpa_force_standalone": true,
  "cpa_mint_cookie_inject": true,
  "cpa_mint_browser_reuse": true,
  "proxy": "http://127.0.0.1:7890",
  "cpa_proxy": "http://127.0.0.1:7890"
}
```

先保证 `1` 线程稳定出号，再慢慢加吞吐。

---

## 免责声明

仅供学习与自用自动化研究。请遵守 xAI / 当地法律法规与服务条款，自行承担使用风险。
