# Starfix（macOS 客户端）

**语言 / Language：** [中文](README.md) · [English](README.en.md)

## 新用户三步

1. 下载 `Starfix-<版本号>-<构建号>.zip`，解压，得到 `Starfix.app`。
2. 双击 `Starfix.app`。第一次如果系统拦住，打开「系统设置 → 隐私与安全性」，点「仍要打开」。也可以在终端里对这个程序包执行 `xattr -dr com.apple.quarantine Starfix.app`，然后再双击。
3. 照着屏幕上的引导点：它会检查这台电脑、让你选一个舰队文件夹，然后你可以看演示、新建舰长，或把我已经在用的 agent 会话搬进来。

程序包里已经带了要用的脚本、规程和模板，不用先设环境变量，也不用从源码构建。缺了 tmux、Python 3，或任何一个能当舰长、舰员的程序时，屏幕上会说明它是干什么的，并给一条可以复制的安装命令。装好后点「重新检查」。不会因为缺东西就直接退出。

舰队文件夹默认在你的用户目录下，名字是 `fleet-data`，可以改。里面没有清单时，会建一份空的。

把 iTerm2 里开着的会话接进来时，系统会问一次「Starfix 想要控制 iTerm2」，点「允许」。软件靠这个找到原来的标签、把你写的话送过去。点过「不允许」的话，到「系统设置 → 隐私与安全性 → 自动化」里，把 Starfix 下面的 iTerm2 打开。

### 这台 Mac 适合开几位成员？

| Mac 内存 | 全开 Claude | 全开 Codex |
|---|---:|---:|
| 8 GB | 最多 2 位 | 最多 4 位 |
| 16 GB | 最多 4 位 | 最多 8 位 |
| 32 GB | 最多 8 位 | 最多 10 位 |


macOS 报内存紧张时，Starfix 会显示当前成员数，按空闲时长列出最多三位可优先关闭的成员，由你决定是否关闭。普通提醒最多每 30 分钟一次，升为严重压力时立即提醒。「设置 → 内存紧张提醒」默认开启。

## 给开发者

`Starfix.app` 把跟随主窗口的成员抽屉、顶部的灵动岛和主窗口打成一个原生 macOS 应用，并带「移动模式」让各窗口自由摆放、按屏幕布局记忆位置。agent 会话常驻在后台 tmux 里，关掉窗口不会中断会话。

使用 Swift 6.2 或更新版本。从仓根构建程序包和安装盘：

```bash
bash apps/mac/scripts/build-app.sh
```

[版本号和构建号](../../docs/release.md)由打包脚本写入应用。产物是 `apps/mac/build/` 下的 `Starfix.app`、`Starfix-<版本号>-<构建号>.zip` 和 `Starfix-<版本号>-<构建号>.dmg`。本机钥匙串里有可用的「Fleet 本机签名」时，构建会沿用这个签名身份。其他电脑使用临时签名。设 `FLEET_REQUIRE_LOCAL_SIGNATURE=1` 可在本机身份不可用时中止打包。

打开 DMG，双击「安装 Starfix-<版本号>-<构建号>.pkg」，按提示安装。首次打开的步骤见盘里的「先看我.txt」。也可以运行 `bash apps/mac/scripts/install-app.sh`，它会等要被替换的这一份正在运行的 Starfix（或旧版 `Fleet.app`）退出（最多等 60 秒，超时就不装、原程序不动；别处开着的 Starfix 不等）、把旧程序包备份进 `.fleet-backups.noindex/`、安装到 `/Applications/Starfix.app`，并放一条隐藏的兼容符号链接 `Fleet.app -> Starfix.app`，让继续引用 `/Applications/Fleet.app/Contents/Resources/scripts/fleet-member.py` 的脚本无缝可用。加 `--no-open` 可安装后不打开，加 `--target-dir <目录>` 可试装到其他目录。更新时会另加 `--wait-pid` 等指定进程退出，再用 `--exec` 直接打开新程序；不写这些参数就是手动安装，用法同上。等待中会在 stderr 写明在等哪个进程（pid、路径）；换包没成功时会把目标位置上原来的程序重新打开。手动安装时如果别处还开着 Starfix，`open` 通常只是把那份切到前台，不会另开一份。

局域网更新清单提供单独的兼容压缩包。旧版 Fleet 按原流程检查摘要和签名、备份并安装。新版首次以旧包名启动时会原子交换包目录和隐藏链接，再从 Starfix.app 启动；旧脚本路径始终可用。下载页仍提供解压为 Starfix.app 的常规压缩包。

打包时如果设了 `FLEET_UPDATE_URL`，会写进程序包，作为默认更新地址。舰队文件夹里的 `config.json` 可以用 `update_url` 盖过它（空着或文件坏了就不盖）。两个都没有就不检查。程序打开一分钟后检查一次，之后每 30 分钟。只有发布包的构建号比本机大才会提示更新。更新前会核对下载文件，并确认新包和正在运行的这份是同一张签名证书，对不上就拒绝安装。换包脚本的输出记在 ~/Library/Logs/Starfix/，只留最近 10 份。菜单「Starfix → 检查更新…」可以马上检查。自动检查失败不弹窗。命令行加上 `--check-update` 只查这一次，对话框关掉后程序自己退出，不打开主界面。设了 `FLEET_PREFERENCES_SUITE` 时，偏好写到这个独立名字下，不写进平时那份系统偏好。`FLEET_ALLOW_PARALLEL=1` 用来并排另开一份：不把已经开着的叫到前台，也不打开主界面。

```bash
bash apps/mac/scripts/publish-lan.sh
```

