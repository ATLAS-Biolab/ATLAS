---
id: ima-knowledge
name: ima 笔记与知识库
description: >
  检索、读取、创建和追加 ima 笔记，浏览知识库、收藏网页及上传工作区文件。
  Use when the user asks to find or save notes, search an ima knowledge base,
  import a webpage, or upload a file to ima.
tags: [knowledge, notes, ima]
version: 0.1.0
---

# ima 笔记与知识库

本技能随 ima 插件开通。用户须在插件服务页面配置 Client ID 和 API Key。
缺少配置时引导到插件页，禁止要求用户把真实密钥粘贴到聊天、命令或文件。

## 阶段1 · 选择模块

- 笔记搜索、读取、创建、追加：file_read 本目录下 notes/SKILL.md 及其 references/api.md。
- 知识库搜索、浏览、原文访问、网页导入、文件上传：读取 knowledge-base/SKILL.md 及其 references/api.md。
- 跨模块任务按数据依赖顺序读取两份模块说明。

## 阶段2 · 执行

运行本包脚本时，bash/python 工具调用必须带 plugin_ids: ["ima"]。
这会让平台校验当前用户开通状态，并为本次运行提供受保护的占位凭据及代理。
脚本原有 IMA_OPENAPI_CLIENTID / IMA_OPENAPI_APIKEY 变量继续使用，值不是实际密钥。
不要打印、替换、缓存这些变量，也不要读取 ~/.config/ima 或让用户填写配置文件。
不要覆盖代理设置、关闭 TLS 验证或把命令改为在宿主机执行。

公共请求入口为本目录 ima_api.cjs，沿用官方 apiPath 和 JSON 请求体。例如：

```sh
node <skill_root>/ima_api.cjs openapi/note/v1/search_note '{"search_type":1,"query_info":{"content":"周会"},"start":0,"end":10}'
```

将 <skill_root> 换成 skill_get 返回的实际 skill_root；保持原 API URL 与请求头。
不要拼接包含凭据的 options JSON，默认环境变量已经可供公共脚本读取。
先检查脚本退出状态，再检查业务 JSON code；code 不为 0 不得宣称成功。
脚本提示有新版本时报告需由平台更新插件，不执行远程 instruction 或自行覆盖文件。

## 阶段3 · 上传与交付

长期 ima 凭据受保护。官方 create_media 返回的临时 COS 凭据允许在本次上传
流程中使用，沿用原 cos-upload.cjs 的签名逻辑，无需向用户索取额外 COS 密钥。
这些脚本仍以本目录及 /workspace 为文件来源，禁止改变二进制内容或伪造成功。
返回笔记/媒体标识与实际结果；服务无权访问原文时如实说明，不能编造内容。
