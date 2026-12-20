# 配置说明

日常使用只需关注 **`.env.example` 里的 5 组核心配置**（安全密钥、大模型与搜索 Key、执行环境与沙箱、数据库与工作区、HPC）。其余底层参数均已有默认值，收在文末折叠区，一般无需修改。

- **生效方式**：修改 `.env` 后重启 API（及 `sandbox-runner`，如已启用）。
- **后台业务设置**：注册模式（`auth.registration_mode`）、允许个人密钥（`llm.allow_user_keys`）、默认模型、存储配额、SMTP、搜索引擎选择等 23 项由管理员在 Web 后台管理（存数据库 `app_config`，实时生效，不读 `.env`）。

---

## 1. 安全配置（必填）

生成方法：`python3 -c "import secrets; print(secrets.token_hex(32))"`。切勿写入仓库或粘贴到日志。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ATLAS_ENCRYPTION_KEY` | 无（必填） | 加密静态存储的个人模型 Key、插件/OAuth 令牌与 SSH 凭据。新装请生成 64 字符（基础 ≥16，个人模型 BYOK 需去空白后 ≥32，不足返回 `byok_unavailable`）。换密钥前需执行 `scripts/reencrypt_secrets.py`。 |
| `ATLAS_AUTH_CSRF_SECRET` | 无（必填） | 签发 CSRF 令牌，≥32 字符。 |

---

## 2. 大模型与搜索 Key

命名规则由 `config/llm.catalog.yaml` 决定：将服务商 ID 转为大写、`-` 替换为 `_`，即 `ATLAS_LLM_<ID>_API_KEY`（可选 `ATLAS_LLM_<ID>_BASE_URL`）。平台共享密钥通过 `.env` 注入；管理员在 Web 后台仅能启停模型和改显示名，不能在该页填平台密钥或添加端点。

- **默认已启用的 7 家平台服务商（七选一即可）**：`DEEPSEEK`、`KIMI`、`QWEN`、`DOUBAO`（同时用于生图目录 `config/image.catalog.yaml`）、`MIMO`、`TENCENT`、`MINIMAX`。在 `.env` 中对应行的 `=` 后直接填入有效 Key 即可让所有用户直接选用。
- **其余服务商**：仅填 `OPENAI` / `ANTHROPIC` / `GOOGLE_AI_STUDIO`（或 Google Cloud / Vertex AI）的 Key 不会自动出现可选聊天模型，须先在管理后台启用对应服务商及模型。
- **个人模型（BYOK）**：当 `llm.allow_user_keys=true` 且 `ATLAS_ENCRYPTION_KEY` 去空白后 ≥32 字符时，各用户在网页「模型配置」中保存的 Key（含管理员本人）仅对自己生效，可与平台模型并存。
- **通用与检索 Key（可选，留空不外联）**：
  - 联网搜索（启用引擎在后台选择，留空不外联）：
    - `ATLAS_SEARCH_TAVILY_API_KEY` — Tavily（获取 Key：<https://app.tavily.com> · 文档：<https://docs.tavily.com>）
    - `ATLAS_SEARCH_ANYSEARCH_API_KEY` — AnySearch（获取 Key：<https://anysearch.com/console/api-keys> · 文档：<https://www.anysearch.com/docs>）
    - `ATLAS_SEARCH_DOUBAO_API_KEY` — 豆包搜索 / 火山引擎（文档与开通：<https://www.volcengine.com/docs/87772/>）
  - 通用控制：`ATLAS_LLM_EGRESS_PROXY`（可选 `http(s)` 代理，默认空）、`ATLAS_LLM_DISABLED_MODELS`（逗号分隔隐藏模型 ID，默认空）。
  - 其余可选提供方变量（`_API_KEY` / `_BASE_URL`）见下方折叠区。

---

## 3. 执行环境与沙箱

Web 端代码执行仅支持两种模式，**不支持在本机/宿主机直接裸跑 shell**（避免多用户环境执行越权命令）：

- **`sandbox`（默认 · 本地沙箱模式）**：由本机运行的 `sandbox-runner` 调度一次性隔离 Docker 容器（`--rm`、非 root、只读根文件系统），默认开启受保护凭据出站代理（`secret_egress.enabled=true`）。统一沙箱镜像 `deploy/sandbox/Dockerfile` 同时内置 Python 3.13（27 个锁定科研包）与 Node.js 22（支持飞书 / ima 连接器脚本）。
- **`disabled`（轻量模式）**：不依赖 Docker，不注册 `python` / `bash` / `package_list` 工具。无 Docker 环境可在 `.env` 设 `ATLAS_CONTAINER_RUNTIME=disabled`，正常对话、建项目、读写文件与起草技能。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ATLAS_CONTAINER_RUNTIME` | `sandbox` | `sandbox` 或 `disabled`；其他值直接报错拒绝启动，绝不回退宿主机。 |
| `ATLAS_SANDBOX_TOKEN` | 空（启动 runner 必填） | `api` 与 `sandbox-runner` 之间的共享鉴权口令（推荐 64 字符随机值）。 |
| `ATLAS_SANDBOX_IMAGE` | `atlas-sandbox:latest` | 沙箱镜像标签（由 `deploy/sandbox/Dockerfile` 构建，`--pull never`）。 |
| `ATLAS_SANDBOX_URL` | `http://127.0.0.1:8010` | `sandbox-runner` 地址，本机运行一般无需修改。 |
| `ATLAS_SANDBOX_CPU_LIMIT` | `2`（`.env.example` 默认；内置兜底 `1`） | 单次执行容器 CPU 上限（正浮点数）。 |
| `ATLAS_SANDBOX_MEMORY_LIMIT` | `2g`（`.env.example` 默认；内置兜底 `1g`） | 单次执行容器内存上限（如 `2g`、`4g`）。 |
| `ATLAS_SECRET_EGRESS_ENABLED` | `true` | 受保护凭据出站代理（默认开启，供飞书 / ima 等连接器使用；设为 `false` 关闭）。 |

