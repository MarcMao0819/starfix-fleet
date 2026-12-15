# 术语表 · Glossary

Starfix 中英对照词表。翻译（中→英、英→中）一律以本表为准，一词一译，不得同义替换。产品始终叫 **Starfix**，仓库名始终写 `starfix-fleet`。
Bilingual term list for Starfix. Every translation in this repository follows this table exactly — one term, one rendering, no synonyms. The product is always **Starfix**; the repository is always `starfix-fleet`.

正文用表中写法，句首、菜单与标题可按英文大小写习惯处理，复数正常变化。引用旧版原文、命令和代码时保留原拼写，真实截图中的文字以该版本界面为准。第五节列出的旧写法只供校对，不作备选译名。
Use the forms in this table in running text; sentence starts, menus and headings may follow English capitalization, and plurals inflect normally. Quotes from older text, commands and code keep their original spelling, and real screenshots show whatever that version of the interface says. The old forms in section 5 are for proofreading only, never alternative translations.

## 一、核心角色与机制 · Core roles and mechanisms

| 中文 | English | 备注 / Note |
|---|---|---|
| Starfix | Starfix | 产品名，中英文同名，不翻译；fleet 只表示舰队 / product name, the same in both languages; fleet only means the fleet |
| 书记 | Secretary | 高于舰长的一层，自己占一格，可以有舰员 |
| 舰长 | captain | 负责一条线，拆分任务、分派并验收 / runs a team: splits, dispatches and accepts work |
| 主舰长 | primary captain | 只在讲默认联系对象时用 / only when talking about the default recipient |
| 副舰长 | deputy | 归舰长带领，也可带舰员 / led by a captain, may lead crew members |
| 主窗 / 主窗口 | main window | 舰长所在的那个常驻会话 / the captain's resident session |
| 舰员 | crew member | 复数 crew members；集合名词用 crew，不把一位成员称作一个 crew / plural crew members; crew is the collective, never one member |
| 负责人 | Owner | 做决定、发话和看结果的人；旧写法「指挥官」不再用于新写的文字 / the person who decides and gives instructions; the old Chinese form 指挥官 is no longer used in new text |
| 对接人 | stakeholder | 业务侧的人（质量/生产/财务/商务） |
| 任务 | task | 有具体交付要求、派出去的工作 / work dispatched with a concrete deliverable |
| 事项 | matter | 需要持续跟进、可更新和结束的条目，页面标题用 Matters / an item followed over time; page title Matters |
| 任务书 | task book | |
| 回执 | receipt | |
| 三态 | three terminal states (PASS/FAIL/BLOCKED) | 单独指某一态时用 terminal state |
| 任务激活器 | task activator | 简称「激活器」= activator |
| 请示浮窗 | ask panel | |
| 浮窗 | floating panel | 置顶星图小窗 / always-on-top star map panel |
| 客户端 | client | Mac 客户端 = Mac client |
| 星图 | star map | 浮窗里的舰队拓扑与消息飞行画面 / the fleet topology and flying-message view in the floating panel |
| 收件箱 | inbox | |
| 对话信箱 | chat mailbox | `$FLEET_HOME/owner-chat.jsonl` |
| 决策面板 | decision panel | |
| 离席模式 | away mode | |
| 并线 / 波 | merge / wave | 「一波并线」= one merge wave |
| 门 / 门禁 | gate | 「过门」= pass the gates |
| 判据 | criterion | 复数 criteria |
| 判别力 | discriminability | 「有判别力」= discriminating |
| 战例 | case file | 「落一条战例」= file a case |
| 踩坑 | pitfall | |
| 机检 | machine check | |
| 轨迹编译 | Trajectory Compiler | 作动词时 compile the trajectory |
| 归纳器 | inducer | |
| 运行器 | runner | |
| 轮询器 | poller | |
| 漂移 | drift | |
| 版本真相 | version truth | 版本真相文件 = version-truth file |
| 先停后换 | stop-then-swap | |
| 自伤 | self-inflicted incident | 「自伤率」= self-inflicted incident rate |
| 上升 | escalate | 「上升项」= escalation |
| 自决 | decide autonomously | 「自决项」= autonomous decision |
| 备案 | file (a note) | 「备案通过」= ruled and filed |
| 克隆槽位 | clone slot | |
| 一次性库 | throwaway database | |
| 两步投递 | two-step delivery | |
| 两步投递的 tmux 版 | tmux two-step delivery | `scripts/send-to-tmux.sh` |
| 关键词 | keyword | 投递读回用的那个词 |
| 整点报 | hourly report | |
| 停工哨兵 | stall sentinel | |
| 断流看门狗 | disconnect watchdog | |
| 上下文水位 / 水位 | context watermark | 当前会话占用的比例；`used_percentage` / share of the context window in use |
| 交接 | handoff | 由新会话接手原会话的工作 / a new session takes over an old session's work |

