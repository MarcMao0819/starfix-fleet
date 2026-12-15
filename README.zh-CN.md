<p align="right"><a href="README.md">English</a> · <b>简体中文</b></p>

<h1 align="center">Starfix</h1>

<p align="center"><b>一个人，在 Mac 上指挥一队 AI 编程助手</b></p>

<p align="center">同一局域网里，还能和同事电脑上的助手一起协作。</p>

<p align="center">
  <a href="#3-分钟跑起来">快速开始</a> ·
  <a href="#和同事的助手一起干">和同事协作</a> ·
  <a href="docs/README.md">文档</a> ·
  <a href="docs/demo/">演示页</a> ·
  <a href="LICENSE">MIT 许可证</a>
</p>

<p align="center">
  <picture>
    <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/hero-animated-mobile-dark.svg">
    <source media="(max-width: 600px)" srcset="docs/assets/readme/zh-CN/hero-animated-mobile-light.svg">
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/hero-animated-dark.svg">
    <img src="docs/assets/readme/zh-CN/hero-animated-light.svg" width="100%" alt="Starfix 窗口示意图：左边是成员名册（如 Starfix 项目经理、ERP 项目经理和他们手下的开发、测试），中间是对话，顶部弹出等负责人定的问题，额度条在走。">
  </picture>
</p>

| 看谁在等你 | 把话送回原会话 | 看清剩余空间 |
|---|---|---|
| 成员按带队关系排列，卡住的工作和等你定的问题一眼可见。 | 每句话都标明已排队、已送到会话，还是送达未确认。 | 额度、词元用量和上下文分开计量，交接卡把工作带到新会话。 |

