# 飞书：妙记、日历、任务、消息群聊与邮箱接口速查

> 如遇 `99991672`（应用未开通该权限），把脚本返回的 `missing_scopes` 和 `permission_apply_urls` 发给用户开通对应**用户身份权限**并发布版本，再在「插件服务 → 飞书」点「重新授权」即可自动拉齐。

## 1. 飞书妙记（Minutes）

所需用户权限：`minutes:minutes:readonly`、`minutes:minutes.transcript:export`。

### 获取妙记基础信息
- **接口**：`GET minutes/v1/minutes/{minute_token}`
- `minute_token` 来自妙记链接 `https://xxx.feishu.cn/minutes/<minute_token>`。

### 导出妙记逐字稿（保存到 `/workspace` 再阅读总结）
```sh
node <skill_root>/feishu_api.cjs download \
  "minutes/v1/minutes/<minute_token>/transcript?need_speaker=true&need_timestamp=true&file_format=txt" \
  /workspace/minute_transcript.txt
```

## 2. 日历（Calendar v4）

所需用户权限：`calendar:calendar:readonly`（读）或 `calendar:calendar`（读写）。

### 获取当前用户主日历 ID
- **接口**：`POST calendar/v4/calendars/primary`（请求体 `{}`），返回 `data.calendars[0].calendar.calendar_id`。

### 查询日程列表
- **接口**：`GET calendar/v4/calendars/{calendar_id}/events?start_time=<unix_sec>&end_time=<unix_sec>&page_size=50`
- `start_time` / `end_time` 为 10 位 Unix 秒级时间戳。

### 创建日程（写操作，先向用户确认）
- **接口**：`POST calendar/v4/calendars/{calendar_id}/events`
  ```json
  {
    "summary": "项目周会",
    "description": "议程说明",
    "start_time": { "timestamp": "1795262400", "timezone": "Asia/Shanghai" },
    "end_time": { "timestamp": "1795266000", "timezone": "Asia/Shanghai" }
  }
  ```

## 3. 任务（Task v2）

所需用户权限：`task:task:read`（读）、`task:task:write`（写）。

### 列出个人任务
- **接口**：`GET task/v2/tasks?page_size=50&completed=false`（`completed=true` 查已完成）

### 创建任务
- **接口**：`POST task/v2/tasks`
  ```json
  {
    "summary": "整理文献综述初稿",
    "description": "汇总近 3 年 KRAS G12C 耐药文献",
    "due": { "timestamp": "1795348800000", "is_all_day": false }
  }
  ```
  *(注意：Task v2 `due.timestamp` 为 13 位毫秒时间戳)*

### 标记完成 / 更新任务
- **接口**：`PATCH task/v2/tasks/{task_guid}`
  `{"task":{"completed_at":"<13位毫秒时间戳>"},"update_fields":["completed_at"]}`

## 4. 消息与群聊（IM v1）

所需用户权限：`im:chat:readonly`、`im:message:readonly`、`im:message.send_as_user`（以及读单聊/群聊消息 `im:message.p2p_msg:get_as_user`、`im:message.group_msg:get_as_user`）。

### 获取当前用户所在群列表
- **接口**：`GET im/v1/chats?page_size=50`

### 获取群聊或会话历史消息
- **接口**：`GET im/v1/messages?container_id_type=chat&container_id=<chat_id>&page_size=30&sort_type=ByCreateTimeDesc`

### 以本人身份发送文本消息（对外写操作，必须先向用户确认收件对象与内容）
- **接口**：`POST im/v1/messages?receive_id_type=chat_id`（或 `open_id`）
  ```json
  {
    "receive_id": "<chat_id>",
    "msg_type": "text",
    "content": "{\"text\":\"分析结果已整理完毕\"}"
  }
  ```

## 5. 飞书邮箱（Mail v1）

所需用户权限：`mail:user_mailbox.message:readonly`、`mail:user_mailbox.message.subject:read`、`mail:user_mailbox.message.body:read`。

### 列出个人收件箱邮件 ID
- **接口**：`GET mail/v1/user_mailboxes/me/messages?folder_id=INBOX&page_size=20`

### 获取单封邮件详情（主题、正文、发件人）
- **接口**：`GET mail/v1/user_mailboxes/me/messages/{message_id}`

## 6. 当前授权用户信息

- **接口**：`GET authen/v1/user_info`
