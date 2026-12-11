# 舰队看板

只读的本机页面。看三件事：谁在做什么，舰长和舰员的往来，还没答的问题。页面上没有会改文件的按钮，也没有会往终端打字的按钮。

## 怎么起

正常运行需要设置 `FLEET_HOME`。样例模式可用 `--demo` 或 `FLEET_BOARD_DEMO=1` 启动。

```bash
export FLEET_HOME=<舰队目录>
python3 scripts/fleet-board/server.py
```

不读真实目录、只用样例：

```bash
python3 scripts/fleet-board/server.py --demo
```

样例在 `scripts/fleet-board/demo/`。任务表沿用正式文件名，所以这份样例要单独放进版本库。

终端会打出本机回环地址。端口默认 `18840`，用 `FLEET_BOARD_PORT` 改。只监听回环地址。

页面每隔几秒自己重新取数。浅色和深色跟随系统。右上角可以切英文。样例的标题、问题、窗口名和卡住的原因跟着一起切。

## 读哪些文件

- 任务和待定问题：`$FLEET_HOME/task-activator.json`，也认 `ACTIVATOR_JSON`。
- 任务书、回执：任务里的 `book`、`receipt`。接真实目录时，时间用文件修改时间。演示模式改读文件里写明的 `时间：<日期> HH:MM` 或 `时间：<前日> HH:MM`。回执结论只看第一条有字的行。
- 窗口现状：`$FLEET_HOME/fleet-snapshot.txt`，也认 `FLEET_SNAPSHOT`。没有这个文件就不显示这一栏。
- 上下文水位：管家的 `status.json`。先看 `STEWARD_DATA_DIR`，再看 `$FLEET_HOME/steward/targets.json` 里的 `data_dir`，否则是 `$FLEET_HOME/steward/data/status.json`。用里面的 `used_percentage`。没有就不显示水位。
- 通用交接管家不往旧管家（ctxsteward2）的 data 目录写：`STEWARD_DATA_DIR` / `data_dir` 指向那里时，它只读那里的旧状态，自己的状态写到 `$FLEET_HOME/steward/data/status.json`；看板水位两边都读，通用管家在线时以它为准。
- 通用交接管家的开关在设置里（`off` / `non-claude-only` / `all`）。`off` 时看板只在进程内每 5 秒读一次这个偏好，不建管家、不读名单、不写任何文件、不起进程；切到开启后最迟几秒内同一个看板就起管家，不用重启；切回 `off` 下一趟就停。演示模式永远不起管家。

任务书和回执如果跑出舰队目录，那一条不读，写「没有数据」。

激活器缺了或读不出来，上面三块写「没有数据」，窗口栏有文件就照常显示。

## 成员行上实际在跑的 Agent

`/api/board` 的每个 `members[]` 行都带三个字符串：`vendor_live`、`model_live`、`vendor_basis`。`vendor_basis` 为 `live` 时，`vendor_live` 是这位成员自己绑定的终端（tmux 窗格或 iTerm 窗口）前台正在跑的 Agent，用和名册同一套词：`Claude`、`Codex`、`GLM`、`MiniMax`、`agy`、`opencode`、`Cursor`；`model_live` 是该进程命令里明确的模型参数（`--model` / `-m`），读不出就是空串。`vendor_basis` 为 `roster` 时两个字段都是空串，页面照旧显示名册的 `vendor` / `display_vendor`。

- 只看该成员自己那个终端的前台进程组，和 busy / idle 用同一份进程快照、同一次采样，不另起循环。前台组长优先；组长是没 exec 的包装脚本时，才看它同一组里的子进程。同一前台组里有两家 Agent 就算认不出，回落名册。
- 后台作业、别的成员的终端、已经关掉的窗口、云端成员都不算证据。名册只读，不会改写；切回原 Agent 后，下一次快照到期就自动恢复。
- `codex -p glm` / `-p minimax`，以及合法 `--model` 带 glm- / minimax 前缀的，显示 `GLM` / `MiniMax`；其余 codex 显示 `Codex`。
- 同一个包装进程下并列两个 Codex，一个选 GLM、一个选 MiniMax，认不出唯一一家，回落名册；同一家起两份只显示家族，两份模型不一样时 `model_live` 留空。
- `model_live` 只收该厂商写法的模型名：像密钥（`sk-…`、`ghp_…`、长串无分隔字母数字）、地址（`host:port`、IP、`user@host`、`scheme://`）、路径（`../x`、`./x`、`/abs`）或文件名（`*.json`、`*.pem`、`*.sh`）的一律不进接口，留空串。
- 名册自己写的 `model` 按同名字段带给页面，但只在该成员名册厂商的写法规则内（与 `model_live` 同一套词规则），没有或不像模型名就不带。前台是同一家、或回落名册时，页面据此恢复名册模型；前台换了别家就不带，模型按未知留空。`model_live` 仍只来自进程实证。
- 这三个字段只给页面显示用，投递选通道不读它们。

