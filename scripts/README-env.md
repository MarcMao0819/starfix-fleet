# 环境变量清单

**语言 / Language：** [中文](README-env.md) · [English](README-env.en.md)

脚本里**不留任何绝对路径、真实 ID 和密钥**，全部从这里读。

分两类，用法完全不同：

- **必填、无默认值** —— 缺了脚本立刻退出并说明缺哪个。
  故意不给默认值：默认值会让脚本在别人的机器上**安静地读写错地方**，
  报错反而是最便宜的结果。
- **有默认值** —— 不设也能跑，默认值一律落在 `$FLEET_HOME` 下面。

---

## 一、必填

| 变量 | 含义 | 缺了会怎样 |
|---|---|---|
| `FLEET_HOME` | 舰队工作目录：激活器 json、请示台、快照、归档都在它下面 | 所有脚本退出并打印「缺少环境变量 FLEET_HOME」，退出码 `1`（Python 脚本）/ `2`（relay） |

```bash
export FLEET_HOME="$HOME/fleet-data"     # 目录不存在时脚本会自己建文件，但目录要先有
mkdir -p "$FLEET_HOME"
```

## 二、路径类（有默认值）

| 变量 | 默认值 | 用在哪 |
|---|---|---|
| `ACTIVATOR_JSON` | `$FLEET_HOME/task-activator.json` | 任务激活器的数据文件；跑测试时指到副本，别动正式的 |
| `FLEET_ASK_PANEL` | `$FLEET_HOME/请示台.md` | `task-activator.py` 生成的请示台 |
| `FLEET_ASK_INBOX` | `$FLEET_HOME/ask-inbox.jsonl` | 浮窗回填的答复收件箱。`ask-inbox-apply.sh` 和请示浮窗（也认旧名 `ASK_INBOX`）只在它落在 `FLEET_HOME` 之下时才用，判法见下方「覆盖路径」 |
| `FLEET_OWNER_CHAT` | `$FLEET_HOME/owner-chat.jsonl` | 本机对话信箱（`local-say.py`、看板与 Mac 客户端共用）。`local-say.py` 写、看板读，都只在它落在 `FLEET_HOME` 之下时才用，判法见下方「覆盖路径」；Mac 客户端照原样用 |
| `FLEET_DISPATCH_LOG` | `$FLEET_HOME/dispatch.log` | 派单流水 |
| `FLEET_WATCHDOG_TXT` | `$FLEET_HOME/watchdog.txt` | 看门狗读的会话清单 |
| `FLEET_SNAPSHOT` | `$FLEET_HOME/fleet-snapshot.txt` | `fleet-scan.sh` 的舰队快照（覆盖式，恒指最新） |
| `FLEET_SCRIPTS_DIR` | 脚本自身所在目录。Mac 客户端优先用这个变量；没设时用程序包里的 `scripts` | `ask-inbox-apply.sh` 的工作目录；Mac 客户端用来调投递、tmux 起停和看板脚本 |
| `FLEET_INTEGRATION_REPO` | 空 | 集成分支所在的 git 仓；不设则跳过并线状态检查 |
| `IM_ARCHIVE_DIR` | `$FLEET_HOME/im-archive` | IM 会话归档落盘目录 |
| `FLEET_ACTIVATOR_JSON` | `$FLEET_HOME/task-activator.json` | 浮窗（Swift）读的激活器文件 |

