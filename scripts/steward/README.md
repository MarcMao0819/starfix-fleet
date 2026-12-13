# 上下文管家 v2

参考实现：`steward2.py`、`run.sh`、`targets.sample.json`。

到线后的流程是：通知写交接卡 → 核卡和 `HANDOFF-READY` → `/clear` → 叫新会话读卡。

叫新会话读卡的那句话，末尾接的是舰队额度：各家订阅还剩多少、什么时候重置，每位拿到同一行。管家调 `scripts/usage/quota.py line --fleet`。读不到时只写「舰队额度这次没读到」，交接照常往下走，不会停在这一步。

书记那份管家是独立拷贝，不在仓里。它要拿同一行，可以调：

```bash
/Applications/Fleet.app/Contents/Resources/scripts/usage/quota.py line --fleet
```

`line --member <成员键>` 仍可查这一位的座位。成员键是 `$FLEET_HOME/fleet-table.json` 里的键。座位先看清单里的 `seat`：`pro` 记「Claude 2」，`main` 记「Claude」。没有该字段时，才看原命令里的 `CC_SEAT=pro`。`line --fleet` 不看清单。两条命令最多等 3 秒，任何情况退出码都是 0，输出只有一行。

仓内管家默认调同目录树下的 `scripts/usage/quota.py`；独立拷贝可以用 `STEWARD_QUOTA` 指到上面那条命令。

## 看板内置的通用交接管家

看板启动 `universal_steward.py`。全队开关默认关闭，可选只管非 Claude 或全部。成员还需启用 `auto_handoff`。副舰长可以纳管，首阶段书记仍由原流程交接。

选全部时，旧管家处于 live，且心跳不足 180 秒或进程身份核对通过，Claude 座位就继续归旧管家。通用管家核对进程快照里的启动命令和启动时间，进程号被复用按原进程退出处理。心跳超过十分钟但旧管家仍在时，记为 `ctxsteward2-pid-stale` 并告警一次。十分钟内的 live 心跳也会挡住新通知。旧管家状态缺失或读不清时，通用管家继续让路。取消过交接后，如果 live 状态缺进程号，同一座位、同一会话要等旧管家明确退出 live 或能确认进程退出。看板重启后仍记得让路记录。接回 Claude 座位或接纳外部切换的新 Claude 会话后，再等十分钟才发通知。

Claude 的窗口先看请求用量里的明确上限和会话型号。启动参数按前台 `argv`、`resume_argv`、`cmd` 的顺序核对，遇到首个合法且与记录匹配的 `--model` 就停止查找。若匹配的是裸别名（`opus`、`sonnet`、`default` 或 `opusplan`），窗口保持不明。没有指定型号时，与新建成员一样读取 `CLAUDE_CONFIG_DIR/settings.json` 的 `model`。`[1m]` 和 `-1m` 都表示百万窗口，能匹配带版本后缀的记录。Haiku 即使用百万窗口别名启动也按 20 万算。显式指定的不带窗口标记的完整 Opus、Sonnet 型号也按 20 万算。

只有裸 Opus 或 Sonnet 会话记录时，看板显示窗口不明，不套用小窗默认线，手设的 token 线仍能按实测值触发。请求上限与百万窗口标记冲突时，全部新通知暂停。窗口不明或冲突会记入管家日志，同一会话连续出现同一问题只记一次。

管家按已登记的 tmux 或 iTerm 终端核前台进程、会话记录和模型。Claude 原座临时跑 agy 时，按 agy 的水位和 150000 token 硬帽触发；成员或团队设的百分比可以提前触发。GLM、MiniMax 采用 rollout 窗口的 75%。其他默认值及成员、团队配置由 `resolve_threshold` 统一解析。看板提供当前 token、窗口、百分比和估算标志。Cursor 的一条 result 是整轮所有请求的合计，只有上一条 result 之后没有工具行、至多一条 start 行，且合计不超过窗口时才算数，否则记为不可知。

旧会话更新交接卡并回复 `HANDOFF-READY` 后才开始清换。agy 用 `/clear`，Codex 系和 opencode 用 `/new`；cursor-crew 须核原 shell 才能退出并重启。Cursor 清换前重新量一次：读数不可知或低于阈值就作废这一轮，不清会话、不重试、不记失败。确认空新终端后可先发读卡首句，再等待文件或数据库记录。Codex 系的新 rollout 要首句之后才落盘，所以在目标终端上核切换：最新一屏 `/status` 只写一个新会话号、旧记录在清换后没再增长、输入框没有草稿。之后新记录里得有一条以本轮读卡首句开头的用户消息，才认这个新号。确认时限内核不到，就给该成员的直接舰长发一次提醒，同一轮不重复。管家只在新记录收到 `TAKEOVER-DONE` 后记完成。顶班的原座登记保持原值。投递结果不明、重复目标、未确认新号和超时会留在状态或告警里，供核查。