## 成员行上的生效交接线

`/api/board` 的 `members[]` 行在算得出时带 `handoff_effective`，和通用交接管家共用同一套阈值判定（`scripts/steward/_handoff_io.py`）：

- 字段为 `percent`（百分比整数或 `null`）、`tokens`（token 上限整数或 `null`）、`source`（`member` 成员自设、`team` 全队线、`vendor_default` 本家默认），以及可选的 `fallback`。
- 仅当外层 `source` 为 `member` 时，才会把成员行里页面下拉空项实际清掉的 `handoff_percent` 去掉、用同一套判定再算一次；若结果落在 `team` 或 `vendor_default` 且能算出数值，就以相同形状 `{percent, tokens, source}` 放进 `fallback`。若成员同时设了 `handoff_tokens`（清掉 `handoff_percent` 后仍为 `member`），或外层 `source` 不是 `member`，都不带 `fallback`。
- 缺少厂商、名册不可读、或 Claude／Codex 走本家默认但尚未量到实测窗口时，不带 `handoff_effective`（对应情形下也不带 `fallback`）。字段缺失时，前端照原来的规则显示（如「跟全队」或「自己的线（不跟全队）」）。

## 额度和实时 Token

`GET /api/usage` 返回 `{"quota":[...],"tokens":{...}}`。额度缓存 65 秒，Token 缓存 5 秒。某一路读失败时，对应字段为 `null`，顶层 `error` 给出一句简短说明，另一路照常返回。样例模式从 `demo/quota.json` 和 `demo/tokens.json` 取数。现有 `/api/board` 继续提供舰队看板数据。

- Token 默认增量读取 Claude Code（`$CLAUDE_CONFIG_DIR/projects`，默认 `~/.claude/projects`）和 Codex（`$CODEX_HOME/sessions`，默认 `~/.codex/sessions`）的会话日志。今天按本机时区计算。返回 `total`（`inp`、`cache_read`、`cache_write`、`out`、`all`）、滚动一分钟的 `per_min`、30 个分钟点的 `spark`、`agents_today` 和 `live`。会话能在 `$FLEET_HOME/fleet-table.json` 对上时，`live` 会给出成员键 `member`，也可提供显示名 `member_name`。时间值用 Unix 秒。
- 设置 `FLEET_TOKENS_URL` 后，服务直接读取该 URL 的兼容 JSON。没设环境变量时，改读 `$FLEET_HOME/config.json` 里的 `tokens_url`。文件坏了就当没配。
- 额度按 `FLEET_QUOTA_CMD`、`FLEET_QUOTA_URL`、`$FLEET_HOME/quota.json`、本机 Codex 最新会话的顺序合并，同名行取最先出现的。环境变量优先；没设时读 `config.json` 里的 `quota_cmd`、`quota_url`。命令由看板执行，标准输出须为 JSON 数组。`FLEET_QUOTA_URL` 指向一份已经算好的快照，可以是数组，也可以是带 `items` 或 `quota.items` 的对象。配了这一路，就以它为准，不再用后面的文件和本机会话补。读失败时返回一行「读不到」，不沿用上一次的数。超时 5 秒，额度缓存仍是 65 秒。多出来的字段丢掉。手动文件使用同一格式。每行包含 `name`、`week`、`short`、`reset`、`short_reset`、`note`。周和 5 小时用量用 0–100 的**已用**百分比，缺失时填 `null`。`reset` 是本机时间文字，Codex 优先显示周额度重置时间。`short_reset` 是来源给了就透传的五小时重置时间，没给就是 `""`，看板不自己读供应商的限额文件。没有可用来源时返回 `[]`。
- `quota_alerts` 由看板进程里的一条常驻线程（`quota_alerts.py`）产出：每 60 秒读一次现成的 `Usage.snapshot()` 缓存来判，不起进程、不另抓。每个账号、每个窗口照书记哨兵的规矩判：一次跨多档只报最高档、低档一并记已报；已报同档或更高档不再报；已报过档后读数回落到 15 及以下就清档并报一次「已重置」；缺值不报也不清。档位缺省五小时 80／90／95、周 85／95，`quotaAlert.short`、`quotaAlert.week` 可改；`quotaAlert.enabled`（缺省开）和 `quotaAlert.push`（`off` 永不推，其余按自动）每拍都经 `fleet_features` 重读，设置页改了不用重启。
- `active` 列仍在档上的：`account`、`window`（`short` 或 `week`）、`level`、`pct`、`reset`、`since`（带时区的 ISO 时间）、`members`（经 `quota.seat_name` 坐在该账号上的名册键）。`enabled` 为假时 `active` 恒为 `[]`。已报档记在 `$FLEET_HOME/quota-alert-state.json`（原子写）。去重键＝类别、账号、窗口、档位、重置周期（该窗口的重置文字，空则用当天日期）：重启或同周期同档不重报，下一周期同档照报。样例看板只记内存、不推送（`push.mode="demo"`）。
- `push` 是推书记的兜底。`$FLEET_HOME/captain-secretary/tools/sec-quota-watch.json` 在 180 秒内改过，就是书记哨在岗，看板让路（`mode="yield"`，`heartbeat_age` 为秒数，没文件为 `null`）；文件缺失或超过 180 秒，看板走自己的投递路径，给名册里第一个 `role=secretary` 的成员每种事由发一行（`mode="self"`），话头用 `【额度告警】`／`【额度重置】`。没有书记就不推，`note` 写 `no-secretary`。`last_push` 是最近一次尝试的 ISO 时间，`last_delivery` 是投递方原样返回的词（`DELIVERED`、`QUEUED`、`UNCONFIRMED`、`FAILED`）；`QUEUED`、`UNCONFIRMED` 不算送达。
- 换顶班那条线用 `QuotaAlerts.add_listener(callable)` 接事件：每拍传当拍事件列表，每条 `{kind, account, window, level, pct, reset, cycle, members, at, push}`，`kind` 为 `alert` 或 `reset`，95 档是 `level >= 95` 的 `alert`。监听方不得再起额度轮询，也不得再推书记。

