# Zotero SI Auto-Attach Server (远程兜底下载服务端)

配套 [zotero-si-auto-attach (`v1.1.0+`)](https://github.com/wxs0625/zotero-si-auto-attach) 的远程兜底下载服务端，基于 **FastAPI + httpx + curl_cffi** 构建。

当客户端处于校外或无数据库订阅权限的环境（本地请求返回 `401/403`、登录页或抓取失败）时，Zotero 插件会自动调用部署在校内服务器、实验室主机或已授权网络节点上的本服务端，代为抓取 **正文 `Full Text PDF`** 与 **支撑文献 `Supporting Information`**（支持 `.pdf`、`.docx`、`.doc`，Word 文件返回后由 Zotero 客户端自动在本地静默转 PDF）。

---

## ✨ 核心能力

- **完整兼容客户端 `v1.1.0+` 协议**：
  - 健康检查接口：`GET /api/v1/health`、`/health`、`/ping`
  - 抓取接口：`POST /api/v1/fetch`
  - 缓存文件下载：`GET /files/{filename}`（同时兼容 `url` 相对路径与 `base64` 内联响应模式）
  - 鉴权支持：同时兼容 `Authorization: Bearer <token>` 与 `X-API-Key: <token>`
- **后台可视化管理面板（`/` 或 `/admin`）**：
  - 管理员账号密码初始化、登录、修改密码与会话保持；
  - 一键**批量生成随机 API Key**，支持复制、导出 CSV；
  - 为**每个 API Key 设置每日可下载论文数量上限**（`0` 为不限，按同一篇论文/当天去重计次，抓取失败不扣配额，超出返回 `429`）；
  - 可视化配置返回模式、Unpaywall OA 邮箱、Elsevier TDM Key、缓存保存路径与一键清空缓存。
- **多出版商适配与智能解析**：
  - 支持 **Wiley**（含 `data-suppl` / `/doi/suppl/` 子页二次抓取与 `/doi/pdfdirect/`）、**ACS**（Atypon & Silverchair）、**RSC**、**Nature Portfolio & Springer**（含 `MOESM` 与 CDN 公式合成）、**Elsevier / ScienceDirect / Cell Press**（含 PII 提取与 `ars.els-cdn.com` 直连探测）、**Science / AAAS**、**arXiv**、**MDPI** 及通用学术页面。
  - 自动过滤 `Peer Review File`、`Reporting Summary`、视频、压缩包、ScienceDirect 正文合并重复文件等非 SI 杂项。
- **磁盘缓存与并发去重**：
  - 按论文（DOI / URL）生成缓存键与异步并发锁，避免重复下载；
  - 下载二进制前严格校验 `%PDF-` / `PK\x03\x04` / `\xd0\xcf\x11\xe0` 魔数，绝不把登录页 HTML 当成 PDF 返回。

---

## 🚀 快速启动

### 1. Docker Compose 部署（推荐）

```bash
git clone https://github.com/wxs0625/zotero-si-auto-attach-server.git
cd zotero-si-auto-attach-server
cp .env.example .env
# 按需编辑 .env 中的 PORT、HOST_CACHE_DIR 等配置
docker compose up -d --build
```

默认监听 `http://0.0.0.0:8010`。

### 2. 本地 / 虚拟环境运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
python run.py
```

---

## 📱 普通用户中心（Zotero 账户验证注册 / 查询 API Key）

普通用户在浏览器直接访问：

- `http://<你的服务器IP>:8010/`（或 `/register`）

1. **Zotero 账户验证注册**：
   - 用户输入自己的 **Zotero API Key**（在 [zotero.org/settings/keys](https://www.zotero.org/settings/keys/new) 免费创建，保持只读即可，安全透明）；
   - 也支持公开了个人资料的用户直接输入 **Zotero User ID**；
   - 服务端直接请求 Zotero 官方 API（`api.zotero.org`）核验身份并提取用户的真实用户名与 User ID。
2. **自动分配 API Key 与每日配额**：
   - 验证通过后自动为该 Zotero 账户创建专属 API Key（`sia_...`）并分配每日下载配额（默认 20 篇/天）；
   - 若该账户此前已注册过，系统会自动找回已有 Key 并展示今日下载进度与剩余额度。
3. **极简客户端配置**：
   - 页面提供「一键复制 API Key」与「一键复制服务地址」按钮，附带 Zotero 桌面端 3 步配置指引。

---

## 🖥️ Web 管理后台使用指南

服务启动后，在浏览器打开：

- `http://<你的服务器IP>:8010/`（或 `/admin`）

1. **首次初始化管理员账号密码**：设置登录账号与密码后自动进入后台（持久化在 `./data/admin_auth.json`）。
2. **批量生成 API Key**：填写生成数量、每个 API 每天可下载论文数、备注前缀，点击 **「自动批量生成 API」**，可直接复制或导出 CSV 分发给团队成员。
3. **配置保存路径与抓取参数**：
   - 在 Docker 部署时，`/app/data` 对应宿主机 `./data`，`/app/cache` 对应 `.env` 中 `HOST_CACHE_DIR` 指定的目录（默认 `./scipaper`）；
   - 如需将文件保存到宿主机任意绝对路径，可在 `.env` 修改 `HOST_CACHE_DIR=/你的/绝对路径` 后执行 `docker compose up -d`，并在后台页面将缓存路径设为 `/app/cache`。
   - 非 Docker 运行时可直接在页面填写本机任意绝对路径。

---

## ⚙️ 在 Zotero 客户端中对接

1. 打开 Zotero：**编辑 (Edit) → 设置 (Preferences) → 支撑文献抓取 (SI Auto-Attach)**；
2. 启用 **「远程兜底下载服务」**；
3. **接口地址**：填写 `http://<你的服务器IP或域名>:8010`（或完整路径 `http://<你的服务器IP或域名>:8010/api/v1/fetch`）；
4. **密钥 / Token**：填写后台生成的任意可用 API Key（或 `.env` 中配置的主 `API_KEY`）；
5. 点击 **「测试服务连接」**，看到 `✅ 远程服务连接成功` 即可使用。

---

## 🔧 环境变量说明 (`.env`)

| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `HOST` | `0.0.0.0` | 监听地址 |
| `PORT` | `8010` | 监听端口 |
| `API_KEY` | `""` | 可选主密钥（不限每日次数）；推荐使用后台动态生成的 API Key |
| `ADMIN_USERNAME` | `""` | 可选预设管理员用户名（留空则在网页端首次初始化） |
| `ADMIN_PASSWORD` | `""` | 可选预设管理员密码 |
| `TIMEZONE` | `Asia/Shanghai` | 每日配额重置时区 |
| `RESPONSE_MODE` | `url` | `url`（返回 `/files/...` 路由，适合大文件）或 `base64`（JSON 内联） |
| `DATA_DIR` | `./data` | 账号、API Key 与运行配置目录（Docker 中挂载到 `/app/data`） |
| `CACHE_DIR` | `""` | 缓存文献保存路径（留空为 `<DATA_DIR>/cache`；Docker 中 `/app/cache` 对应 `HOST_CACHE_DIR`） |
| `HOST_CACHE_DIR` | `./scipaper` | Docker Compose 挂载到容器 `/app/cache` 的宿主机路径 |
| `CACHE_TTL_HOURS` | `168` | 缓存过期时间（小时，默认 7 天；`0` 表示永不过期） |
| `USE_CURL_CFFI` | `true` | 是否启用 Chrome TLS 指纹模拟 |
| `UNPAYWALL_EMAIL` | `""` | 填写邮箱后启用 Unpaywall 开放获取正文 PDF 兜底 |
| `ELSEVIER_API_KEY` | `""` | 可选 Elsevier ScienceDirect TDM API Key |
| `ALLOW_WORD_SI` | `true` | 无 PDF 时是否允许返回 `.docx`/`.doc`（客户端会自动转 PDF） |
| `EXCLUDE_NON_SI` | `true` | 是否过滤审稿报告/视频/数据包等非支撑材料文件 |
| `MAX_SI_FILES` | `3` | 单篇文献最多返回的支撑文件数量 |
| `ALLOW_REGISTRATION` | `true` | 是否开放普通用户通过 Zotero 自助注册 |
| `DEFAULT_DAILY_LIMIT` | `20` | 新注册用户默认每日下载限额（篇/天） |

---

## 📡 API 概览

- `GET /api/v1/health`（同时提供 `/health`、`/ping`）：健康检查
- `POST /api/v1/fetch`：抓取正文与 SI（需携带有效 API Key；按论文去重计入当日配额，超限返回 `429`）
- `GET /files/{filename}`：下载服务端缓存的文件

---

## 🧪 运行测试

```bash
.venv/bin/pytest -v
```
