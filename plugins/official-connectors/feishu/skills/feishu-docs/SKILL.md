---
id: feishu-docs
name: 飞书个人全能助手
description: >
  以当前用户本人的飞书个人授权（user_access_token）访问我的文档库（my_library）、团队知识库、云文档（读取与 Markdown 写入）、
  云空间文件上传下载、多维表格、电子表格，以及飞书妙记、日历、任务、消息群聊与飞书邮箱。
  Use when the user asks to browse, search, read, write, upload, or manage anything in Feishu / Lark:
  Document Library (我的文档库), Wiki spaces, Cloud Docs, Drive files, Bitable/Base, Sheets,
  Minutes transcripts, Calendar events, Tasks, IM chats/messages, or Feishu Mail.
tags: [feishu, lark, docs, wiki, my_library, drive, bitable, sheets, minutes, calendar, task, im, mail, openapi]
version: 0.4.0
---

# 飞书个人全能助手

本技能随飞书插件开通，以当前用户本人的飞书 `user_access_token` 执行全部操作（平台自动静默续期，凭据经受保护代理注入）。
缺少配置或授权过期时，引导用户前往「插件服务 → 飞书」完成或重新授权；禁止要求用户把 `App Secret` 或 `user_access_token` 粘贴到聊天、命令或文件中。

## 阶段 1 · 按业务域查阅参考文档（按需 `file_read`）

只读当前任务对应的参考文件，不要盲猜接口路径或参数：

| 用户诉求 | 查阅文件（相对 `<skill_root>`） | 核心入口速览 |
|---|---|---|
| **我的文档库 / 知识库 / 云文档 / 云空间 / 评论 / 文件上传下载 / 搜索** | `references/docs-wiki-drive.md` | 我的文档库必须先 `GET wiki/v2/spaces/my_library?lang=zh` 再查 `/nodes`；写长报告优先用 `write-md` |
| **多维表格（Bitable / Base） / 电子表格（Sheets）** | `references/bitable-sheets.md` | 多维表格 `bitable/v1/apps/.../records/search`；电子表格 `sheets/v3/.../sheets/query` 与 `sheets/v2/.../values` |
| **飞书妙记 / 日历 / 任务 / 消息群聊 / 飞书邮箱 / 用户信息** | `references/collab-comms.md` | 妙记逐字稿 `download minutes/v1/minutes/{token}/transcript`；日历 `calendar/v4`；任务 `task/v2`；消息 `im/v1`；邮箱 `mail/v1` |

> **飞书文档分布提醒**：`GET wiki/v2/spaces` 默认**不返回**「我的文档库」，`GET drive/v1/files` 只返回「我的空间」。当用户问「查看我的文档库 / 我的云文档」时，优先查 `wiki/v2/spaces/my_library?lang=zh`，再按需补充 `wiki/v2/spaces` 和 `drive/v1/files`。

## 阶段 2 · 执行命令

运行本包脚本时，`bash` / `python` 工具调用**必须**带 `plugin_ids: ["feishu"]`。
环境变量 `FEISHU_ACCESS_TOKEN` 仅是随机占位符，禁止打印、落盘或发往非 `open.feishu.cn` / `open.larksuite.com` 域名；不要覆盖代理环境变量或关闭 TLS 校验。

公共入口为 `<skill_root>/feishu_api.cjs`（`<skill_root>` 为 `skill_get` 返回路径），支持 4 种模式：

```sh
# 1. 通用 JSON OpenAPI 调用
node <skill_root>/feishu_api.cjs <GET|POST|PUT|PATCH|DELETE> "<apiPath>" ['<jsonBody>']

# 2. Markdown 一键写入云文档（自动转换标题/表格/列表/代码块并清理表格 merge_info）
node <skill_root>/feishu_api.cjs write-md <document_id> /workspace/report.md [parent_block_id]

# 3. 下载云空间文件或妙记逐字稿到 /workspace
node <skill_root>/feishu_api.cjs download "drive/v1/files/<file_token>/download" /workspace/file.pdf

# 4. 上传本地文件（≤20MB）到飞书云空间指定文件夹
node <skill_root>/feishu_api.cjs upload /workspace/report.pdf <folder_token> [customName]
```

### 写操作安全边界
- 发送飞书消息（`im/v1/messages`）、发送邮件、删除文档/记录/日程、修改权限等**对外可见或破坏性写操作**，执行前须先向用户确认目标对象与内容。
- 新建云文档或写入个人文档库/任务/笔记前，优先确认目标位置（如我的文档库或指定知识库节点）。

## 阶段 3 · 故障排查与权限自愈

先检查退出码，再检查返回 JSON 的 `code`（`0` 为成功）。非 `0` 时**不得**宣称成功，必须按以下对应场景给出明确可执行的解决步骤：

| 现象 / 错误码 | 原因 | 给用户的明确处理指引 |
|---|---|---|
| `missing FEISHU_ACCESS_TOKEN` / 提示插件未配置或未开通 | 未在插件服务完成配置与授权 | 前往「**插件服务 → 飞书**」，点击右侧钥匙图标填入飞书自建应用的 `App ID` 与 `App Secret`，点击「保存并授权」并在飞书页面确认。 |
| `401` / `99991663` / `99991668` / `99991679` / `oauth_expired` | 授权过期，或新开的业务模块权限尚未同步到当前个人令牌 | 前往「**插件服务 → 飞书**」点击钥匙图标 → 点击「**重新授权**」（平台会自动发现应用已发布的全部用户权限并一次性拉齐）。 |
| `403` / `99991672`（带 `missing_scopes` / `permission_apply_urls`） | 飞书自建应用尚未开通该接口对应的**用户身份权限**，或开通后未发布版本 | **务必把 `missing_scopes` 与完整的 `permission_apply_urls` 链接直接发给用户**：① 打开链接勾选对应的「用户身份权限」并开通；② 前往「版本管理与发布」发布版本生效；③ 回到「插件服务 → 飞书」点「重新授权」。 |
| `1770032` / `131006` / `91403` / `forbidden`（资源级无权限） | 当前授权的飞书个人账号本身无权访问该文档、知识库、表格或群聊 | 告知用户请确认链接是否正确、当前授权账号是否有该资源权限，或先在飞书内向所有者申请查看/编辑权限。 |
| `fetch failed` / 代理返回 `403` / `secret_egress` 不可用 | 当前运行环境未启用受保护出站代理，或网络将 `open.feishu.cn` 解析为非公网地址 | 如实说明出站通道受阻，切勿让用户粘贴密钥绕过；可先把生成的文档/表格保存到 `/workspace` 供用户直接使用，待网络恢复后再一键写入飞书。 |

- 交付时返回真实文档标题、token、链接或统计结果，不得编造未查到的内容。
