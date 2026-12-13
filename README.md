# 回收设备串码查询与分拣工具 / Recycle Device Serial-Code Query & Sorting Tool

<!-- 截图占位：发布前可在此处放登录页 / 扫码装箱页截图，例如 ![登录页](docs/screenshot-login.png) -->
<!-- Screenshots placeholder: add login / scan-and-pack screenshots here before publishing. -->

[中文](#中文) · [English](#english)

---

## 中文

面向回收设备分拣现场的轻量 Web 工具：先把设备清单（Excel）导入系统，作业人员用扫码枪连续扫描设备串码，系统即时查询设备资料、按备注自动分组装箱，并统计每个人的扫码工作量。单文件后端、零第三方依赖，一台普通电脑或小服务器即可运行。

### 功能

- **登录与账号**：手机号 + 密码 + 图形验证码登录（验证码为纯 Python 生成的 PNG，无需 PIL）；密码以 PBKDF2-HMAC-SHA256 加盐哈希存储；“记住我”可在当天内免重复登录。管理员可在后台新增用户、重置密码、启用/停用账号；普通用户只能看自己的数据。
- **Excel 导入**：浏览器端解析 `.xlsx` / `.xls`（内置 SheetJS），自动识别表头（串码/序列号/SN、设备类型、型号、供应商、状态、备注等别名），预览后分批导入（每批 2000 行，可断点续传）。文件内重复串码自动去重（保留最后一条），与库中已有串码冲突时覆盖更新并给出统计；保留原始行数据，导出时可还原原表列。附 CSV 导入模板下载、历史导入批次查看，管理员可一键清空全部导入资料。
- **连续扫码装箱**：扫码枪回车即查即装，成功/未找到/重复扫码有不同提示音。按设备备注自动确定分类组（备注为“2年内”时再按供应商细分），每人每组独立维护当前箱号与箱内序号；箱号与他人冲突时会点名提示并要求确认，不会静默串箱。重复扫码只展示原装箱信息、不重复计数。支持查看全部箱号、查看箱内明细、重置箱号、单独更换某台设备的箱号（纠错）。
- **扫码统计**：个人今日/本周/本月/累计扫码量与成功数、按天明细；管理员可看今日排行与全部人员统计，并下钻查看指定人员的记录。
- **扫码记录与导出**：按人员、串码关键词、结果、日期筛选；导出 CSV、导出 Excel、或“导出查询结果”（按备注分子表、带分类组/箱号/箱标识/箱内序号/装箱时间）；可勾选去重（重复串码保留最后一次）、批量删除记录。扫码记录明细保留 30 天，之后仅保留计数。
- **侧边栏子工具入口**：入库扫码核对、工作量统计&按箱拆分、条码批量提取、列提取&分片导出四个入口是**外部独立页面的链接，不随本仓库提供**。在 `static/app.js` 的 `TOOLS` 中填入你自己部署的地址即可启用；留空时点击只会提示未配置。

### 技术栈

- 后端：Python 3 标准库（`http.server` 多线程）+ SQLite，**零第三方依赖**，无需 `pip install`。
- 前端：原生 HTML / CSS / JavaScript 单页应用，无构建步骤；Excel 解析使用随仓库提供的 SheetJS（`static/xlsx.full.min.js`，其版权归原作者，见下方许可说明）。
- 数据：单个 SQLite 文件（默认 `data/recycle.db`），首次启动自动建表并创建初始管理员。

### 环境要求

- Python 3.8 或更高版本（仅标准库）。
- 现代浏览器；扫码枪需设置为“扫描后自动回车”（也可手动输入串码）。

### 快速开始

```bash
git clone <本仓库地址>
cd recycle-serial-sorting
python3 server.py --host 127.0.0.1 --port 18095
```

然后打开 <http://127.0.0.1:18095/>。如需局域网其他设备访问，把 `--host` 改为 `0.0.0.0`（注意下方安全提示）。

### 演示账号（首次启动自动创建）

| 手机号 | 初始密码 | 角色 |
| --- | --- | --- |
| `13800000000` | `Demo@2026` | 管理员 |

> ⚠️ **正式使用前务必修改初始密码**：这是公开的演示口令，任何人都能查到。首次登录后请立即在「用户管理 → 修改我的密码」处改掉（新密码须含大小写字母和数字、至少 6 位），并为每位作业人员单独建账号，不要共用管理员账号扫码。也可在首次启动前用环境变量指定自己的初始账号（见下），这样演示口令根本不会被创建。

### 配置（环境变量，均可选）

| 环境变量 | 说明 | 默认值 |
| --- | --- | --- |
| `RECYCLE_DATA_DIR` | 数据目录（SQLite 文件所在处） | 项目下的 `data/` |
| `RECYCLE_BASE_PATH` | 挂载前缀，如反向代理到子路径时设为 `/recycle` | 空（根路径） |
| `RECYCLE_ADMIN_PHONE` | 初始管理员手机号（仅首次启动、用户表为空时生效） | `13800000000` |
| `RECYCLE_ADMIN_PASSWORD` | 初始管理员密码（仅首次启动生效） | `Demo@2026` |
| `RECYCLE_CORS_ORIGINS` | 跨域白名单，逗号分隔，如 `https://example.com,https://www.example.com` | 空（仅同源，不发 CORS 头） |
| `RECYCLE_COOKIE_DOMAIN` | 会话 Cookie 的 Domain，如 `.example.com`（跨子域名共享会话时才需要） | 空（host-only） |
| `RECYCLE_COOKIE_SECURE` | 设为 `1` 时给会话 Cookie 加 `Secure`（HTTPS 部署时建议开启） | 空 |

导入分片默认走同源相对路径。若部署环境对大请求体有限制、需让导入改走另一入口，可在 `static/app.js` 中设置 `IMPORT_BASE`（如 `https://example.com/recycle`），并相应配置服务端的 `RECYCLE_CORS_ORIGINS`（及必要时 `RECYCLE_COOKIE_DOMAIN`）。

### 部署与安全提示

- 本工具自带的是明文 HTTP 服务。**不要直接暴露到公网**；对外提供服务时请放在 HTTPS 反向代理（如 Nginx / Caddy）之后，并开启 `RECYCLE_COOKIE_SECURE=1`。
- 备份只需复制数据目录下的 `recycle.db`（建议停服或用 SQLite 在线备份方式复制，避免拷到写一半的文件）。
- `data/` 目录已在 `.gitignore` 中排除，数据库与真实业务数据不会被提交。

### 目录结构

```
server.py            后端（标准库 HTTP 服务 + SQLite + 全部 API）
static/index.html    前端页面
static/app.js        前端逻辑（含 TOOLS 子工具入口与 IMPORT_BASE 配置）
static/style.css     样式
static/assets-data.css 登录页配图（base64 数据 URI 内嵌）
static/xlsx.full.min.js  SheetJS（第三方，见许可说明）
data/                运行时数据（自动生成，已 gitignore）
```

### 许可

本项目代码以 MIT 许可发布，见 [LICENSE](LICENSE)。其中 `static/xlsx.full.min.js` 为 SheetJS 社区版（第三方组件，版权归 SheetJS 及其贡献者），按其自身许可条款使用；登录页配图（以 base64 数据 URI 内嵌于 `static/assets-data.css`，便于文本分发；如需换图可改回普通图片文件引用）为 AI 生成图片。

---

## English

A lightweight web tool for recycled-device sorting sites: import a device list (Excel) once, then operators scan device serial codes continuously with a barcode scanner. The system looks each device up instantly, packs it into boxes grouped automatically by remark, and tracks per-person scanning workload. Single-file backend, zero third-party dependencies — it runs on any ordinary PC or small server.

### Features

- **Login & accounts**: phone number + password + image captcha (the captcha PNG is generated in pure Python, no PIL needed). Passwords are stored as salted PBKDF2-HMAC-SHA256 hashes; "remember me" keeps you signed in for the rest of the day. Admins can create users, reset passwords, and enable/disable accounts; regular users only see their own data.
- **Excel import**: `.xlsx` / `.xls` files are parsed in the browser (bundled SheetJS) with automatic header detection (aliases for serial/SN, device type, model, supplier, status, remark), preview, and chunked upload (2,000 rows per chunk, resumable). Duplicate serials within the file are de-duplicated automatically (last row wins); serials already in the database are overwritten with a summary report. Original row data is kept so exports can reproduce the source columns. Includes a CSV import template, import-batch history, and an admin-only "clear all imported data" action.
- **Continuous scan-to-box packing**: each scan (scanner sends Enter) looks the device up and packs it immediately, with distinct beeps for success / not-found / duplicate. The category group is derived from the device remark (remark "2年内" / "within 2 years" is further split by supplier); every user keeps an independent current box number and in-box sequence per group. If a box number is already in use by another account, the system names that person and asks for confirmation instead of silently mixing boxes. Re-scanning a packed device only shows its existing packing info and does not double-count. Also: view all box numbers, inspect box contents, reset box numbers, and move a single device to another box (correction).
- **Workload stats**: per-user today / this week / this month / all-time scan counts and successes with daily breakdowns; admins additionally see today's ranking, all-staff stats, and can drill into any person's records.
- **Scan records & export**: filter by person, serial keyword, result, and date; export to CSV or Excel, or export the "query results" workbook (one sheet per remark, with group / box number / box label / in-box sequence / packing time). Optional de-duplication (keep only the last scan per serial) and bulk record deletion. Scan-record details are kept for 30 days, after which only the counters remain.
- **Sidebar sub-tool links**: the four entries (inbound scan check, workload stats & split-by-box, bulk barcode extraction, column extraction & chunked export) link to **external standalone pages that are not included in this repository**. Fill in your own deployed URLs in the `TOOLS` object in `static/app.js` to enable them; left empty, clicking only shows a "not configured" notice.

### Tech stack

- Backend: Python 3 standard library only (threaded `http.server`) + SQLite. **Zero third-party dependencies** — nothing to `pip install`.
- Frontend: vanilla HTML / CSS / JavaScript single-page app, no build step. Excel parsing uses the bundled SheetJS (`static/xlsx.full.min.js`, copyright its authors — see License).
- Data: a single SQLite file (default `data/recycle.db`), created automatically on first start together with the seed admin account.

### Prerequisites

- Python 3.8 or newer (standard library only).
- A modern browser; the barcode scanner should be configured to send Enter after each scan (manual typing also works).

### Quick start

```bash
git clone <this-repo-url>
cd recycle-serial-sorting
python3 server.py --host 127.0.0.1 --port 18095
```

Then open <http://127.0.0.1:18095/>. To reach it from other devices on your LAN, use `--host 0.0.0.0` (see the security notes below).

### Demo account (created automatically on first start)

| Phone | Initial password | Role |
| --- | --- | --- |
| `13800000000` | `Demo@2026` | Admin |

> ⚠️ **Change the initial password before any real use.** This is a public demo credential that anyone can look up. After the first login, change it immediately under "用户管理 → 修改我的密码" (User management → Change my password; the new password needs upper- and lower-case letters plus a digit, at least 6 characters), and create a separate account for each operator instead of sharing the admin account. Alternatively, set your own seed credentials via environment variables before the first start (below) so the demo password is never created.

### Configuration (environment variables, all optional)

| Variable | Description | Default |
| --- | --- | --- |
| `RECYCLE_DATA_DIR` | Data directory holding the SQLite file | `data/` in the project |
| `RECYCLE_BASE_PATH` | Mount prefix, e.g. `/recycle` behind a reverse proxy sub-path | empty (root) |
| `RECYCLE_ADMIN_PHONE` | Seed admin phone (first start only, while the users table is empty) | `13800000000` |
| `RECYCLE_ADMIN_PASSWORD` | Seed admin password (first start only) | `Demo@2026` |
| `RECYCLE_CORS_ORIGINS` | Cross-origin allowlist, comma-separated, e.g. `https://example.com,https://www.example.com` | empty (same-origin only, no CORS headers) |
| `RECYCLE_COOKIE_DOMAIN` | Session cookie Domain, e.g. `.example.com` (only needed to share the session across subdomains) | empty (host-only) |
| `RECYCLE_COOKIE_SECURE` | Set to `1` to add `Secure` to the session cookie (recommended for HTTPS) | empty |

Import chunks use a same-origin relative path by default. If your deployment limits large request bodies and imports must go through a different entry point, set `IMPORT_BASE` in `static/app.js` (e.g. `https://example.com/recycle`) and configure `RECYCLE_CORS_ORIGINS` (and `RECYCLE_COOKIE_DOMAIN` if needed) on the server accordingly.

### Deployment & security notes

- The built-in server speaks plain HTTP. **Do not expose it directly to the internet**; put it behind an HTTPS reverse proxy (e.g. Nginx / Caddy) and enable `RECYCLE_COOKIE_SECURE=1`.
- To back up, copy `recycle.db` from the data directory (stop the server first, or use SQLite's online backup, to avoid copying a half-written file).
- The `data/` directory is excluded via `.gitignore`, so the database and real business data are never committed.

### Project layout

```
server.py            Backend (stdlib HTTP server + SQLite + all APIs)
static/index.html    Frontend page
static/app.js        Frontend logic (incl. TOOLS sub-tool links and IMPORT_BASE)
static/style.css     Styles
static/assets-data.css Login-page artwork (embedded base64 data URI)
static/xlsx.full.min.js  SheetJS (third-party, see License)
data/                Runtime data (auto-created, gitignored)
```

### License

This project's code is released under the MIT License — see [LICENSE](LICENSE). `static/xlsx.full.min.js` is the SheetJS Community Edition (a third-party component, copyright SheetJS and its contributors) used under its own license terms; the login-page artwork (embedded as a base64 data URI in `static/assets-data.css` for text-only distribution; swap it back to a plain image-file reference if you prefer) is an AI-generated image.
