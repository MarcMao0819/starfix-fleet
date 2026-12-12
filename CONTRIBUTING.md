<p align="right"><a href="#english">English</a> · <a href="#中文">简体中文</a></p>

# Contributing to Starfix

## English

Thank you for helping with Starfix. This page covers how to report a problem, how to propose a change and which checks to run.

### Report an issue

- Include the build number and commit ID from About Starfix, plus your system and the versions of the tools involved.
- Say which page or command you started from, what you did in order, what you expected and what you saw.
- Attach only the log lines that matter for reproducing it. Remove names, paths, session IDs, addresses and credentials first.
- Report security problems as described in [SECURITY.md](SECURITY.md), not in a public issue.

### Submit a pull request

- Branch from main and keep each pull request to one change.
- Include tests. In the description, say what changed, how you verified it and what the result was.
- A maintainer merges after maintainer review and independent review both pass. Auto-merge stays off.
- After a merge, the complete release test suite runs, and main stays aligned with formal releases.
- When you change a page under `docs/`, update both the Chinese `.md` and the English `.en.md` version.
- Use the terms in [docs/glossary.md](docs/glossary.md). One Chinese term has one English translation.

### Set up for tests

Install the Python test dependency `websockets`, and make `python3`, `tmux` and the macOS system tools available on PATH. The web component tests also need Node.js. Run every command from the repository root.

| Check | Command |
|---|---|
| Python syntax | `python3 -m compileall -q scripts` |
| Session unit tests | the isolated block below |
| Sample board data | `python3 -m unittest scripts/fleet-board/test_board.py` |
| Usage API and readings | `python3 -m unittest scripts/fleet-board/test_usage_api.py scripts/usage/test_usage.py` |
| Swift tests | `bash apps/mac/scripts/test.sh` |
| Web components | `node apps/mac/web-tests/run.mjs` |
| Source smoke test | `bash apps/mac/scripts/smoke.sh` |
| App bundle smoke test | `bash apps/mac/scripts/smoke-bundle.sh` |

`compileall` writes bytecode and does not replace the tests. `smoke-bundle.sh` packages the app first when run without arguments.

The session unit tests run in a separate HOME, temporary directory and fleet folder:

```sh
test_root="$(mktemp -d)"
mkdir -p "$test_root/home" "$test_root/tmp" "$test_root/fleet"
env -i HOME="$test_root/home" TMPDIR="$test_root/tmp" \
  PATH="$PATH:/usr/sbin:/sbin" TZ=Asia/Singapore \
  FLEET_HOME="$test_root/fleet" FLEET_TEST_ISOLATED=1 \
  PYTHONPATH="$PWD/scripts" \
  python3 -m unittest discover -s scripts/sessions -p 'test_*.py'
```

## 中文

感谢你参与 Starfix。这一页讲怎么报问题、怎么提改动、跑哪些检查。

### 提议题

- 附「关于 Starfix」里的构建号和对应提交号，注明系统与相关工具版本。
- 写清从哪个页面或命令开始、依次做了什么、期望看到什么、实际看到什么。
- 只附与复现有关的日志片段。提交前去掉人名、路径、会话号、地址和凭据。
- 安全问题按 [SECURITY.md](SECURITY.md) 报告，不要开公开议题。

### 提合并请求

- 从主干开分支，每个合并请求只做一件事。
- 附相应测试，在说明里写清改了什么、怎么验、结果如何。
- 维护者审核和独立复审都通过后，由维护者合并，关闭自动合并。
- 合并后按正式发版流程跑全套测试，主干只与正式发版对齐。
- 改 `docs/` 下的页面时，中文 `.md` 和英文 `.en.md` 两版一起改。
- 术语以 [docs/glossary.md](docs/glossary.md) 为准，一个中文词只用一个英文译名。

### 测试前准备

安装 Python 测试依赖 `websockets`，把 `python3`、`tmux` 和 macOS 系统工具放进 PATH。网页组件测试另需 Node.js。以下命令都在仓根执行。

| 检查 | 命令 |
|---|---|
| Python 语法 | `python3 -m compileall -q scripts` |
| 会话单测 | 上方英文部分的隔离代码块 |
| 样例看板数据 | `python3 -m unittest scripts/fleet-board/test_board.py` |
| 用量接口与读数 | `python3 -m unittest scripts/fleet-board/test_usage_api.py scripts/usage/test_usage.py` |
| Swift 测试 | `bash apps/mac/scripts/test.sh` |
| 网页组件 | `node apps/mac/web-tests/run.mjs` |
| 源码冒烟 | `bash apps/mac/scripts/smoke.sh` |
| 应用包冒烟 | `bash apps/mac/scripts/smoke-bundle.sh` |

`compileall` 会生成字节码，不能代替测试。`smoke-bundle.sh` 不带参数时会先打包。

会话单测在独立的 HOME、临时目录和舰队目录里跑，代码块见上方英文部分。
