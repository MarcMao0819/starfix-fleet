# Starfix

Starfix 是一个管理 AI 编程工具会话的桌面应用。它把成员状态、对话、消息投递和待办事项放在一个看板中，并支持从 iTerm2 或 tmux 恢复工作会话。此源码基于 Starfix 第 2010 版。

## 构建 macOS 应用

需要 macOS 14 或更新版本、Swift 6.2 或更新版本的 Apple 工具链、Git 和 Python 3.12。终端集成功能按需安装 iTerm2 或 tmux。打包需要可下载 Swift 依赖，或已有可用的 SwiftPM 缓存。

在仓根运行：

```sh
bash apps/mac/scripts/build-app.sh
```

产物在 `apps/mac/build/`，包括 `Starfix.app`、ZIP 和 DMG。构建脚本用本仓提交数和短提交号生成「关于 Starfix」的版本信息。局域网更新地址可用 `FLEET_UPDATE_URL` 指定，格式示例为 `http://<your-mac>.local:8790/`。

## 运行测试

安装 Python 测试依赖 `websockets`，并把 `python3`、`tmux` 和 macOS 系统工具放在 PATH 中。以下命令为会话测试创建独立的 HOME、临时目录和舰队目录。

```sh
test_root="$(mktemp -d)"
mkdir -p "$test_root/home" "$test_root/tmp" "$test_root/fleet"
env -u GITNEXUS_MCP_BEARER_TOKEN -u CLAUDE_CODE_MESSAGING_TOKEN \
  env -i HOME="$test_root/home" TMPDIR="$test_root/tmp" \
  PATH="$PATH:/usr/sbin:/sbin" TZ=Asia/Singapore \
  FLEET_HOME="$test_root/fleet" FLEET_TEST_ISOLATED=1 \
  PYTHONPATH="$PWD/scripts" \
  python3 -m unittest discover -s scripts/sessions -p 'test_*.py'
```

Python 语法检查用 `python3 -m compileall -q scripts`。macOS Swift 测试用 `bash apps/mac/scripts/test.sh`。

## 提 issue

- 附「关于 Starfix」里的 build 号和对应提交号，并注明系统与相关工具版本。
- 写清从哪个页面或命令开始、依次做了什么、期望看到什么和实际看到什么。
- 只附与复现有关的日志片段。提交前去掉人名、路径、会话号、地址和凭据。

## 提 PR

- 从主干开分支，每个 PR 只做一件事。
- 附相应测试，在 PR 说明里写清改了什么、怎么验、结果如何。
- 维护者审核和独立复审都通过后再由维护者合并，关闭自动合并。
- 合并后按正式发版流程跑全套测试，主干只与正式发版对齐。

许可证见 [LICENSE](LICENSE)。