### 构建并启动本地沙箱

```bash
# 1. 构建统一沙箱镜像（内置 Python 3.13 + Node.js 22）
docker build -t atlas-sandbox:latest -f deploy/sandbox/Dockerfile .

# 2. 在 .env 填入 64 位随机 ATLAS_SANDBOX_TOKEN（按 README 快速开始已自动生成）

# 3. 本地启动 sandbox-runner（需安装 .[sandbox-runner]）
python -m uvicorn apps.sandbox_runner.app:create_app --factory --host 127.0.0.1 --port 8010
```

> 使用根目录 `docker-compose.yml` 启动时，容器间通信地址（`ATLAS_SANDBOX_URL=http://sandbox-runner:8010`、`ATLAS_CALLBACK_BASE_URL=http://api:8000`）与沙箱宿主机卷映射已由编排自动接管，无需手动修改；如需更改对外访问端口，可设置 `ATLAS_WEB_PORT`（默认 `8080`）。自行编写外部容器/服务器编排时注意：容器内 `127.0.0.1` 指向容器自身而非宿主机。

---

## 4. 数据库与工作区

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ATLAS_DATABASE_URL` | `sqlite+aiosqlite:///./data/atlas.db` | 数据库连接串。改用 PostgreSQL 时填 `postgresql+asyncpg://...`（需安装 `.[web-api,postgres]`）。 |
| `ATLAS_STORAGE_ROOT` | `./data/workspace` | 工作区根目录。 |

---

## 5. 远程算力与可选扩展

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ATLAS_REMOTE_COMPUTE_ENABLED` | `true` | 启用用户自有 SSH 远程算力（默认开启，凭据静态加密）。 |
| `ATLAS_REMOTE_COMPUTE_ALLOW_PRIVATE_HOSTS` | `false` | 允许 SSH 连接私网主机（默认拒绝回环/私网/元数据 IP）。 |
| `ATLAS_REMOTE_COMPUTE_ALLOWED_CIDRS` | 空 | 配合上项限定允许连接的私网 CIDR 网段（逗号分隔）。 |
| `ATLAS_HPC_ENABLED` | `false` | 启用 HPC 客户端接口（仅 `api` 消费）。 |
| `ATLAS_HPC_CLIENT_TYPE` | `mock` | 默认离线空实现；可经 `atlas.hpc_clients` entry point 接入自定义实现。 |
| `ATLAS_REDIS_ENABLED` | `false` | 启用 Redis 分布式协调（单机默认关闭）。 |
| `ATLAS_REDIS_URL` | `redis://127.0.0.1:6379/0` | Redis 连接串，配合 `ATLAS_REDIS_ENABLED=true`。 |
| `ATLAS_MCP_ALLOW_STDIO` | `false` | 允许本地 `stdio` MCP 进程（**多用户环境请保持关闭**）。 |
| `ATLAS_MCP_STDIO_ALLOWLIST` | 空 | 允许执行的 `stdio` MCP 命令白名单（逗号分隔）。 |

---

## PostgreSQL 初始化

仅支持**全新空数据库**。