**覆盖路径**：上面标了「判法见下方」的变量，写的一方和读的一方用同一把尺子（`steward/_fleet_paths.py` 的 `own_override`；请示浮窗用 Swift 照写了一份）。先照管家的 `expand_path` 展开（`$FLEET_HOME`、`$HOME` 等占位符，相对路径放到 `FLEET_HOME` 下），根和覆盖值都按当前工作目录变成绝对路径（不折叠），先让内核核一次：覆盖值原样 stat（保留末尾斜杠），已存在的要是两边都能读写的普通文件，不存在的就往上找到最近一个存在的祖先，要是能在里面建文件的目录；只有「不存在」（ENOENT）、而且 lstat 也查不到时才往上找，路上有悬空软链（lstat 在、stat 不在，写的一方建不出来）也不用，别的错误（ENOTDIR、ELOOP、EACCES 等）和以斜杠结尾都不用。再从左到右把符号链接和 `..` 逐段解析掉（`..` 不先当字符串折叠，而是从已经解析到的那一级退一级），然后从它往上逐级找祖先，有一级和 `FLEET_HOME` 是同一个目录（`st_dev`、`st_ino` 都相同，所以大小写不同的拼写也算）才用；末端还不存在的几级跳过；`FLEET_HOME` 本身 stat 不到、或覆盖路径有一段解析不了（软链循环，软链超过本机上限 32 跳、不存在的目录后面接 `..`、中间一段是普通文件，或其他读不了的错误）时一律不用。根一律由 `fleet_root()` 原样取，不去空白（只有空白时当作没设）。不用时退回默认文件，并在 stderr 提示一行。兜底：判过能用、真正打开（写的追加、读的读取）时内核还报错，也退回默认文件并提示一行，写的一方照常退出 0。新成员（`member_create.py`）也只带根内的舰队路径变量。默认文件本身若是指到根外的符号链接，照链接写，那是操作员自己的布置。

## 三、IM 接力

收件人和应用配置集中在一个 JSON 里，**那个文件不进仓库**。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `IM_CONTACTS_JSON` | `$FLEET_HOME/im-contacts.json` | 应用 ID、密钥来源、收件人表、抄送人；格式见 `examples/im-contacts.sample.json` |
| `IM_APP_ID` | 取 JSON 里的 `app_id` | 环境变量优先 |
| `IM_APP_SECRET` | 取 JSON 里的 `app_secret_file` → `app_secret` | **推荐用环境变量**，别把密钥写进配置文件 |
| `SECRETS_DIR` | 无 | 样例里 `app_secret_file` 用它拼路径；不设会报「环境变量 SECRETS_DIR 没有设置，路径展不开」 |
| `PORT_IM_TUNNEL` | `8443` | 直连失败时回退的本地 SSH 隧道端口 |
| `SSH_USER` / `HOST_LAN` | 无 | 只出现在注释里，说明隧道怎么建；脚本不读它们 |

密钥优先级：`IM_APP_SECRET` 环境变量 → JSON 的 `app_secret_file` → JSON 的 `app_secret`（明文，不建议）。

```bash
export IM_APP_SECRET="$(cat ~/.secrets/im-app-secret)"   # 推荐
```

## 四、上下文管家与舰队恢复

| 变量 | 默认值 | 用在哪 |
|---|---|---|
| `CTX_SNAPSHOT_DIR` | `~/.claude/ctx-snapshot` | 水位快照目录；`steward2.py` 与恢复脚本读 `by-iterm/*.json` |
| `STEWARD_TARGETS_JSON` | `$FLEET_HOME/steward/targets.json` | 管家配置（从 `scripts/steward/targets.sample.json` 复制后改） |
| `STEWARD_DATA_DIR` | 配置文件里的 `data_dir` | 管家状态、日志、锁文件；指向 ctxsteward2 的 data 目录时，通用交接管家只读不写 |
| `STEWARD_DIR` | 仓内 `scripts/steward` | `open-steward.py` 启动 `run.sh` 的位置 |
| `STEWARD_QUOTA` | 仓内 `scripts/usage/quota.py` | 交接时取舰队额度那一行的脚本（`line --fleet`）；独立拷贝可指到 `/Applications/Fleet.app/Contents/Resources/scripts/usage/quota.py` |
| `FLEET_HANDOFF_DIR` | `$FLEET_HOME/handoff` | 交接卡 `HANDOFF-<session>.md` |
| `FLEET_RECOVERY_TABLE` | `$FLEET_HOME/recovery/fleet-table.json` | 恢复后各角色窗口登记 |
| `FLEET_ROSTER_JSON` | `$FLEET_HOME/recovery/fleet-roster.json` | 各角色工作目录与 `claude --resume` 参数 |
| `FLEET_RECOVERY_LOG` | `$FLEET_HOME/recovery/recover-last.txt` | 恢复脚本日志 |
| `BOARD_CHECK_URL` | 空 | 可选；`recover-fleet.sh` 探测看板是否在跑 |
| `RECOVERY_KEY` | `RECOVER-PLACEHOLDER` | 写入消息模板里的批次占位 |

