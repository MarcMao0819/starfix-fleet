# 成员的自动交接设置

`fleet-table.json` 的成员记录可选填 `auto_handoff`。JSON 布尔值 `true` 表示开启，`false` 表示关闭，省略字段表示成员还没选。`GET /api/board` 在成员列表中保留这三种状态，只有设置过的成员才带这个字段。

本机可以用 `python3 scripts/fleet-member.py set <成员键> --auto-handoff on` 开启，或用 `--auto-handoff off` 关闭。命令使用现有的 `FLEET_HOME` 或 `FLEET_TABLE` 来定位清单。

看板内置的管家还读取全队开关。可选关闭、只管非 Claude、管全部，初始为关闭。进入自动交接前还会核对终端和真实前台会话。成员页根据 `/api/transcript` 的 `settings.can.handoff` 显示开关。看板的 `handoff_meter` 包含生效厂商、原座厂商、是否顶班、自设线标记、上下文窗口与本轮用量；暂未采样时用量为空。

成员可选填 `handoff_percent` 与 `handoff_tokens`。团队可配置 `_handoff_percent` 与 `_handoff_tokens_by_vendor`。百分比与 token 任一先到即触发；agy 的 token 硬帽为 150000。各厂商换号、读卡与暂停条件见[通用交接管家](../scripts/steward/README.md)。
