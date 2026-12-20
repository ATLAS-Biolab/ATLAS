# 飞书：我的文档库、知识库、云文档与云空间接口速查

所有 JSON 请求使用 `node <skill_root>/feishu_api.cjs <METHOD> <apiPath> [jsonBody]`。

## 1. 我的文档库与团队知识库（Wiki）

### 获取「我的文档库」`space_id`（必须先调）
- **接口**：`GET wiki/v2/spaces/my_library?lang=zh`
- **说明**：`GET wiki/v2/spaces` 默认**不包含**「我的文档库」，必须用固定路径 `my_library` 获取 `data.space.space_id`，再调下方 `/nodes`。

### 列出团队知识空间
- **接口**：`GET wiki/v2/spaces?page_size=50`（分页传 `&page_token=...`）

### 列出文档库 / 知识空间目录节点
- **接口**：`GET wiki/v2/spaces/{space_id}/nodes?page_size=50`
- 展开子目录：`&parent_node_token=<node_token>`（当 `has_child == true` 时递归调用）。
- 每个节点返回 `title`、`node_token`、`obj_token`、`obj_type`（`docx` / `sheet` / `bitable` / `mindnote` / `file`）。

### 在「我的文档库」或知识库中新建云文档节点
- **接口**：`POST wiki/v2/spaces/{space_id}/nodes`
- **请求体**：
  ```json
  {
    "obj_type": "docx",
    "node_type": "origin",
    "title": "文档标题",
    "parent_node_token": "可选父节点 token"
  }
  ```
- 返回 `data.node.obj_token`（即新文档的 `document_id`），随后直接用 `write-md` 写入正文！

### 按 `/wiki/<token>` 链接解析真实文档
- **接口**：`GET wiki/v2/spaces/get_node?token=<wiki_token>`

## 2. 云文档读写（Docx / Docs）

### 读取正文（推荐优先）
- **纯文本（最省上下文）**：`GET docx/v1/documents/{document_id}/raw_content`
- **Markdown（保留标题/表格/列表）**：`GET docs/v1/content?doc_token={document_id}&doc_type=docx&content_type=markdown`
- **基本信息**：`GET docx/v1/documents/{document_id}`
- **所有块结构**：`GET docx/v1/documents/{document_id}/blocks?page_size=100`

### 写入 Markdown 报告到云文档（推荐）
1. 先把完整 Markdown 写到 `/workspace/report.md`；
2. 若需新建文档：
   - 放进我的文档库：调用上方 `POST wiki/v2/spaces/<my_library_space_id>/nodes` 拿到 `obj_token`；
   - 或放进云空间：`POST docx/v1/documents` `{"title":"标题","folder_token":"可选"}` 拿到 `document_id`；
3. 一步转换并写入文档：
   ```sh
   node <skill_root>/feishu_api.cjs write-md <document_id> /workspace/report.md
   ```
   *(脚本内部自动调用 `docx/v1/documents/blocks/convert`、清理只读表格 `merge_info`、分批调用 `descendant` 插入)*

### 读写文档评论
- **获取评论列表**：`GET drive/v1/files/{file_token}/comments?file_type=docx&page_size=50`
- **新增全文评论**：`POST drive/v1/files/{file_token}/comments?file_type=docx`
  ```json
  {
    "reply_list": {
      "replies": [{ "content": { "elements": [{ "type": "text_run", "text_run": { "text": "评论正文" } }] } }]
    }
  }
  ```

## 3. 云空间（Drive）文件清单、上传下载与搜索

### 列出「我的空间」或指定文件夹文件
- **接口**：`GET drive/v1/files?page_size=50&order_by=EditedTime&direction=DESC`（子文件夹加 `&folder_token=<token>`）

### 下载云空间文件（PDF / CSV / Excel / 图片等）到 `/workspace`
```sh
node <skill_root>/feishu_api.cjs download "drive/v1/files/<file_token>/download" /workspace/output.pdf
```

### 上传本地文件（≤20MB）到云空间文件夹
```sh
node <skill_root>/feishu_api.cjs upload /workspace/report.pdf <folder_token> "分析报告.pdf"
```
*(若要上传到「我的空间」根目录，先调 `GET drive/explorer/v2/root_folder/meta` 获取根目录 `token`)*

### 批量查询文件元信息
- **接口**：`POST drive/v1/metas/batch_query`
  `{"request_docs":[{"doc_token":"doxcn...","doc_type":"docx"}],"with_url":true}`

### 全局搜索云文档与知识库
- **接口 1**：`POST suite/docs-api/search/object`
  `{"search_key":"关键词","count":20,"offset":0,"docs_types":["doc","docx","sheet","bitable"]}`
- **接口 2**：`POST search/v2/doc_wiki/search`
  `{"query":"关键词","page_size":20}`