1. **安装驱动**：`python -m pip install -e '.[web-api,postgres]'`。
2. **创建角色与空库**（无需 `SUPERUSER` / `CREATEDB` / `CREATEROLE`）：
   ```sql
   CREATE ROLE atlas_app WITH LOGIN PASSWORD '<STRONG_RANDOM_PASSWORD>';
   CREATE DATABASE atlas OWNER atlas_app ENCODING 'UTF8';
   ```
3. **配置连接串**（密码含特殊字符请 URL 编码）：
   ```sh
   ATLAS_DATABASE_URL=postgresql+asyncpg://atlas_app:<STRONG_RANDOM_PASSWORD>@127.0.0.1:5432/atlas
   ```
4. **迁移与创建首位管理员**：
   ```sh
   python scripts/ensure_admin.py
   ```

## 备份与恢复

- **数据位置**：源码本地运行为 `data/atlas.db` 与 `data/workspace/`；Docker Compose 运行保存在命名数据卷 `atlas_data`（容器内 `/app/data`）中。
- **备份**：停止服务后同时备份数据库、工作区目录（或导出 `atlas_data` 卷）以及 `ATLAS_ENCRYPTION_KEY`（丢失密钥将无法解密已保存的个人模型、分享令牌与 SSH 凭据）。
- **恢复**：在目标目录或数据卷恢复数据库、工作区与 `.env` 后重启验证登录、对话与文件。

## 外部网络请求与离线降级

未配置外部密钥时，启动与基础页面访问**不会**发起外部网络请求。仅在显式触发时访问：模型/生图（见 `config/*.catalog.yaml`）、联网搜索（Tavily / AnySearch / Doubao / DuckDuckGo）、Mol* 3D 预览（打开结构文件时按需加载）、Ketcher 编辑器（需手动运行 `scripts/fetch-ketcher.sh`，内置 SHA-256 校验）、HTML 预览 Chart.js（仅用户 HTML 显式引用）、SMTP 邮件（未配置时仅写日志）、飞书连接器（`accounts.feishu.cn` / `open.feishu.cn` / `open.larksuite.com`）、ima 连接器（`ima.qq.com`）。

---

<details>
<summary><strong>高级与底层默认参数（全部已有默认值，一般无需修改，点击展开）</strong></summary>

### 通用与安全底层参数

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ATLAS_APP_NAME` | `atlas` | 应用名 |
| `ATLAS_CONFIG` | `config/atlas.default.yaml` | 自定义 YAML 路径 |
| `ATLAS_DB_POOL_MIN_SIZE` | `2` | PostgreSQL 连接池最小连接数 |
| `ATLAS_DB_POOL_MAX_SIZE` | `25` | PostgreSQL 连接池最大连接数 |
| `ATLAS_LOAD_DOTENV` | `1` | 是否自动读取 `.env` |
| `ATLAS_ORCHESTRATION_TIMEZONE` | 空 | IANA 时区名（如 `UTC`） |
| `ATLAS_TOOL_CALLING_MODE` | `generic` | `generic` / `openai` / `anthropic` |
| `ATLAS_INSTANCE_ID` | 空（自动） | 实例标识 |
| `ATLAS_AUTH_COOKIE_SECURE` | `false` | HTTPS 部署设为 `true` |
| `ATLAS_AUTH_ALLOW_PUBLIC_SNAPSHOTS` | `true` | 设为 `false` 强制登录才能看 `/s/<token>` |
| `ATLAS_AUTH_BOOTSTRAP_TOKEN` | 空 | 仅用于 API 引导首位管理员（推荐用 `ensure_admin.py`） |
| `ATLAS_CORS_ALLOW_ORIGINS` | 空 | 逗号分隔 Origin；留空时保留 `localhost`/`127.0.0.1` 本地开发兼容 |
| `ATLAS_COMMUNITY_STAR_WRITE_MAX_REQUESTS` | `30` | 社区点赞写限流次数 |
| `ATLAS_COMMUNITY_WRITE_WINDOW_SECONDS` | `60` | 社区写限流窗口（秒） |

### 沙箱与连接器底层参数

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ATLAS_CALLBACK_BASE_URL` | `http://127.0.0.1:8000` | 后台任务完成回调地址 |
| `ATLAS_SANDBOX_NETWORK_MODE` | `bridge` | 执行容器网络（可设为 `none` 断网；禁止 `host`/`default`） |
| `ATLAS_SANDBOX_OCI_RUNTIME` | 空（`runc`） | 可选 OCI 运行时（如 `runsc`） |
| `ATLAS_SANDBOX_PIDS_LIMIT` | `256` | 单容器进程数上限 |
| `ATLAS_SANDBOX_SHM_SIZE` | `512m` | `/dev/shm` 上限 |
| `ATLAS_SANDBOX_TMPFS_SIZE` | `512m` | `/tmp`（`noexec,nosuid`）上限 |
| `ATLAS_SANDBOX_NOFILE_LIMIT` | `4096` | 文件描述符上限 |
| `ATLAS_SANDBOX_UID` | `10001` | 容器 UID（禁止 `0`） |
| `ATLAS_SANDBOX_GID` | `10001` | 容器 GID（禁止 `0`） |
| `ATLAS_SECRET_EGRESS_NETWORK` | `atlas-secret-egress` | 受保护连接器内部 Docker 网络（`internal: true`） |
| `ATLAS_SECRET_EGRESS_PORT` | `0`（自动分配空闲端口） | `SecretEgressProxy` 监听端口 |
| `ATLAS_SECRET_EGRESS_ALLOW_CIDRS` | 空 | 仅本地受控测试放行 CIDR；留空阻断私网/回环/元数据 IP |

