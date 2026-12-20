"""Declarative form descriptors for each resource kind.

Drives the guided (non-JSON) resource creation UI and gives builder agents a
machine-readable schema of what each kind needs. Field ``secret=True`` values
are collected into the encrypted secret payload rather than the public config.
Kept in sync with ``contracts/resources/resource_binding_config.schema.json``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from core.resources.kind_forms_i18n import localize_form, normalize_locale

FieldType = Literal[
    "text",
    "textarea",
    "number",
    "boolean",
    "select",
    "multiselect",
    "keyvalue",
    "array",
    "path",
]
Acquisition = Literal["manual", "install", "oauth"]

# Dynamic option sources resolved by ``GET /api/resources/options`` at runtime;
# a field with ``options_source`` gets its choices populated by the UI rather
# than from the static ``options`` list.
OptionsSource = Literal["skills", "tools", "plugins", "agent_profiles", "team_templates"]


@dataclass(frozen=True)
class FormField:
    name: str
    label: str
    type: FieldType = "text"
    required: bool = False
    secret: bool = False
    hint: str = ""
    placeholder: str = ""
    default: Any = None
    options: list[str] = field(default_factory=list)
    options_source: str = ""
    auto: bool = False


@dataclass(frozen=True)
class KindForm:
    kind: str
    label: str
    icon: str
    description: str
    acquisitions: list[Acquisition]
    fields: list[FormField]
    doc_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["fields"] = [
            {k: v for k, v in asdict(f).items() if v not in (None, "", [], False) or k in {"name"}}
            for f in self.fields
        ]
        return data


_FORMS: tuple[KindForm, ...] = (
    KindForm(
        kind="mcp_server",
        label="MCP 服务",
        icon="🔌",
        description="连接 Model Context Protocol 服务，暴露其工具给 Agent。",
        acquisitions=["manual"],
        fields=[
            FormField(
                "transport",
                "传输方式",
                type="select",
                required=True,
                options=["stdio", "http", "sse"],
                default="stdio",
                hint="stdio 走本地进程；http/sse 走远程 URL。",
            ),
            FormField(
                "command",
                "启动命令",
                hint="stdio 传输必填，例如 npx -y @modelcontextprotocol/server-filesystem",
                placeholder="npx -y some-mcp-server",
            ),
            FormField(
                "url",
                "服务 URL",
                hint="http/sse 传输必填。",
                placeholder="https://mcp.example.com/sse",
            ),
            FormField(
                "env",
                "环境变量",
                type="keyvalue",
                hint="传给 stdio MCP 进程的环境变量；密钥请写 ${VAR} 引用平台密钥，不要粘贴明文。",
            ),
            FormField(
                "headers",
                "请求头",
                type="keyvalue",
                hint="http/sse 传输的请求头；鉴权值写 ${VAR} 引用平台密钥。",
            ),
            FormField("tool_filter", "工具白名单", type="array", hint="留空表示允许全部工具。"),
            FormField(
                "timeout_ms",
                "调用超时（毫秒）",
                type="number",
                placeholder="30000",
                hint=(
                    "单次 tools/call 超时。循证问答等长请求建议 600000；"
                    "留空则使用平台内置默认超时（30000 ms）。"
                ),
            ),
        ],
    ),
    KindForm(
        kind="database",
        label="数据库",
        icon="🗄️",
        description="只读数据库连接，Agent 通过受限 SQL 查询。",
        acquisitions=["manual"],
        fields=[
            FormField(
                "dialect",
                "数据库类型",
                type="select",
                required=True,
                options=["postgresql", "mysql", "sqlite", "mssql", "oracle"],
                default="postgresql",
            ),
            FormField("host", "主机", placeholder="db.example.com"),
            FormField("port", "端口", type="number", placeholder="5432"),
            FormField("database", "库名", placeholder="analytics"),
            FormField(
                "read_only",
                "只读",
                type="boolean",
                default=True,
                hint="建议保持开启，仅允许 SELECT。",
            ),
            FormField("username", "用户名", secret=True, hint="加密存储，不会返回。"),
            FormField("password", "密码", secret=True, hint="加密存储，不会返回。"),
        ],
    ),
    KindForm(
        kind="http_api",
        label="HTTP API",
        icon="🌐",
        description="调用外部 REST API，可携带鉴权头。",
        acquisitions=["manual", "oauth"],
        fields=[
            FormField(
                "base_url",
                "基础 URL",
                required=True,
                placeholder="https://api.example.com",
            ),
            FormField(
                "openapi_url",
                "OpenAPI 文档 URL",
                hint="可选，用于让 Agent 了解可用端点。",
            ),
            FormField("read_only", "只读", type="boolean", default=True),
            FormField(
                "default_headers",
                "默认请求头",
                type="keyvalue",
                hint="非密钥的固定请求头。",
            ),
            FormField(
                "api_key",
                "API Key",
                secret=True,
                hint="加密存储，作为 Bearer/Authorization 注入。",
            ),
            FormField(
                "authorize_url",
                "OAuth 授权地址",
                hint="仅 OAuth 连接方式需要。",
                placeholder="https://provider.com/oauth/authorize",
            ),
            FormField(
                "token_url",
                "OAuth Token 地址",
                hint="仅 OAuth 连接方式需要。",
                placeholder="https://provider.com/oauth/token",
            ),
            FormField("client_id", "Client ID", hint="仅 OAuth 连接方式需要。"),
            FormField("scopes", "OAuth Scopes", type="array", hint="授权范围列表。"),
            FormField(
                "client_secret",
                "Client Secret",
                secret=True,
                hint="OAuth 客户端密钥，加密存储。",
            ),
        ],
    ),
    KindForm(
        kind="workspace_path",
        label="工作区路径",
        icon="📁",
        description="将工作区内的目录或文件固定为可引用资源。",
        acquisitions=["manual"],
        fields=[
            FormField(
                "path",
                "路径",
                type="path",
                required=True,
                placeholder="/workspace/data",
                hint="必须以 /workspace/ 或 /public/ 开头；可点「浏览」从工作区选择。",
            ),
        ],
    ),
    KindForm(
        kind="skill",
        label="技能",
        icon="🧩",
        description="Atlas SKILL.md 能力包，可从 URL/文件安装或让 Atlas 帮你创建。",
        acquisitions=["install"],
        fields=[
            FormField(
                "skill_id",
                "技能 ID",
                hint="从 URL/文件安装或由 Atlas 创建后自动填入。",
                auto=True,
            ),
            FormField(
                "body_mode",
                "注入模式",
                type="select",
                options=["summary", "full", "steps_only"],
                default="summary",
            ),
        ],
    ),
    KindForm(
        kind="plugin",
        label="插件",
        icon="🧱",
        description="官方插件包统一在「插件服务」中启用；外部扩展请通过 MCP 服务或技能接入。",
        acquisitions=[],
        fields=[
            FormField(
                "plugin_id",
                "插件 ID",
                hint="由官方插件包管理。",
                auto=True,
            ),
        ],
    ),
    KindForm(
        kind="agent_profile",
        label="Agent 配置",
        icon="🤖",
        description="只读投影：智能体统一在「智能体管理 (/api/agents)」中创建和配置。",
        acquisitions=[],
        fields=[
            FormField(
                "instructions",
                "系统提示词",
                type="textarea",
                required=True,
                placeholder="你是……，负责……。回答时……",
                hint="定义该 Agent 的角色、目标与行为约束。",
            ),
            FormField(
                "model",
                "模型",
                placeholder="留空则使用默认模型",
                hint="可选，覆盖默认模型 id。",
            ),
            FormField(
                "skills",
                "技能",
                type="multiselect",
                options_source="skills",
                hint="仅作只读展示；请在智能体管理中配置显式技能绑定（skill_binding）。",
            ),
            FormField(
                "tools",
                "可用工具",
                type="multiselect",
                options_source="tools",
                hint=(
                    "仅作只读展示；composed 模式下留空代表零工具，"
                    "inherit 模式继承父会话并按策略收紧。"
                ),
            ),
        ],
    ),
    KindForm(
        kind="team_profile",
        label="Team 配置",
        icon="👥",
        description="多代理协作编队配置。",
        acquisitions=["manual"],
        fields=[
            FormField(
                "source_template_id",
                "内置模板",
                type="select",
                required=True,
                options_source="team_templates",
                default="wave",
                hint="选择协同范式模板；成员与 coordination 可在此基础上覆写。",
            ),
            FormField(
                "agent_profile_ids",
                "成员 Agent",
                type="multiselect",
                required=True,
                options_source="agent_profiles",
                hint="参与该编队的 Agent（可多选）；可参考模板建议角色映射。",
            ),
            FormField(
                "goal_hint",
                "默认目标提示",
                type="text",
                placeholder="例如：对比两种方案的利弊",
                hint="可选。启动 team run 时可预填目标简述。",
            ),
            FormField(
                "mode",
                "协作模式",
                type="select",
                options=["sequential", "advisory"],
                default="sequential",
                auto=True,
            ),
            FormField(
                "coordination",
                "协同模板覆写 (JSON)",
                type="textarea",
                placeholder='{"scheduling": {"mode": "barrier", "max_parallel": 2}}',
                hint=(
                    "可选。留空则继承所选内置模板的 coordination；"
                    "高级用户可覆写 topology / scheduling / stopping 等字段。"
                ),
            ),
        ],
    ),
    KindForm(
        kind="cloud_service",
        label="云服务",
        icon="☁️",
        description="外部云服务（推理/存储/HPC 网关等）。",
        acquisitions=["manual", "oauth"],
        fields=[
            FormField(
                "service_type",
                "服务类型",
                type="select",
                required=True,
                options=["api", "gpu_inference", "object_storage", "hpc_gateway"],
                default="api",
            ),
            FormField("base_url", "服务 URL", placeholder="https://service.example.com"),
            FormField("requires_permission", "调用需确认", type="boolean", default=True),
            FormField("api_key", "API Key", secret=True, hint="加密存储。"),
            FormField("authorize_url", "OAuth 授权地址", hint="仅 OAuth 连接方式需要。"),
            FormField("token_url", "OAuth Token 地址", hint="仅 OAuth 连接方式需要。"),
            FormField("client_id", "Client ID", hint="仅 OAuth 连接方式需要。"),
            FormField("scopes", "OAuth Scopes", type="array"),
            FormField("client_secret", "Client Secret", secret=True, hint="加密存储。"),
        ],
    ),
    KindForm(
        kind="software_package",
        label="软件包",
        icon="⚙️",
        description="容器/HPC 中运行的科学计算软件包。",
        acquisitions=["manual"],
        fields=[
            FormField("package", "软件包名", required=True, placeholder="alphafold2"),
            FormField(
                "runtime",
                "运行时",
                type="select",
                options=["local", "container", "hpc"],
                default="container",
            ),
            FormField("image", "镜像", placeholder="ghcr.io/org/alphafold2:latest"),
            FormField("requires_permission", "运行需确认", type="boolean", default=True),
        ],
    ),
    KindForm(
        kind="compute_host",
        label="SSH 算力主机",
        icon="🖥️",
        description="连接自有 Linux/GPU 服务器或 Slurm 集群，远程执行计算并取回产物。",
        acquisitions=["manual"],
        fields=[
            FormField("host", "主机地址", required=True, placeholder="gpu.example.com"),
            FormField("port", "SSH 端口", type="number", default=22, placeholder="22"),
            FormField("username", "SSH 用户名", required=True, placeholder="ubuntu"),
            FormField(
                "auth_type",
                "认证方式",
                type="select",
                required=True,
                options=["generated_key", "private_key", "password"],
                default="generated_key",
                hint=(
                    "generated_key：保存后点「生成平台密钥」并把公钥贴到目标机；"
                    "private_key：填入已有私钥；password：账号密码登录。"
                ),
            ),
            FormField(
                "private_key",
                "SSH 私钥 (PEM)",
                type="textarea",
                secret=True,
                hint="仅 auth_type=private_key 填写；加密存储，绝不回显或进入沙箱。",
            ),
            FormField(
                "passphrase",
                "私钥口令",
                secret=True,
                hint="可选；仅当私钥设置了密码保护时填写，加密存储。",
            ),
            FormField(
                "password",
                "SSH 密码",
                secret=True,
                hint="仅 auth_type=password 填写；加密存储，连上后可一键转为公钥认证。",
            ),
            FormField(
                "workdir",
                "默认工作目录",
                default="~",
                placeholder="~",
                hint="远端默认计算与暂存目录，不存在时会自动创建。",
            ),
            FormField(
                "scheduler",
                "调度器",
                type="select",
                options=["auto", "slurm", "none"],
                default="auto",
                hint="auto 根据探测自动选择 Slurm (sbatch) 或普通后台进程 (nohup/setsid)。",
            ),
            FormField(
                "notes",
                "主机备注",
                type="textarea",
                placeholder="例如：优先用 1 号卡；公共数据集在 /data/datasets",
                hint="可选；供 Agent 规划计算任务时参考。",
            ),
        ],
    ),
)

_BY_KIND = {form.kind: form for form in _FORMS}


def resource_kind_forms(locale: str | None = None) -> list[dict[str, Any]]:
    """表单描述符。`locale` 未知或缺省时回落 `zh-CN`。"""
    target = normalize_locale(locale)
    return [localize_form(form.to_dict(), target) for form in _FORMS]


def resource_kind_form(kind: str, locale: str | None = None) -> dict[str, Any] | None:
    form = _BY_KIND.get(kind)
    if form is None:
        return None
    return localize_form(form.to_dict(), normalize_locale(locale))


def secret_field_names(kind: str) -> set[str]:
    form = _BY_KIND.get(kind)
    if form is None:
        return set()
    return {f.name for f in form.fields if f.secret}