## 二、占位符映射 · Placeholder mapping

翻译时占位符一并译成英文，形状（尖括号）保持不变。
Placeholders are translated too; the angle-bracket shape is preserved.

| 中文占位 | English placeholder |
|---|---|
| `<日期>` | `<date>` |
| `<代号>` | `<code>` |
| `<单号>` | `<task ID>` |
| `<角色>` | `<role>` |
| `<项目>` | `<project>` |
| `<外部ERP>` | `<external ERP>` |
| `<业务域A>` / `<业务域B>` | `<domain A>` / `<domain B>` |
| `<模型A>` / `<模型B>` | `<model A>` / `<model B>` |
| `<质量负责人1>` | `<QA lead 1>` |
| `<生产负责人1>` | `<production lead 1>` |
| `<采购负责人>` | `<procurement lead>` |
| `<销售对接人1>` / `<销售对接人2>` | `<sales stakeholder 1>` / `<sales stakeholder 2>` |
| `<商务客服>` | `<commercial support>` |
| `<同事A>` | `<colleague A>` |
| 舰员甲 / 乙 / 丙 / 丁 | Crew A / B / C / D |
| 舰员戊 / 己 / 庚 / 辛 / 壬 | Crew E / F / G / H / I |

## 三、常用短句定译 · Fixed renderings

| 中文 | English |
|---|---|
| 回执不是事实，实物才是 | a receipt is not a fact; the artifact is |
| 它红过吗 | has it ever gone red? |
| 什么情况下它会红 | under what condition would it go red? |
| 只报危险侧 | report only the dangerous side |
| 只报状态跃迁 | report only state transitions |
| 不轮询 | never poll |
| 检查点不停手 | do not stop at checkpoints |
| 收到即抽查 | spot-check on arrival |
| 一票否决 | automatic disqualification |
| 收尾条款 | closing clause |
| 读取白名单 | read whitelist |
| 承建 | build (the crew member who builds = the builder) |
| 复审 / 互审 | review / cross-review |
| 派单 | dispatch |
| 验收 | acceptance |
| 台账 | ledger |
| 画像 | profile |
| 剧本 | runbook |
| 业务心跳 | business heartbeat |
| 缺省落安全侧 | the default branch must fall on the safe side |
| 反例 | counterexample |
| 正例锚 | positive anchor |
| 两态自证 | two-state self-proof |

## 四、首页与界面用语 · Homepage and interface terms

与首页 README、示意图和文档共用。界面上的标签按表中大小写书写。
Shared with the README homepage, diagrams and docs. Interface labels keep the capitalization shown.

### 首页写法 · How the homepage names roles

首页 README、示意图和对外介绍不用舰长、主舰长、副舰长、舰员、舰队这类比喻叫法。讲角色时用下表的说法，示例成员用案例名。App 界面里的真实标签（如 Fleet Room、Fleet board）照原样写；App 界面和其余文档在改名之前仍按第一节。
The README homepage, its diagrams and outward-facing introductions do not use the nautical role names (captain, primary captain, deputy, crew member, fleet). Describe roles with the phrases below and give example members case names. Real interface labels such as Fleet Room and Fleet board stay as they are; the app and the other docs keep section 1 until they are renamed.

| 中文 | English | 备注 / Note |
|---|---|---|
| 带一条线的成员 | a member who leads a team | 首页对舰长的说法 / homepage wording for captain |
| 执行的成员 | the members doing the work | 首页对舰员的说法 / homepage wording for crew members |
| 助手团队 | your agents / team of agents | 首页对舰队的说法 / homepage wording for fleet |
| 默认 | default | 名册里主舰长的标记 / the roster badge for the primary captain |

示例成员名 · Example member names: Starfix 项目经理 = Starfix PM，ERP 项目经理 = ERP PM，官网项目经理 = Website PM，ERP 数据组长 = ERP data lead，前端开发 = Frontend dev，后端开发 = Backend dev，测试工程师 = QA engineer，文档编写 = Docs writer。

### 角色与组织 · Roles and organization