这会把压缩包和安装盘拷到发布目录（默认是舰队数据目录下的 `release`，可用 `FLEET_RELEASE_DIR` 改），写好版本说明和一页中文下载页，并在本机 8790 端口提供下载。端口被占用会停下来，不抢占。`FLEET_RELEASE_PORT` 可改端口。`--status` 打印两种下载地址，`--stop` 停掉服务。发布前会检查程序包里没有家目录路径。

没设 `FLEET_SCRIPTS_DIR` 时，程序用包里的 `Contents/Resources/scripts`。从「应用程序」打开 Starfix 后，新成员的第一句话会引用 `/Applications/Starfix.app/Contents/Resources/scripts/fleet-member.py`（通过兼容链接访问旧路径 `/Applications/Fleet.app/Contents/Resources/scripts/fleet-member.py` 同样有效）。

跑检查：

```bash
bash apps/mac/scripts/test.sh
node apps/mac/web-tests/run.mjs
bash apps/mac/scripts/smoke.sh
bash apps/mac/scripts/smoke-bundle.sh
```

`smoke-bundle.sh` 也可以接收已安装的 `Starfix.app` 路径，直接用隔离数据检查该包。

`run.mjs` 跑的就是 `node --test apps/mac/web-tests/`，多一层整体超时：到点（默认 600 秒，`WEB_TEST_TIMEOUT` 改）没跑完就整组杀掉、退出码 124，并报出最后在载入的文件和没跑完的测试。哪份测试文件载入时抛错，只有它一条红（`load './x.test.mjs'`），其余照常跑。

### 资源检查

在已登录的 macOS 图形会话中运行，需安装 tmux 和 Python 3。脚本默认取本工位构建的程序包，缺包或提交号不一致时会重新构建。也可以用 `STARFIX_CHECK_APP` 指向另一份本地待测包。

```bash
bash apps/mac/scripts/resource-check.sh              # 0、5、10 位，每档 2 分钟
bash apps/mac/scripts/resource-check.sh --minutes 10 # 同三档，每档 10 分钟
bash apps/mac/scripts/resource-check.sh --hour       # 发大版前单跑，10 位，60 分钟
bash apps/mac/scripts/resource-check.sh --self-test  # 检查判线和进程计数
```

全套第 12 项调用第一条命令。每条预算输出一行 `PASS` 或 `FAIL`，附实数和上限。退出码 0 表示全部通过，1 表示超线，2 表示测量条件不成立。每档的 `MEASURE` 行给出逐分钟新 PID 数、各 PID 的一分钟最高平均 CPU、全家 CPU 及 RSS 统计。CPU 的 100% 代表一个核，峰值取一秒采样。RSS 明细为 MiB，判线用十进制 MB。短命进程按滚动 60 秒判线。

默认预算为 0 / 5 / 10 位时全家平均 CPU 分别 ≤ 4% / 8% / 9%，单进程一分钟 CPU ≤ 25%，全家峰值 RSS ≤ 800 MB，一分钟新 PID ≤ 6 个。小时检查另要求末次 RSS 相对首次数值的增幅 ≤ 10%。

脚本使用临时舰队、独立 tmux 套接字和 LOWSPEC 偏好。程序先预热至少 10 秒，确认已打开临时舰队后开始计时。每位合成成员每秒追加一条记录，开头和结尾从本次看板读回验证。统计范围包括应用进程树和私有 tmux 服务，CPU 纳入已回收子进程。合成成员占位进程、测量器、WindowServer 和系统代管的 WebKit 进程不计入。脚本用内核 fork 事件和子 PID 列表计数；若多个极短子进程在同一内核事件交付前均被回收，实际数可能高于观测值。

### 环境变量和保存的设置

舰队文件夹和 tmux 的位置按这个顺序取：环境变量，然后是上次在「设置…」里保存的，都没有就走进首次引导。token 来源和额度来源先看环境变量 `FLEET_TOKENS_URL`、`FLEET_QUOTA_CMD`、`FLEET_QUOTA_URL`，没有再读舰队文件夹里的 `config.json`。文件坏了就当没配。

| 变量 | 说明 |
|---|---|
| `FLEET_HOME` | 舰队工作目录。打包后的程序可以不设，改用保存的设置或首次引导 |
| `FLEET_SCRIPTS_DIR` | 脚本目录。不设就用程序包里的 |
| `FLEET_TMUX` / `FLEET_TMUX_SOCKET` | tmux 可执行文件，以及测试用的独立套接字。不设套接字时用 `-L fleet` |
| `FLEET_BOARD_PORT` | 看板起始端口，默认 `18840`。被别的程序占了会往上找 |
| `FLEET_BOARD_DEMO` | 设为 `1` 时看板用仓库里的演示数据，而不是舰队文件夹里正在变的那些文件 |
| `FLEET_PREFERENCES_SUITE` | 偏好用这个独立名字保存，不写进平时那份系统偏好 |
| `FLEET_ALLOW_PARALLEL` | 设为 `1` 时并排另开，不打扰已经开着的那份，也不打开主界面 |

完整的脚本变量表见 `scripts/README-env.md`。

从源码起一支隔离的演示舰队时，仍然要自己导出 `FLEET_HOME` 和 `FLEET_SCRIPTS_DIR`，并给 tmux 一个单独的套接字，避免碰到正在用的舰队。步骤和以前一样：把 `scripts/fleet-board/demo/` 拷进临时目录，写三行 `fleet-table.json`，再跑 `scripts/tmux/fleet-tmux.sh up`。程序里的「看演示」会自己做这些事，并且如果包里有 `scripts/fleet-board/demo/play.py`，会用 `--loop` 把它一起拉起来。

### 已知限制

- 只支持 macOS 14 及以上。
- 本机证书和临时签名都用于本地构建。首次打开时，系统仍可能要求确认。
- 上下文管家和恢复脚本这一版还不接 tmux。没有水位时，成员头像不画外圈，也不报错。
