# Fleet 的 tmux 成员接口

在 Fleet 包的 `Contents/Resources/scripts` 下运行。先设置 `FLEET_HOME` 为本舰队目录。默认 tmux 服务是 `tmux -L fleet`，指定 `FLEET_TMUX_SOCKET` 时所有读写和窗口均使用该套接字。迁入后，成员键就是 tmux 会话名。清单的 `agent_session` 是供应商对话号，`session` 是 tmux 名。

| 操作 | 入口和结果 |
| --- | --- |
| 直接新开 | `python3 fleet-member.py add --key KEY --name NAME --role captain --cmd CMD --cwd DIR --start`。Claude、Codex 启动后按原窗格进程自动登记 vendor、会话号、座位及续接参数。Claude 第二座位使用私有令牌文件，GLM、MiniMax 的 Codex profile 登记为 codex。空白对话可能先有会话号，须等供应商写下首轮记录后才能冷续接。提示“未绑号”时先在原窗格完成信任确认并开始对话，再运行 `python3 fleet-member.py bind KEY`；也可在原窗格内运行 `join`。 |
| 从 iTerm 迁一位 | `python3 fleet-member.py move-to-tmux KEY --wait 300`。等前台输入框空闲且上一轮已结束。超时保留原标签、进程和登记。Claude 和 Codex 支持续接。座位、工作目录、最近一轮的型号、推理档、权限、附加目录和可执行文件须能核实。第二座位由启动器读取用户私有凭据文件，清单只存座位名和非敏感参数。 |
| 成功与回滚 | 迁移发「迁移验收：请只回 TMUX-OK」，从本次发送后新增的原对话记录核对用户和代理两条消息。通过后原键切换到 tmux、关闭原标签。失败时关闭本次新建的 tmux，在原标签按原会话续接。若无法排除双开，命令返回具体的未恢复项。 |
| 原窗号转投 | 迁移验收通过后，清单的 `moved_from_iterm` 保存完整的原 iTerm 窗号。按旧窗号投递时，用它找到唯一成员，再按该成员键投到 tmux。 |
| 换座 | 换座哨调用 `python3 fleet-member.py reseat KEY --seat main\|pro --wait 300`。可加 `--model '型号[1m]'` 指定完整目标型号，或加 `--max-context 词元数` 限制当前用量。按输出首词分支。`OK` 为原对话已回复 TMUX-OK，`ALREADY` 为已在目标座位，均返回 0。`SKIP_BUSY`、`SKIP_BIG`、`NOT_FOUND`、`FAILED` 均返回非零；FAILED 后的中文说明给出原座位的恢复情况。 |
| 只记座位 | `python3 fleet-member.py set KEY --seat main\|pro` 只把清单这一行的 `seat` 写成 main 或 pro；`--seat none` 清掉该字段。不换座、不发话、不重启、不改续接参数。换座工具切完座位后调它写一下。清单里已有 `seat` 时，以该字段为准，不再看启动命令里的 `CC_SEAT=`。人看的 `list` 不变，`list --json` 会带上这个字段。 |
| 发话 | `bash send-to-tmux.sh -- KEY '正文' '关键词'`。工作中的 Claude 用 `--queue-ok`，Codex 用 `--codex`，放在 `--` 前。收到 `UNCONFIRMED` 时先读对话增量核验。 |
| 读框与忙闲 | `source tmux/lib.sh` 后，`fleet_tmux capture-pane -e -p -t "=KEY:" \| python3 lib/codex_composer.py tmux`；Claude 用 `lib/claude_composer.py tmux`。看板端口从 `FLEET_BOARD_PORT`（默认 18840）起往上找；发现文件 `$FLEET_HOME/.fleet-board.json` 归 App 用，成员不读。本机 `GET /api/board` 的 `members[].live` 给 busy、idle、waiting 或空；`GET /api/transcript?member=KEY` 取记录，再带上次响应的 `after` 查增量。 |
| 看终端 | Fleet 点「看终端」或「单独窗口」。两者接入同一 tmux。命令行用 `bash tmux/fleet-tmux.sh attach KEY`，按 tmux 的 detach 键退出查看。 |
| 服务重建 | `bash tmux/fleet-tmux.sh resume-all`。与应用里逐员重新开用同一份恢复：在名册锁内重读该员和工位，对照窗格换号日记与厂商记录。输出 `ALIVE`（已在跑，保持原会话）、`RESUMED`（已打开核实过的会话）、`PENDING`（待恢复，登记原样保留）、`PROBE`（探针失败，不当作服务已停）或 `FAIL`。每位独立，前面的结果不会被后面的失败抹掉，有未完成的返回非零。直接新开仍用 `up`，不走这套恢复。 |
| 上下文快照 | `python3 fleet-member.py snapshot KEY` 返回 `$FLEET_HOME/ctx-snapshot/by-member/KEY.json`。按键读 `session_id`、`updated_at` 和 `context_window`。读取迁入成员的对话页也会刷新快照。Claude 有状态栏快照时沿用其百分比，缺失的窗口大小或百分比保持未知。 |

直接新开的成员绑号后，`cmd` 会从首次启动命令改写为可续接该成员当前对话的命令。搬进 tmux、换座成功时也按这一约定更新 `cmd`。开舰员工具可用 `direct_id` 核对本次直接新开的登记，绑号后用 `initial_process` 核对首次绑定的进程（PID 和启动时间）。判断自动绑号是否成功，要看 `agent_session` 和 `resume_argv`。

### 已有服务的全局环境怎么清

Starfix 启动 tmux 服务和成员时会清除继承的供应商环境变量、`CC_SEAT`、`ITERM_SESSION_ID` 和 `TERM_SESSION_ID`。成员自己的 `--env-file` 和命令前缀赋值随后生效。书记切好开舰员工具后，可运行下面这条命令，从现役服务的全局环境移除所有匹配项。管道只把变量名交给删除命令。已运行的进程保留启动时的环境。

```sh
tmux -L fleet show-environment -g | sed -nE 's/^((ANTHROPIC_|CLAUDE_|CLAUDECODE|CODEX_|OPENAI_)[^=]*|CC_SEAT|ITERM_SESSION_ID|TERM_SESSION_ID)=.*/\1/p' | while IFS= read -r key; do tmux -L fleet set-environment -g -u "$key"; done
```

书记的交接管家需按 backend 选择读屏、投递与清屏方式，并以成员键、代理会话号和快照时间核对水位。换座哨要更新座位来源，换座后重新核实会话。fleet-kick 和 iterm-* 小工具的 tmux 分支可复用表中的投递和读框入口；restore-fleet 可调用 resume-all。现有 steward2 的目标和快照仍绑定 iTerm；relay/local-say.py 写本机对话信箱，终端投递用 send-to-tmux.sh。交接时附在给接班成员那句话末尾的是舰队额度，管家调用 `scripts/usage/quota.py line --fleet`；不带 `FLEET_HOME` 时，它按 Starfix 保存的舰队目录找，再按 `~/fleet-data`（里面有 `config.json` 或 `fleet-table.json` 才算）找，带 `FLEET_HOME` 时以 `FLEET_HOME` 为准。

[English](tmux-members.en.md)