| 中文 | English | 备注 / Note |
|---|---|---|
| 成员 | member | 泛指登记在册的助手，含书记和舰长等 / any registered assistant, Secretary and captains included |
| 舰队 | fleet | 由负责人指挥的一组成员 / the members the Owner directs |
| 名册 | roster | 记录每位成员的身份、上级与会话归属 / identity, parent and session of each member |
| 上级 | parent | 新增成员表单里的带队者 / the leader in the new-member form |
| 直属成员 | direct report | 直接向某位上级汇报的成员 |
| 一条线 | team | 事项页中按带队关系归在一起的一组工作 |
| 同事书记 | peer secretary | 在远程主机上登记的对接成员 / the contact member registered on a remote host |
| 外舰 | Other fleets | 远程往来列表的栏目名 |
| 编程助手 | coding agent | 泛指程序，担任舰长或舰员后再用角色名 / the program in general; once it has a role, use the role |

助手名称面向读者写 Claude Code、Codex、Cursor、agy、OpenCode、GLM、MiniMax、Gemini；区分命令行与桌面版时加 `CLI`、`Desktop` 后缀，可执行文件保持原拼法。
Name coding agents as Claude Code, Codex, Cursor, agy, OpenCode, GLM, MiniMax and Gemini; add `CLI` or `Desktop` to tell the command-line and desktop versions apart. Executable names keep their own spelling.

### 任务、事项与决定 · Tasks, matters and decisions

| 中文 | English | 备注 / Note |
|---|---|---|
| 待定问题 | question waiting on the Owner | 需要负责人作决定的题 |
| 等你定 | Decide | 负责人页、日报的短标题；计数旁保留数量与动作的自然语序 |
| 等负责人定 | Waiting on the Owner | 状态说明，只在确实等负责人决定时用 |
| 要你知道 | Updates | 看完可以收起的提醒栏 |
| 各线手上的事 | Work by team | 按线汇总的栏目 |
| 手上的事 | Current matters | 单个成员页里的栏目 |
| 在跟 | Active | 未结事项总数 |
| 等人 | Waiting | 事项在等他人处理 |
| 卡住 | Blocked | 工作遇阻 |
| 过期 | Overdue | 已超过期限 |
| 待开工 | Pending | 已有任务、尚未开始 |
| 施工中 | In progress | 工作已开始 |
| 已交回执待验收 | Receipt awaiting acceptance | 已交结果，等待舰长核对；不拿「待验收」代替「通过」 |
| 已完成 | Done | |
| 已答 | Answered | 题目已经作答 |
| 书记日报 | Secretary’s daily report | 书记提交的汇总 |
| 今天做成的 | Done today | 日报的完成区 |
| 在飞的 | In flight | 日报的进行中区 |
| 明天先做 | First tomorrow | 日报的下一步 |

回执首行的机器判定词 `PASS`、`FAIL`、`BLOCKED` 原样保留。
The machine verdicts `PASS`, `FAIL` and `BLOCKED` on a receipt's first line stay as they are.

### 会话、界面和投递 · Sessions, interface and delivery

| 中文 | English | 备注 / Note |
|---|---|---|
| 会话 | session | 程序里实际运行或可续接的一段工作 |
| 会话记录 | session record | 持久化的会话内容 |
| 对话 | Conversation | 查看成员原会话的标签 |
| 聊天室 | Chat Room | 负责人和指定成员的往来 |
| 全队群聊 | Fleet Room | 可点名成员的团队入口 |
| 舰队看板 | Fleet board | 显示工作状态与往来的看板 |
| 成员栏 | Member bar | 屏幕边缘的成员入口 |
| 左栏 | sidebar | 完整主窗口内的成员列表区域 |
| 信息栏 | Inspector | 成员页可展开的详情 |
| 灵动岛 | Dynamic Island | 屏幕顶部的提示与答题区 |
| 浮动输入框 | Floating composer | 能独立摆放的输入框 |
| 完整 | Full | 主窗口布局 |
| 极简 | Minimal | 桌面浮窗布局 |
| 移动模式 | Move Mode | 调整布局时使用 |
| 看终端 | View terminal | 在程序中看选定成员的终端 |
| 单独窗口 | Separate window | 另开窗口查看 |
| 导入舰队 | Import fleet | 导入已有助手会话 |
| 舰队文件夹 | fleet folder | 保存舰队数据的位置 |
| 工作目录 | working directory | 成员执行任务的目录 |
| 远程主机 | remote host | 经授权连接的另一台电脑 |
| 演示模式 | Demo Mode | 运行内置样例 |
| 在干活 | Working | 名册活动计数 |
| 闲着 | Idle | 当前没有工作中的轮次 |
| 等你确认 | Needs confirm | 终端在等待确认 |
| 看不出忙闲 | Can’t tell if busy | 读数不足 |
| 已退出 | Exited | 工作程序已退出 |
| 消息投递 | message delivery | 一句话从应用送往收件人的过程 |
| 投递回执 | delivery receipt | 记录一句话的投递结果，与任务回执分开 |
| 发送中 | Sending | 正在提交 |
| 已排队 | Queued | 消息还在等待接收，必要时注明队列位置；中文统一「已排队」 |
| 已进对方排队 | In the recipient’s queue | 目标程序已经接入队列 |
| 已送到会话 | Delivered to the session | 已取得相应通道的送达证据；跨机时保留「到对方电脑」与「对方接走」的区别 |
| 送达未确认 | Delivery unconfirmed | 结果不明，先查记录 |
| 发送失败 | Delivery failed | 已明确失败 |
| 撤回 | Withdraw | 取回支持撤回且未被接走的消息 |
| 重送 | Retry | 在事项中重试没有成功的目标 |
| 不用答了 | Dismiss | 收起问题 |
| 我要补充 | Add a note | 给提问人另发补充内容 |

