<p align="right"><a href="getting-started.en.md">English</a> · <b>简体中文</b></p>

# 入门

先用样例看板看懂界面，再构建 Mac 应用，用演示模式看一支舰队怎么跑，最后建自己的舰队。以下命令都在 `starfix-fleet` 仓根执行。

## 1. 看样例看板

需要 Python 3.12。

1. 拿到完整源码，进入仓根。
2. 选一个没有设置 `FLEET_HOME` 和 `FLEET_TABLE` 的终端，避免样例读到你已有的名册。
3. 启动样例看板：

   ```sh
   python3 scripts/fleet-board/server.py --demo
   ```

4. 终端会先打印端口行，再打印本机回环链接。打开这个链接。默认端口是 18840，要换端口就设 `FLEET_BOARD_PORT`。
5. 看人物卡、往来和等负责人定的问题，可以切换中英文。

这个看板是只读的，不能从网页给成员发话。它不启动桌面程序。样例数据在 `scripts/fleet-board/demo/`。

## 2. 构建 Mac 应用

需要 macOS 14 或更新版本、Swift 6.2 或更新版本的工具链、Git 和 Python 3.12。打包要能下载 Swift 依赖，或者已有可用的 SwiftPM 缓存。

```sh
bash apps/mac/scripts/build-app.sh
```

产物在 `apps/mac/build/`：`Starfix.app`、`Starfix.zip` 和 `Starfix.dmg`。仓内没有附可下载的成品。

双击 `Starfix.app` 打开。也可以打开 DMG，双击其中的安装包按提示安装。系统拦截首次启动时，按 [Mac 应用说明](../apps/mac/README.md) 检查「隐私与安全性」。

## 3. 首次引导，然后看演示

首次引导依次是：看角色说明 → 检查工具 → 选择舰队文件夹 → 选择界面样式。

检查工具这一步要求找到 `tmux`、`python3`，以及 `claude`、`codex`、`cursor-agent`、`agy`、`opencode` 中至少一个。补齐后点「重新检查」。只想看演示也要过这一步。

在最后一步点「先看演示」。已经进了主界面的话，用「舰队 → 看演示」。演示会建一位舰长、两位舰员的临时名册，在独立的 tmux 环境里循环播放派单、受阻、答题和回执。点「退出演示」会清理这次演示。

## 4. 建自己的舰队

退出演示后，有两种起法：

- **新建。** 新建舰长时，可以写好职责交给已登记的书记去建，也可以直接建。终端成员按登记、启动、等就绪、发第一句话、完成这几步创建。
- **导入舰队。** 从近期会话记录、iTerm2 标签或已有清单导入，可按工作目录和程序筛选，改名，指定角色和上级。

导入 iTerm2 要先启用 iTerm2 的 Python API，并按系统提示允许自动化，见 [环境说明](../scripts/README-env.md)。

## 下一步

- [概念](concepts.md)：负责人、舰长、舰员、事项和交接各指什么。
- [常用操作](usage.md)：发话、答题、看额度、开自动交接。
- Windows 指挥台另有说明，见 [apps/windows/README.md](../apps/windows/README.md)，不要照搬 macOS 的步骤。