以上脚本（`scripts/steward/*.py`、`scripts/recovery/*.py`、`recover-fleet.sh`）与管家 `run.sh` 一样：**未设 `FLEET_HOME` 立刻退出**。

## 五、行为开关

| 变量 | 默认值 | 说明 |
|---|---|---|
| `ACTIVATOR_STALL_H` | `6` | 任务多少小时无终态算「停滞」，看门狗据此告警 |
| `FLEET_BOARD_PORT` | `18840` | 本机回环起始端口。默认尝试 18840–18859，复用前读取 `$FLEET_HOME/.fleet-board.json` 并校验舰队目录和实例标记。这个发现文件只有 `port`、`instance`、`pid` 三项，不含任何令牌。8765–8795 为保留段 |
| `FLEET_OWNER_STDIN` | 空 | 只是一个开关，不是秘密。App 起看板时设为 `1`，并经看板的标准输入交一行管理令牌（64 位小写十六进制加换行）；看板最多等 5 秒，令牌只留在内存里。没设、标准输入是终端、为空、超时或格式不对时，看板没有管理令牌，新建、撤成员、换座、撤回投递这些管理请求一律 403，其他照常。手动起的看板就是这种情况 |
| `FLEET_BOARD_DEMO` | 空 | 设为 `1` 时，看板和 `/api/usage` 使用演示数据 |
| `FLEET_TOKENS_URL` | 空。没设时读 `$FLEET_HOME/config.json` 的 `tokens_url`（也认同名环境变量键）。文件缺失、读不了或不是对象，就当没配 | `/api/usage` 从此 URL 读取兼容的 Token JSON，替代本机会话日志。环境变量优先 |
| `FLEET_QUOTA_CMD` | 空。没设时读 `$FLEET_HOME/config.json` 的 `quota_cmd`（也认同名环境变量键）。文件坏了就当没配 | `/api/usage` 的第一额度来源，命令标准输出为 JSON 数组。环境变量优先 |
| `FLEET_QUOTA_URL` | 空。没设时读 `$FLEET_HOME/config.json` 的 `quota_url` | 第二额度来源。地址给出一份已经算好的 JSON：数组，或带 `items`，或带 `quota.items`。配了就以它为准。读失败给一行「读不到」，不沿用旧数。超时 5 秒，缓存 65 秒 |
| `$FLEET_HOME/quota.json` | 文件可缺省 | 第三额度来源，格式与命令输出相同。第四来源是本机 Codex 最新会话，同名行取最先出现的 |
| `FLEET_TMUX` | 自动在 `PATH`、`/opt/homebrew/bin/tmux`、`/usr/local/bin/tmux` 查找 | 指定 `tmux` 可执行文件路径 |
| `FLEET_TMUX_SOCKET` | 空（默认用 `-L fleet`） | 指定独立的 tmux 套接字路径，测试隔离时必设，避免碰真实 `-L fleet` |

## 六、最小可跑示例

```bash
export FLEET_HOME="$HOME/fleet-data"
mkdir -p "$FLEET_HOME"

python3 scripts/task-activator.py add T1 "第一条任务" --owner 舰员乙
python3 scripts/task-activator.py list
python3 scripts/task-activator.py report
```

IM 接力要多两步：

```bash
cp examples/im-contacts.sample.json "$FLEET_HOME/im-contacts.json"
# 编辑它：填上真实的 app_id 与各角色的用户 ID
export IM_APP_SECRET="……"
python3 scripts/relay/im-send.py Owner "测试消息"
```

## 七、怎么确认配错了

所有配置错误都会打印**一句人话 + 怎么修**，不会抛 Python 堆栈。常见几条：

```
缺少环境变量 FLEET_HOME（舰队工作目录）。见 scripts/README-env.md
配置错误：找不到 IM 配置文件：/path/im-contacts.json
配置错误：app_secret_file 里的环境变量 SECRETS_DIR 没有设置，路径展不开：${SECRETS_DIR}/im-app-secret
```