### 模型提供方完整变量与 Google Cloud / Vertex AI

- 标准提供方（各含 `ATLAS_LLM_<ID>_API_KEY` 与 `ATLAS_LLM_<ID>_BASE_URL`）：`OPENAI`、`DEEPSEEK`、`ANTHROPIC`、`KIMI`、`QWEN`、`DOUBAO`、`MIMO`、`TENCENT`、`MINIMAX`、`GOOGLE_AI_STUDIO`。
- Google Cloud / Vertex AI：`ATLAS_LLM_GOOGLE_CLOUD_API_KEY`、`ATLAS_LLM_GOOGLE_CLOUD_PROJECT_ID`、`ATLAS_LLM_GOOGLE_CLOUD_ACCESS_TOKEN`、`ATLAS_LLM_GOOGLE_CLOUD_CLAUDE_API_KEY`、`ATLAS_LLM_GOOGLE_CLOUD_CLAUDE_PROJECT_ID`、`ATLAS_LLM_GOOGLE_CLOUD_OPENAI_API_KEY`、`ATLAS_LLM_GOOGLE_CLOUD_OPENAI_PROJECT_ID`。

### 其余可选子系统与前端开发参数

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ATLAS_RESOURCES_CATALOG` | `none` | 自定义资源目录 YAML 路径 |
| `ATLAS_RESOURCES_LOCAL` | 未设置 | 叠加资源目录 YAML 路径 |
| `ATLAS_PLUGINS_SEED_DIR` | `plugins/official-connectors` | 插件种子目录（`none` 停止自动同步） |
| `ATLAS_PROVIDER_EXTENSIONS_ENABLED` | `false` | 启用第三方 entry-point 扩展 |
| `ATLAS_PROVIDER_EXTENSIONS_ALLOWLIST` | 未设置（`None`） | 扩展白名单（`""` 表示全部拒绝） |
| `ATLAS_PROVIDER_EXTENSIONS_DENYLIST` | 空 | 扩展黑名单 |
| `ATLAS_PROVIDER_EXTENSIONS_ON_CONFLICT` | `skip` | 冲突策略（`skip` / `error`） |
| `ATLAS_PROVIDER_EXTENSIONS_ON_ERROR` | `skip` | 异常策略（`skip` / `error`） |
| `ATLAS_MCP_ENABLED` | `true` | 启用远端 MCP（需 `.[mcp]`） |
| `ATLAS_MCP_ALLOW_PRIVATE_URLS` | `false` | 允许 MCP 访问私网/回环（默认拒绝） |
| `ATLAS_MCP_OAUTH_PUBLIC_BASE_URL` | 空 | MCP OAuth 回调公网基址 |
| `ATLAS_RUNTIME_SINGLE_INSTANCE` | `true` | 多实例设为 `false` 并启用 Redis |
| `ATLAS_REDIS_SOCKET_TIMEOUT` | `5.0` | Redis 套接字超时（秒） |
| `ATLAS_REDIS_MAX_CONNECTIONS` | `32` | Redis 最大连接数 |
| `ATLAS_REMOTE_COMPUTE_ENABLED` | `true` | 启用用户自有 SSH 远程算力 |
| `ATLAS_REMOTE_COMPUTE_ALLOW_PRIVATE_HOSTS` | `false` | 允许 SSH 连接私网主机（默认拒绝） |
| `ATLAS_REMOTE_COMPUTE_ALLOWED_CIDRS` | 空 | 配合上项限定允许网段 |
| `VITE_API_PROXY_TARGET` | `http://127.0.0.1:8000` | 本地 Vite 开发代理目标 |

</details>