### 交接、座位与计量 · Handoff, seats and usage

| 中文 | English | 备注 / Note |
|---|---|---|
| 自动交接 | Auto handoff | 成员的交接开关 |
| 交接卡 | handoff card | 旧会话写、新会话读的接续材料 |
| 上下文管家 | context steward | 负责监测水位和推进交接的程序 |
| 上下文窗口 | context window | 模型能使用的上下文容量 |
| 交接线 | Handoff line | 达到后触发交接的条件；介绍程序时用 context steward，操作交接线时用 Handoff line |
| 全队交接线 | Fleet handoff line | 适用成员跟随的团队设置 |
| 续接 | resume | 重新打开原会话 |
| 座位 | seat | 成员使用的账号位置，不等于成员数或授权人数 |
| 切座 | switch seats | 换账号后续接原会话 |
| 主号 | Main | 切座面板中的第一个座位 |
| 第二号 | Seat 2 | 切座面板中的第二个座位；实际账号行保留原显示名 |
| 顶班 | substitution | 另一程序临时接手原座上的工作 |
| 模型 | model | 助手选用的模型 |
| 推理强度 | reasoning effort | 支持此选项时的推理档位 |
| 额度 | quota | 账号在指定时间窗内的限额 |
| 额度条 | Quota bars | 界面显示已用百分比 |
| 额度告警 | Quota alert | 达到提醒档位 |
| 重置 | Resets | 额度窗口重新计算的时间提示 |
| 词元 | token | 文本用量单位 |
| 词元用量 | token usage | 一段时间内消耗的词元 |
| 词元速率 | Token rate | 过去一分钟的用量 |
| 今日词元 | Tokens today | 当日累计 |
| 本轮词元 | Tokens this turn | 当前轮次的用量 |
| 额度与用量 | Quota and usage | 顶栏展开面板名 |

## 五、旧写法对照 · Old forms (proofreading only)

只供校对。遇到左栏写法时改成右栏，引用旧版原文、命令和代码时除外。
For proofreading only. Replace the left column with the right one, except in quotes from older text, commands and code.

| 旧写法 / Old form | 现在写 / Use now |
|---|---|
| Multi-Agent-Commander（项目名） | Starfix |
| Fleet（当作应用名） | Starfix；fleet 只表示舰队，实际菜单名 Fleet 和原文件名保留 |
| 指挥官 / You (owner) | 负责人 / Owner |
| Captain（「总舰长」） | captain；讲默认收件人时写 primary captain |
| Crew（指一位成员） | crew member；示例昵称 Crew A 可以保留 |
| 待办事项 / tasks（指跟进条目） | 事项 / matter |
| waiting on a decision（指「卡住」） | Blocked；确实在等负责人决定才写 Waiting on the Owner |
| Needs you | Decide |
| Secretary report | Secretary’s daily report |
| member drawer / top island | Member bar / Dynamic Island |
| Handoff steward / handoff threshold | context steward / Handoff line |
| Claude primary / Claude second（讲座位时） | Main / Seat 2 |
| 排队中 | 已排队 |
| 已送达（指送到会话） | 已送到会话 / Delivered to the session |
| Claude（指 Claude Code）、opencode、cursor-agent（面向读者时） | Claude Code、OpenCode、Cursor |