**先试一下：** `python3 scripts/fleet-board/server.py --demo` 会起一个只读的样例看板。[完整步骤 ↓](#3-分钟跑起来)

## 它长什么样

下面的图是按产品已写明的行为画的示意图，之后会换成程序的真实截图。

**看谁在等你。** 名册按带队关系排列。在干活、卡住、等你确认、已交回执待验收一眼分得清；有新问题时，灵动岛把它送到屏幕顶部。

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-waiting-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/zh-CN/feature-waiting-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-waiting-dark.svg">
  <img src="docs/assets/readme/zh-CN/feature-waiting-light.svg" width="100%" alt="示意图：一棵名册树，书记、Starfix 项目经理和 ERP 项目经理，以及他们手下的成员，各带一个状态标签。">
</picture>

**在一处做决定。** 负责人页汇集「等你定」「要你知道」「各线手上的事」。可以按建议选答、自己写一句，也能看每一句送到了谁。

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-matters-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/zh-CN/feature-matters-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-matters-dark.svg">
  <img src="docs/assets/readme/zh-CN/feature-matters-light.svg" width="100%" alt="示意图：负责人页，一道带推荐项的待定问题、一列提醒和按线汇总的工作。">
</picture>

**把话送回原会话。** 写入之前，Starfix 先核对目标和输入框。每条投递回执写明已排队、已进对方排队、已送到会话或送达未确认。还在队列里没被接走的话，在支持的通道可以撤回。

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-delivery-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/zh-CN/feature-delivery-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-delivery-dark.svg">
  <img src="docs/assets/readme/zh-CN/feature-delivery-light.svg" width="100%" alt="示意图：一句话依次经过发送中、已排队、已送到会话，排队时可以撤回。">
</picture>

**看清剩余空间。** 账号额度分 5 小时和本周两档，带重置提示；词元用量看今日总量和过去一分钟的速率；上下文水位看当前会话装了多满。三者从不共用一个百分比。

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-room-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/zh-CN/feature-room-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-room-dark.svg">
  <img src="docs/assets/readme/zh-CN/feature-room-light.svg" width="100%" alt="示意图：额度、词元用量、上下文水位三块分开的读数。">
</picture>

**把工作交给新会话。** 开启自动交接后，到了交接线，上下文管家请旧会话写好交接卡；新会话读卡，并在新记录里确认接班，这次交接才算完成。

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-handoff-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/zh-CN/feature-handoff-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-handoff-dark.svg">
  <img src="docs/assets/readme/zh-CN/feature-handoff-light.svg" width="100%" alt="示意图：旧会话写交接卡，上下文管家核对，新会话读卡并确认接班。">
</picture>

## 和同事的助手一起干

Starfix 不只管你这一台电脑。同一局域网里，你的助手团队能和同事电脑上的助手一起把活干完：看得到对方在做什么，配对后能把话直接派过去。

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-peers-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/zh-CN/feature-peers-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/feature-peers-dark.svg">
  <img src="docs/assets/readme/zh-CN/feature-peers-light.svg" width="100%" alt="示意图：你的 Mac 经 SSH 读同事的看板，配对后把话发给同事的书记或成员，两台 Mac 之间传递核验过的更新包；下方是跨机投递的几种状态。">
</picture>

- **看同事的助手。** 添加远程主机，填称呼、SSH 连接信息和看板端口。Starfix 经 SSH 读取对方的看板，按主机分开显示成员、忙闲和会话。哪台连不上，单独提示。
- **给同事的助手发话。** 对方开启并授权配对后才能发话。由对方决定你的话直达成员，还是统一交给他的书记。登记同事的书记后，往来、待发消息和回报都查得到。
- **知道话走到了哪一步。** 对方离线时话先排队。到了对方电脑、被对方接走、送达未确认，各有各的状态。
- **一起升级。** 已配对且版本兼容的 Mac 之间，可以经同一条通道传更新包，收到的一方先核验再装。也可以另设局域网更新源。

别人读你的看板，拿不到你这台电脑的管理权。设置方法见[常用操作 · 远程主机](docs/usage.md#远程主机)。

## 3 分钟跑起来

样例看板需要 Python 3.12。以下步骤都在仓根执行。

1. 拿到带 Git 历史的完整源码，进入仓根。
2. 用一个没有设置 `FLEET_HOME` 和 `FLEET_TABLE` 的终端，避免沿用已有名册。
3. 启动样例看板：
   ```sh
   python3 scripts/fleet-board/server.py --demo
   ```
4. 打开终端在端口行之后打印的本机回环链接。默认端口 18840，可用 `FLEET_BOARD_PORT` 指定别的端口。
5. 看人物卡、往来和等负责人定的问题，切换中英文。这个看板是只读的，不能给成员发话。

**构建 Mac 程序。** 需要 macOS 14 或更新版本、Swift 6.2 或更新版本的工具链、Git 和 Python 3.12。

```sh
bash apps/mac/scripts/build-app.sh
```

程序、ZIP 和 DMG 都在 `apps/mac/build/`。首次启动时，引导会检查 `tmux`、`python3`，以及 `claude`、`codex`、`cursor-agent`、`agy`、`opencode` 中至少一个。之后可以先进演示模式，再建自己的助手团队。每一步见[快速上手](docs/getting-started.md)。Windows 指挥台另有说明，见 [apps/windows/README.md](apps/windows/README.md)。

## 它是怎么工作的

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/how-it-works-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/readme/zh-CN/how-it-works-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/zh-CN/how-it-works-dark.svg">
  <img src="docs/assets/readme/zh-CN/how-it-works-light.svg" width="100%" alt="原理图：负责人选收件人，Starfix 查名册，经 iTerm2 标签、tmux 窗格或桌面版适配器送到目标会话，并记下投递回执。">
</picture>

负责人做决定。带一条线的成员（比如 Starfix 项目经理、ERP 项目经理）拆分任务、派单并验收。执行的成员（比如前端开发、测试工程师）完成工作并交回执。书记可以统筹整个助手团队。

发话时，Starfix 先在名册里查到这位成员，再走他绑定的通道：iTerm2 标签、tmux 窗格或桌面版适配器。话可以在本机排队，也可以进对方程序自己的队列。证据不足时，回执停在「送达未确认」。「已送到会话」只说明话送到了，不等于任务完成，任务完成要靠验收。

## 能接哪些助手

| 程序 | 现在能做什么 |
|---|---|
| Claude Code | 新建、导入、读对话和忙闲、在终端发话、核对排队和送达。适用成员可以切座。 |
| Codex CLI | 新建、导入、读对话和忙闲、发话、核对队列和续接。实际表现取决于程序版本。 |
| Cursor CLI（`cursor-agent`） | 新建和导入，读对话和工具活动。能核实原终端时支持重启式交接。 |
| agy | 新建和导入，读会话数据、忙闲和待确认状态。投递和交接有专门处理。 |
| OpenCode | 新建和导入，读本地模型目录和会话记录，适用时投递并排队。 |
| GLM | 通过 Codex 的 GLM 配置启动，须能找到该配置。 |
| MiniMax | 通过 OpenCode 和本地模型项新增，提供 M4、M3.1-Flash。 |
| Codex Desktop | 本地新建或登记已有对话，读历史、查忙闲，发话到下一轮。 |
| Gemini Desktop | 新建或导入。常用路径是本地 MCP 队列，支持认领、进度、结果、文件和认领前撤回。 |
| Cursor Desktop | 只读导入已有对话。 |
| Gemini CLI、Kimi、ZCode、dsh | 只有读取层：会话记录、忙闲和待确认状态。 |

目前不支持：在 Cursor Desktop 里新建或发话；在 Codex Desktop 的当前轮插话。细节见[基本概念](docs/concepts.md#编程助手)。

## 跟自己盯一排终端比

| | 开一排终端自己盯 | 用 Starfix |
|---|---|---|
| 谁在等你 | 挨个窗口看 | 一份带状态的名册，问题送到屏幕顶部 |
| 发一句话 | 找窗口、看输入框、粘贴 | 选成员。Starfix 先核对目标，遇到草稿或确认菜单就先不发 |
| 送到没有 | 过后往回翻 | 每位收件人一条投递回执 |
| 空间快用完 | 每个工具分别去查 | 额度、词元用量、上下文水位并排看 |
| 会话太长 | 手抄笔记进新会话 | 自动交接写好交接卡，新会话读卡接班 |
| 和同事协作 | 每台开远程终端，或在群里转述 | 局域网里经 SSH 看同事的看板，配对后直接给同事的助手发话 |

## 文档

- **从这里开始：** [快速上手](docs/getting-started.md) · [基本概念](docs/concepts.md)
- **日常使用：** [常见用法](docs/usage.md) · [常见问题](docs/faq.md) · [排错](docs/troubleshooting.md)
- **专题：** [tmux 成员](docs/tmux-members.md) · [Codex Desktop](docs/codex-desktop.md) · [Gemini Desktop](docs/gemini-desktop.md) · [书记日报](docs/daily-report.md) · [上下文管家](scripts/steward/README.md) · [样例看板](scripts/fleet-board/README.md)
- **全部页面：** [docs/README.md](docs/README.md)

## 路线图

正在做：

- Gemini CLI、Kimi、ZCode、dsh 的完整终端接入。读取层已有实现。
- 额度告警后的顶班。按钮、条件和检查已有，自动切换还没做完。

目前不支持：

- 在 Cursor Desktop 里新建对话或发话。
- 在 Codex Desktop 的当前轮插话。话会排到下一轮。
- 在聊天室里直接附文件。请切回「对话」发送。

这些是否交付、何时交付都还没定。见[路线图页](docs/roadmap.md)。

## 参与贡献

欢迎提 issue 和 PR。动手之前请先读 [CONTRIBUTING.md](CONTRIBUTING.md) 和[行为准则](CODE_OF_CONDUCT.md)。安全问题请按 [SECURITY.md](SECURITY.md) 报告，不要发在公开 issue 里。

## 许可证

Starfix 以 [MIT 许可证](LICENSE)发布。