看到堆栈说明是真的出 bug 了，不是没配——这两种要能一眼分开。

## 舰长登记舰员

登记命令使用 `$FLEET_HOME/fleet-table.json`。下面假设 `review-lead` 已是清单里的舰长。工作目录可以用当前路径，职责会在 `--start` 时等输入提示符就绪后投递。

```bash
# 启动并登记一个新舰员
python3 scripts/fleet-member.py add --key review-worker --name "复审舰员" \
  --role crew --captain review-lead --cmd 'codex' --cwd "$PWD" \
  --brief "核对变更和测试结果" --start

# 登记已经在舰队 tmux 套接字上的会话
python3 scripts/fleet-member.py add --key live-worker --name "现场舰员" \
  --role crew --captain review-lead --attach review-live

# 收工删除并停止会话
python3 scripts/fleet-member.py remove review-worker --stop
```

省略 `--stop` 会保留 tmux 会话。`list` 按舰长分组，`list --json` 输出以成员键为索引的 JSON 对象。`add`、`remove` 成功时输出 `OK <动作> <键>`，错误以 `ERR` 开头。如果已登记但起会话或投递职责失败，登记会保留。先用 `list` 核对，按失败步骤处理。

[清单样例](tmux/fleet-table.sample.json) 展示了 `role`、`captain`、`cwd`、`brief` 和 `main`。旧表省略 `role` 时，键 `captain` 识别为舰长，其余识别为舰员。没写归属的旧舰员归该键下的舰长。主舰长优先取 `main: true`，未标记时取清单里的第一位舰长。登记新主舰长时，`--main` 会取代旧主舰长标记。

## 把现有 iTerm2 舰队导进来

在 iTerm2 设置中开启 Python API，使用运行客户端时同一个 Python 环境安装 `iterm2`（`python3 -m pip install iterm2`）。在仓库根目录运行三步。

1. 扫描现有 iTerm2 标签。也可用 `from-table` 合并旧的恢复清单。
   ```bash
   umask 077
   python3 scripts/fleet-import.py scan --json > scan.json
   # 如沿用旧清单，改用：
   # python3 scripts/fleet-import.py from-table "$FLEET_HOME/recovery/fleet-table.json" --json > scan.json
   ```
2. 生成并核对计划。为舰员的 `captain` 填入已有舰长的键，或填计划前面先登记的舰长键。核对原命令和续接命令，尤其是带空格、引号的参数。macOS 的进程列表可能压平参数边界。
   ```bash
   python3 scripts/fleet-import.py plan scan.json --json > plan.json
   ```
3. 预演，再执行已核对的计划。每名成员返回 `OK`、`SKIP` 或 `ERR`，个别成员失败后仍会继续处理。
   ```bash
   python3 scripts/fleet-import.py apply plan.json --dry-run
   python3 scripts/fleet-import.py apply plan.json
   ```

- `register` 只登记 iTerm2 会话。已登记成员可在客户端收取两步投递，也可从终端页签跳转到 iTerm2。
- `takeover` 串行退出原代理，在 tmux 续接原会话，看到提示符后给原标签加「已移到软件」。接管需要代理处于输入就绪状态，原标签有一个窗格和能留存的 shell。若会话号未知、同一会话仍在运行，或同类代理的会话号无法核实，接管会停止。若回滚时发现有另一份同一会话在运行，会停止恢复以防双开，结果会指明未恢复的步骤。已只登记的成员若要重新导入，先用 `fleet-member.py remove <键>` 移除该登记。
- 扫描可读取启动器登记在 iTerm2 会话变量 `user.fleetImportEnvNames` 里的变量名数组。普通旧标签没有这项记录时默认只登记。已核实原会话使用默认环境的，可在对应计划项填 `"environment_reviewed": true` 后选择 `takeover`。带额外变量的，把所需 `KEY=VALUE` 每行写入一个当前用户拥有的普通文件，执行 `chmod 600 "$FLEET_HOME/account.env"`，将该文件路径填到对应计划项的 `env_file`，再选择 `takeover`。值按字面传给 tmux 中的启动进程。扫描和计划只记录变量名，导入器只检查文件路径和权限。
