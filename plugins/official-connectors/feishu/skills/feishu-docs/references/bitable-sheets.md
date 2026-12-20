# 飞书：多维表格（Bitable / Base）与电子表格（Sheets）接口速查

> 若用户贴来的是知识库链接 `/wiki/<token>`，先调 `GET wiki/v2/spaces/get_node?token=<token>`，拿到 `obj_token` 与 `obj_type`（`bitable` 或 `sheet`）再调下方接口。

## 1. 多维表格（Bitable / Base）

所需用户权限：`bitable:app:readonly` / `bitable:app`（或细分 `base:app:read`、`base:table:read`、`base:record:read/create/update`）。

### 获取多维表格元数据
- **接口**：`GET bitable/v1/apps/{app_token}`

### 列出所有数据表（Tables）
- **接口**：`GET bitable/v1/apps/{app_token}/tables?page_size=50`
- 返回每张表的 `table_id` 和 `name`。

### 列出数据表字段（Fields）
- **接口**：`GET bitable/v1/apps/{app_token}/tables/{table_id}/fields?page_size=100`

### 查询 / 筛选记录（推荐 `records/search`）
- **接口**：`POST bitable/v1/apps/{app_token}/tables/{table_id}/records/search?page_size=100`
- **请求体**（全量列出可传 `{}`，也支持排序与筛选）：
  ```json
  {
    "field_names": ["名称", "状态", "负责人"],
    "sort": [{ "field_name": "更新时间", "desc": true }],
    "filter": {
      "conjunction": "and",
      "conditions": [
        { "field_name": "状态", "operator": "is", "value": ["进行中"] }
      ]
    }
  }
  ```

### 新增记录 / 批量新增
- **单条新增**：`POST bitable/v1/apps/{app_token}/tables/{table_id}/records`
  ```json
  { "fields": { "名称": "化合物 A", "IC50_nM": 12.5, "状态": "已验证" } }
  ```
- **批量新增**：`POST bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_create`
  `{"records":[{"fields":{...}},{"fields":{...}}]}`

### 更新记录
- **单条更新**：`PUT bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}`
  `{"fields":{"状态":"已完成"}}`

## 2. 电子表格（Sheets）

所需用户权限：`sheets:spreadsheet:readonly`（读）或 `sheets:spreadsheet`（读写）。

### 获取电子表格信息与所有工作表（Sheet）列表
- **接口**：`GET sheets/v3/spreadsheets/{spreadsheet_token}/sheets/query`
- 返回每个工作表的 `sheet_id`、`title`、行列数 `grid_properties`。

### 读取指定单元格区域
- **接口**：`GET sheets/v2/spreadsheets/{spreadsheet_token}/values/{range}?valueRenderOption=FormattedValue&dateTimeRenderOption=FormattedString`
- `range` 格式：`<sheet_id>!A1:Z100`（`!` 无需转义或写为 `%21`，示例：`node feishu_api.cjs GET "sheets/v2/spreadsheets/<token>/values/<sheet_id>!A1:H50?valueRenderOption=FormattedValue"`）。
- 需要批量读多个区域：`GET sheets/v2/spreadsheets/{spreadsheet_token}/values_batch_get?ranges=<sheet_id>!A1:H50&valueRenderOption=FormattedValue`。

### 写入 / 追加单元格数据
- **覆盖写入**：`PUT sheets/v2/spreadsheets/{spreadsheet_token}/values`
  ```json
  {
    "valueRange": {
      "range": "<sheet_id>!A1:C2",
      "values": [
        ["化合物", "MW", "LogP"],
        ["CMPD-01", 342.4, 2.1]
      ]
    }
  }
  ```
- **末尾追加行**：`POST sheets/v2/spreadsheets/{spreadsheet_token}/values_append`
  ```json
  {
    "valueRange": {
      "range": "<sheet_id>!A:C",
      "values": [["CMPD-02", 410.2, 2.8]]
    }
  }
  ```
