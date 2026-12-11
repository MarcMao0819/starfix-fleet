# 从自己的发话脚本点亮 Starfix 纸飞机

书记的 send3 或其他直接投递脚本，在收件端确认排队、送达或成功撤回后，向同一个舰队目录的 `$FLEET_HOME/.send-feed.jsonl` 追加一条 UTF-8 JSON 记录，每行一个事件。看板通过 `/api/transcripts?sends_after=…` 把新事件交给 Starfix。已经调用 `send-to-session.sh` 或 `send-to-tmux.sh` 的脚本由这两个入口登记一次。

| 字段 | 写法 |
| --- | --- |
| `id` | 字符串，每条发话一个唯一投递号。排队、后续送达和撤回都用原号。 |
| `at` | 整数，写入事件时的 Unix 纳秒时间，也是看板读取新事件的游标。 |
| `from` | 发话人在 `fleet-table.json` 里的成员键。未知时写空字符串，画面从书记头像起飞。 |
| `to` | 收件人的名册成员键。先用 iTerm 标签号或 tmux 会话名查名册，Starfix 按成员键找头像。 |
| `source` | 外部脚本自己的名字，例如 `send3`。`client` 专供 Starfix 客户端。 |
| `status` | 确认进队写 `queued`，收件端接走写 `delivered`，确认已从队列删除写 `recalled`。成员已空闲、屏上也不再排着、又对不上送达记录时写 `untracked`（聊天里不再标排队中）。投递失败或撤回结果未知时跳过。 |
| `text` | 仅 `queued` 携带完整原文，用于和收件人的对话记录核对。换行交给 JSON 编码器转义。 |

以下是一条排队事件的文件内容。后续事件复用 `id`，并生成新的 `at`。

```json
{"id":"q-981f6ab4","at":1795824000123456789,"from":"demo-secretary","to":"demo-crew","source":"send3","status":"queued","text":"请核对第二张图"}
```

Python 脚本可以复用随 Starfix 分发的 `scripts/send_feed.py`。将该目录加入 Python 的模块搜索路径后，在收到排队回执的分支调用：

```python
import os
import send_feed

home = os.environ["FLEET_HOME"]
table = send_feed.roster(home)
recipient = send_feed.member_for(table, "iterm", target_tab_id)
if recipient:
    send_feed.note(home, id=delivery_id, status="queued", to=recipient,
                   source="send3", text=original_text, **{"from": send_feed.caller(table)})
```

`note` 负责生成时间戳、JSON 转义、加锁、按 0600 权限创建文件和裁剪旧记录。脚本已知发话人时可以直接传成员键。发话日志只供显示。支持撤回的脚本还需保留真实队列的投递凭据，先在收件端完成撤回，再写 `recalled`。收件端已接走时写 `delivered`。