从仓库根目录运行 `python3 -m http.server --bind 127.0.0.1`，再在服务地址下打开 `/apps/mac/web-tests/usage-preview.html`，可预览中英文组件。

## 往来怎么来的

不另写流水，从已有字段推：

- 派出任务书：演示模式用任务书里写明的时间；接真实目录用文件修改时间。文件没有就用 `created`。
- 交回执：回执文件在才算。演示模式用回执里写明的时间，接真实目录用修改时间。结论只认首行的通过、失败、受阻。
- 验收：`status` 已是已完成。时间用 `updated`，没有就用 `history` 里最后一条已完成。结论文字用 `evidence`，没有就用 `note`，再没有就用 `history` 的说明。
- 待定问题：`decisions` 的 `asked_at`、`answer`、`answered_at`、`tasks`。`answer` 空的排在前面。

人物卡上的状态：已完成优先；否则回执首行已有三种结论之一，就是已交回执待验收；否则 `blocker` 非空就是卡住；否则用原来的待开工或施工中。

在这个状态多久：已交回执从回执时间起算（演示模式用写明的时间，否则用修改时间）；卡住从 `updated` 起算；其它从 `history` 里最后一次进入该状态起算，没有就用 `updated`，再没有就用 `created`。`<日期>`、`<前日>` 按本机的今天和昨天理解。

舰长那张卡只写待验收几张、等负责人定几个，各带单号。明细在舰员卡和下面两栏。舰员卡按 `owner` 归人，先看施工中，再看已交回执、卡住、待开工、已完成。

## 哪些没做

- 不改任何文件，不往终端送字。
- 不读收件箱流水，也不读派单流水。答复只认激活器里已经写下的 `answer`。
- 放弃的单（`dropped`）不显示。
- 回执上除通过、失败、受阻以外的写法，不当成已交回执。
- 水位不直接读管家的原始会话快照。对不上人，就只认 `status.json`。
- 窗口栏不并进人物卡。快照里没有稳定的角色字段。
- 舰长自己正在做哪张单，没有单独字段。

## 测试

```bash
python3 -m unittest scripts/fleet-board/test_board.py
python3 -m unittest scripts/fleet-board/test_usage_api.py scripts/usage/test_usage.py
node apps/mac/web-tests/run.mjs
```
