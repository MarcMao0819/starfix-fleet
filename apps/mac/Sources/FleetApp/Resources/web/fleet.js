'use strict';

(function () {
  const SVG_NS = 'http://www.w3.org/2000/svg';

  const EN_TERMS = {
    "主号": "Main",
    "2 号": "Seat 2",
    "待核实": "Unverified",
    "需要先核实会话绑定，可迁入 tmux": "Verify the session binding or move the session into tmux.",
    "这个会话不支持切座": "This session does not support seat switching.",
    "当前看板只允许查看": "This board is read-only.",
    "看板未提供切座信息": "This board does not provide seat-switching details.",
    "暂时无法切座": "Seat switching is currently unavailable.",
    "先停下监听或等后台任务结束，再重试": "Stop the listener or wait for the background task to finish, then retry.",
    "原会话挂着定时任务，请先记下并删掉，换完再重建": "Note the scheduled tasks and remove them before switching seats. Recreate them afterward.",
    "输入框里有没发的草稿，先发送或保存": "Send or save the unsent draft first.",
    "读不准它是否空闲，请先看终端": "Check the terminal to see whether the session is idle.",
    "另一个切座操作还在进行": "Another seat switch is still in progress.",
    "请先在终端查看前台会话，再重试": "Check the foreground session in the terminal before retrying.",
    "清单里没有这个人，请刷新或补登记": "Refresh the roster or register this member.",
    "暂不支持，先迁入 tmux": "Not supported yet. Move into tmux first.",
    "只有 Claude 成员可以切座": "Only Claude members can switch seats.",
    "2 号暂不可用": "Seat 2 is unavailable.",
    "会话绑定已变，请重新核实": "The session binding changed. Verify it again.",
    "目标座启动失败": "The target seat could not start.",
    "未能核实目标座": "The target seat could not be verified.",
    "未能恢复原座": "The original seat could not be restored.",
    "切座成功": "Switched",
    "已在目标座": "Already on target",
    "已跳过": "Skipped",
    "未找到成员": "Member not found",
    "不支持切座": "Switching unsupported",
    "上下文超过上限，保留原座": "Context limit exceeded. Original seat retained.",
    "切座失败": "Switch failed",
    "已退回原座": "Original seat restored",
    "请求无效，请刷新名单后重新选择": "Invalid request. Refresh the roster and select members again.",
    "一次选的人太多，请分批提交": "Too many members selected. Submit a smaller batch.",
    "只允许在本机管理看板切座": "Use the local management board to switch seats.",
    "请求编号冲突，请重新选择成员再提交": "Request ID conflict. Select members again before submitting.",
    "请核实当前座位后再决定是否重试": "Verify each current seat before deciding whether to retry.",
    "排队中": "Queued",
    "正在切座": "Switching",
    "待核实 {n}": "Unverified {n}",
    "状态待核实": "Status unverified",
    "正在用原请求编号核实进度": "Checking progress with the original request ID…",
    "迁入 tmux": "Move into tmux",
    "目标座位": "Target seat",
    "确认切座": "Confirm seat switch",
    "会等它空闲后退出再用原会话续上": "Each session will wait until idle, exit, then resume the original conversation.",
    "成功 {ok} · 已在目标座 {already} · 跳过 {skipped} · 失败 {failed}": "Switched {ok} · Already on target {already} · Skipped {skipped} · Failed {failed}",
    "检查是否需要重挂定时或监听": "Check whether scheduled tasks or listeners need to be restarted.",
    "切到 2 号": "Switch to Seat 2",
    "切到主号": "Switch to Main",
    "切座": "Switch seat",
    "Claude 成员座位": "Claude member seats",
    "切换所选成员": "Switch selected members",
    "{n} 位直属成员": "{n} direct reports",
    "1 位直属成员": "1 direct report",
    "1 条": "1 entry",
    "1 行": "1 line",
    "上级总舰长": "Parent captain",
    "角色": "Role",
    "请选择上级总舰长": "Choose a captain",
    "请先创建一位总舰长，再为其添加副舰长。": "Create a captain before adding a deputy.",
    "新建副舰长": "New deputy",
    "副舰长负责什么工作": "What should the deputy work on?",
    "请创建副舰长，上级键为 {key}。职责：{brief}": "Please create a deputy reporting to captain {key}. Responsibilities: {brief}",
    "副舰长": "Deputy",
    "总舰长": "Captain",
    "未归属": "Unassigned",
    "名册写的是 {roster}，实际在跑 {live}": "Roster says {roster}, actually running {live}",
    "名册写的模型是 {roster}，实际在跑 {live}": "Roster model is {roster}, actually running {live}",
    "模型未知": "Model unknown",
    "分层规矩": "Member rules",
    "通用薄层": "Common rules",
    "专属说明": "Member guide",
    "私有战例": "Private case log",
    "公共战例": "Shared case log",
    "没有": "None",
    "{n} 行": "{n} lines",
    "{n} 条": "{n} entries",
    "超过 200 行，建议把细节下沉到战例集": "Over 200 lines — move details into the case log",
    "提报书记审核": "Submit for review",
    "确认提报": "Confirm submission",
    "将复制到 {path}": "A copy will be placed in {path}",
    "给书记的消息": "Message to the secretary",
    "<候选路径>": "<candidate path>",
    "【战例提报】{name}（{key}）提报《{file}》，候选在 {path}，请审核；通过请归入公共战例集 INDEX。": "[Case submission] {name} ({key}) submitted “{file}”. The candidate is at {path}. Please review it and add it to the shared case log INDEX if approved.",
    "已复制候选战例，审核消息已送达书记。": "Candidate copied. The secretary received the review request.",
    "已复制候选战例，审核消息已排队。": "Candidate copied. The review request is queued.",
    "已复制候选战例，尚未设置书记。": "Candidate copied. No secretary is assigned.",
    "已复制候选战例，通知书记失败。": "Candidate copied. Delivery to the secretary failed.",
    "战例无效或已移走，请重新打开规矩面板。": "Invalid or missing case. Reopen the rules panel to refresh.",
    "未能确认提报结果，请先核对候选目录。": "Submission unconfirmed. Check the candidate folder before retrying.",
    "正在读取规矩…": "Loading rules…",
    "暂时读不到分层规矩。": "Member rules are currently unavailable.",
    "有更新，待书记核": "Updated · awaiting secretary review",
    "显示的是 {time} 放行时的内容": "Showing the excerpt released at {time}",
    "显示的是上次放行时的内容，旧记录未记时刻": "Showing the last released excerpt (time unrecorded)",
    "另有 {n} 件质量和注册类的事不在这里显示，见书记的飞书日结": "For {n} other quality and registration matters, see the secretary’s daily Feishu report.",
    "另有 1 件质量和注册类的事不在这里显示，见书记的飞书日结": "For 1 other quality and registration matter, see the secretary’s daily Feishu report.",
    "那台电脑还没允许这台电脑发话，到那台上点允许": "Allow messages from this computer on the remote host.",
    "那台电脑还没打开发话": "Messaging is turned off on the remote host.",
    "这把钥匙只能看，不能发话": "This key provides read-only access.",
    "这台电脑的旧凭据已经作废": "The credentials for this computer have expired.",
    "称呼里有不能用的字符": "The name contains an unsupported character.",
    "没有要发的话": "Enter a message.",
    "这句话太长（超过 4000 字节），未发送": "The message exceeds 4,000 bytes.",
    "这句话里有不能发的控制符，未发送": "The message contains unsupported control characters.",
    "收件人无效，未发送": "The recipient is invalid.",
    "编号重复": "More than one peer has this ID.",
    "称呼不唯一": "More than one peer has this name.",
    "没有这台同事": "This peer was not found.",
    "正文读不了": "The message could not be read.",
    "正文不是 UTF-8": "The message is not UTF-8.",
    "没有舰队目录": "The fleet directory is missing.",
    "只接受给某位成员发一句话": "Choose one recipient for each message.",
    "发话缺了该有的字段": "Required message information is missing.",
    "这句话里有不能发的控制符": "The message contains unsupported control characters.",
    "这句话太长": "The message is too long.",
    "钥匙对不上": "The key does not match.",
    "要写明发给谁、发什么": "Choose a recipient and enter a message.",
    "这个请求号已经用过": "This request has already been used.",
    "清单里没有这个人": "This member is not on the roster.",
    "切到终端": "Focus terminal",
    "这是云端对话，内容会发到厂商的云上": "This message will be sent to the provider’s cloud",
    "确认发送": "Confirm send",
    "发送给「{name}」。附件留在本机。": "Recipient: {name}. Attachments stay on this Mac.",
    "只读 · 请到 Cursor 桌面版回复": "Read-only · Reply in Cursor desktop",
    "看不出本地还是云端": "Location unknown",
    "本地": "Local",
    "云端": "Cloud",
    "单独窗口": "Separate window",
    "更多终端操作": "More terminal actions",
    "更多设置": "More settings",
    "工作文件夹：": "Work folder: ",
    "未设置": "Not set",
    "正在保存…": "Saving…",
    "Gemini 自己能不能读写这个文件夹，要在 Gemini 设置里连接这个文件夹（或它的上层文件夹）": "Whether Gemini can read or write this folder depends on connecting this folder (or a parent folder) in Gemini’s settings.",
    "没改成，再试一次": "Could not change it. Try again.",
    "工作目录不存在，请重新选择文件夹": "Folder not found. Choose it again.",
    "来源详情": "Source details",
    "事项": "Matters",
    "导入事项": "Import matters",
    "提问人待核对": "Unidentified sender",
    "展开详情": "Show details",
    "已答：": "Answered: ",
    "已记书记文件": "Filed with the secretary",
    "书记文件写入失败": "Secretary file could not be updated",
    "正在写书记文件": "Updating secretary file",
    "书记文件写入未确认": "Secretary filing unconfirmed",
    "已送到": "Delivered",
    "已排队": "Queued",
    "没送到": "Not delivered.",
    "送达未确认": "Delivery unconfirmed",
    "发送中": "Sending",
    "收件人待核对": "Unidentified recipient",
    "上次已送到的答案：": "Previously delivered answer: ",
    "重送": "Retry",
    "改答案": "Edit answer",
    "自己写一句": "Write an answer",
    "写下你的答案": "Your answer",
    "发送答案": "Send answer",
    "到期": "due",
    "下一步": "Next step",
    "在跟": "Active",
    "等人": "Waiting",
    "过期": "Overdue",
    "其他事项": "Other matters",
    "没有卡住、等人或过期的事": "No blocked, waiting or overdue matters",
    "终端里问的": "Asked in the terminal",
    "暂时没有等你定的题": "No decisions needed",
    "要你知道": "Updates",
    "提醒已看完": "All updates reviewed",
    "手上的事": "Current matters",
    "各线手上的事": "Work by team",
    "正在读取事项…": "Loading matters…",
    "正在保存答复": "Saving answer",
    "书记（待绑定）": "Secretary (unassigned)",
    "提问人（待绑定）": "Asker (unassigned)",
    "远程主机": "Remote hosts",
    "编辑": "Edit",
    "离线：现在连不上这个地址": "Offline: cannot reach this address",
    "全队群聊": "Fleet Room",
    "{n} 位成员": "{n} members",
    "输入 @ 指定成员，默认发给 {name}": "Type @ to route to a member · default: {name}",
    "输入 @ 指定成员发话": "Type @ to mention a member…",
    "将投递给": "Deliver to",
    "有重名，请从 @ 选单里点选": "matches more than one member. Pick one from the @ menu.",
    "添加远程主机…": "Add remote host…",
    "本机": "This Mac",
    "发话": "Send",
    "最近的远程发话": "Recent remote messages",
    "断开": "Disconnect",
    "连接": "Connect",
    "移除": "Remove",
    "连接中…": "Connecting…",
    "这台机会把话一律转给对方书记": "This machine forwards every message to its secretary.",
    "主机尚无已登记成员": "No registered members on this host",
    "忙": "Busy",
    "空闲": "Idle",
    "状态未知": "Unknown status",
    "用户": "User",
    "助手": "Assistant",
    "正在读取…": "Loading…",
    "正在询问那台电脑允不允许发话…": "Checking whether this Mac can send messages…",
    "那台电脑还没允许这台 Mac 发话，到那台上点允许": "Allow messages from this Mac on the remote computer.",
    "对方正在确认，没发": "Not sent. The recipient is confirming an action.",
    "看不出对方现在的状态，没发": "Not sent. Recipient status is unknown.",
    "没送到，对方正忙": "Not delivered. The recipient is busy.",
    "这种终端接不了，换 WezTerm 或 WSL": "Use WezTerm or WSL for this terminal.",
    "会话尚无可显示的消息": "No messages yet",
    "这位成员已离开主机清单": "This member has left the remote roster",
    "取消": "Cancel",
    "知道了": "Got it",

    'Starfix': 'Starfix',
    '舰队客户端': 'Starfix',
    '负责人': 'Owner', '拍板的人': 'Decision maker',
    '书记': 'Secretary',
    '舰长': 'captain', '主舰长': 'captain',
    '舰员甲': 'Crew A', '舰员乙': 'Crew B', '舰员丙': 'Crew C',
    '舰员丁': 'Crew D', '舰员戊': 'Crew E', '舰员己': 'Crew F',
    '舰员庚': 'Crew G', '舰员辛': 'Crew H', '舰员壬': 'Crew I',
    '待开工': 'Pending', '施工中': 'In progress',
    '闲着': 'Idle', '看不出忙闲': 'Can’t tell if busy', '已退出': 'Exited', '等你确认': 'Needs confirm', '等验收': 'To accept',
    '发话受阻': "Can't send",
    'Starfix 没有辅助功能权限，Gemini 后台发话用不了': "Starfix has no Accessibility permission, so Gemini background sending won't work",
    'Gemini 窗口被隐藏或不在当前桌面': 'The Gemini window is hidden or not on the current desktop',
    '靠屏幕猜的，像在干活': 'Guessed from the screen, looks busy',
    '靠屏幕猜的，像闲着': 'Guessed from the screen, looks idle',
    '已交回执待验收': 'Receipt awaiting acceptance',
    '卡住': 'Blocked', '已完成': 'Done',
    '等负责人定': 'Waiting on the Owner', '没有待定问题': 'Nothing waiting on the Owner',
    '通过': 'pass', '失败': 'fail', '受阻': 'blocked',
    '任务书': 'task book', '回执': 'receipt', '验收通过': 'acceptance',
    '已验收': 'accepted', '问题': 'question', '已答': 'answered', '对话': 'message',
    '答复暂时落不了库': 'Inbox helper not running; replies wait in inbox',
    '已答，等落库': 'Answered, waiting to apply',
    '打开终端': 'Terminal', '发送': 'Send', '关闭': 'Close',
    '确认': 'Confirm', '再想想': 'Back', '推荐': 'Recommended',
    '按此办': 'Proceed as proposed', '先不管': 'Hold for now',
    '其他…': 'Other…', '自定义答复': 'Custom reply', '提交': 'Submit',
    '没有往来记录': 'No exchanges yet',
    '尚未登记终端成员': 'No terminal members registered',
    '还没有舰员。舰长自己起了舰员，会登记到这里。': 'No crew yet. Crew this captain starts will show up here.',
    '有新消息': 'New message',
    '超过 15 秒没取到新数据，这是上一份': 'No fresh data for 15 s. This is the last copy.',
    '给舰长发话（回车发送，Shift+回车换行）': 'Message the captain (Enter to send, Shift+Enter for newline)',
    '给这个人发话（回车发送，Shift+回车换行）': 'Message this person (Enter to send, Shift+Enter for a new line)',
    '看终端': 'View terminal', '不用答了': 'Dismiss',
    '信息栏': 'Inspector', '展开信息栏': 'Show inspector', '收起信息栏': 'Hide inspector', '模型与交接': 'Model & handoff',
    '它在终端里等你按键': 'It is waiting for a key in the terminal',
    'Codex 桌面版': 'Codex Desktop', 'Gemini 桌面版': 'Gemini Desktop', '这轮做完再给他': 'Send after this turn finishes',
    '已送到会话': 'Delivered to the session', '送不进': 'Could not send',
    '已排队，这轮做完再给他': 'Queued for after the current turn',
    '这家不支持插话，做完这一步才看到': 'This program cannot interrupt a turn. It will see the message when the turn finishes.',
    '对方已经退出（会话不在了）': 'They have exited. The session is gone.',
    '清单里的窗口号对不上，找不到会话': 'The listed window id does not match an open session.',
    '对方这一轮还没跑完，跑完才读得到': 'This turn is still running. It can be read when the turn finishes.',
    '排队中': 'Queued',
    '重发': 'Send again',
    '对方正忙，等它空下来自动送': 'Recipient is busy; will send when free',
    '这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回': 'Still queued on this computer. It has not reached their window yet; it will be sent automatically when they are free, or you can withdraw it.',
    '已进对方排队': 'In the recipient’s queue',
    '没送到，点重发': 'Not delivered. Tap to resend.',
    '没送到，已重发': 'Not delivered. Resent.',
    '没送到，排队失败': 'Not delivered. Could not queue the message.',
    '已不在排队，没核到送达': 'No longer queued, and delivery was not confirmed',
    '发送中…': 'Sending…', '已送达': 'Delivered',
    '排队': 'Queued',
    '已写入': 'Typed in',
    '已写入（读屏）': 'Typed in (screen check)',
    '已送达（读屏）': 'Delivered (screen check)',
    '排队（读屏）': 'Queued (screen check)',
    '排队 这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送': 'Queued. Still queued on this computer. It has not reached their window yet. It will be sent automatically when they are free.',
    '排队（读屏） 这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送': 'Queued (screen check). Still queued on this computer. It has not reached their window yet. It will be sent automatically when they are free.',
    '排队 这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回': 'Queued. Still queued on this computer. It has not reached their window yet; it will be sent automatically when they are free, or you can withdraw it.',
    '排队（读屏） 这句话还在你这台电脑上排着，没打进对方窗口；对方一空下来会自动送，也可以撤回': 'Queued (screen check). Still queued on this computer. It has not reached their window yet; it will be sent automatically when they are free, or you can withdraw it.',
    '排队 已排队，对方这一步做完就看到': 'Queued. They will see this after their current step.',
    '排队（读屏） 已排队，对方这一步做完就看到': 'Queued (screen check). They will see this after their current step.',
    '未确认，请先查看对话再重发': 'Unconfirmed. Check the conversation before resending.',
    '未确认（读屏），请先查看对话再重发': 'Unconfirmed (screen check). Check the conversation before resending.',
    '重发': 'Resend', '不要了': 'Dismiss',
    '话没送到，再发一次。': 'Send the message again if it did not arrive.',
    '已在对方那边撤掉，或不需要这句话了。': 'Mark it withdrawn if you removed it there or no longer need it.',
    '投递状态已变化：': 'Delivery status changed: ',
    '演示模式只读，不能更改投递状态。': 'Demo mode is read-only. Delivery status cannot be changed.',
    '没有本机管理权限。': 'Local management permission is required.',
    '请在起看板的那个窗口操作。': 'Use the window that started the board.',
    '找不到这位成员的投递记录。': 'Delivery not found for this recipient.',
    '投递号或成员不正确。': 'Invalid delivery ID or recipient.',
    '看板正忙，请稍后再点。': 'The board is busy. Try again shortly.',
    '未能确认结果，请刷新看板。': 'Could not confirm the result. Refresh the board.',
    '收件人、通道或草稿已变，话没发出去，请核对后再发': 'Recipient, channel or draft changed. Check before sending again.',
    '草稿的发送通道已变，话没发出去，请切回原通道或编辑后再发': 'Channel changed. Switch back or edit the draft before sending.',
    '已撤回，没发出去': 'Withdrawn, not sent',
    '拖进输入框，撤回来改': 'Drag into the composer to withdraw and edit',
    '已经送到，撤不回了': 'Already delivered. It cannot be withdrawn.',
    '只有还在排队的话能撤回': 'Only a queued message can be withdrawn',
    '这种桌面版的排队撤不回': 'This desktop app cannot withdraw a queued message',
    'Codex 只能撤回最后排进去的那条，先撤后面的': 'Codex can withdraw only its newest queued message. Withdraw the later ones first.',
    '这家的排队撤不回': 'This program cannot withdraw a queued message',
    '这条撤不回': 'This message cannot be withdrawn',
    '没撤回来，还在排队': 'Not withdrawn. It is still queued.',
    '等了半分钟没有回音，这句可能还在排队': 'No answer after 30 seconds. The message may still be queued.',
    '撤回超时，请稍后再试': 'Withdraw timed out. Try again shortly.',
    '撤回结果未知': 'Withdraw outcome unknown',
    '撤回结果未知，请先查看对方对话': 'Withdraw outcome unknown. Check their conversation first.',
    '投递超时，请检查终端是否卡住': 'Delivery timed out. Check whether the terminal is stuck.',
    '这句不是从这里发的，谁发的谁追回': 'This message was not sent from here. Whoever sent it can withdraw it.',
    '对方正忙，已等 {n} 分钟': 'Recipient is busy; waited {n} min', '在对方队列 {n} 分钟': 'In the recipient’s queue for {n} min',
    '还没发到对方，本机排着，可撤回': 'Waiting on this device. You can withdraw it before it is sent.',
    '刚排上': 'Just queued', '排队 {n} 分钟': 'queued {n} min',
    '在对方输入框排队，可撤回': 'Queued in their composer. You can withdraw it.', '撤回': 'Withdraw',
    '排队里有别人打的话，这句先不撤': 'Someone else typed a message into the queue. This one was left alone.',
    '对方没收到这句': 'They did not receive this message.',
    '对方输入框里有字，没敢动': 'Their input has text. Nothing was changed.',
    '对方输入框里有字，或者正在确认、选择，没敢动': 'Their input has text, or a confirmation or menu is open. Nothing was changed.',
    '对方那里排着话，但屏上认不出这句还在不在里面，没敢动': 'Messages are queued there, but this one could not be found on screen. Nothing was changed.',
    '排队里还有不是从这边发的话，分不清哪句是哪句；已原样放回排队（并成了一条）': 'The queue also has messages that were not sent from here, so they could not be told apart. They were put back as they were, merged into one.',
    '取回后没能放回排队，请到对方终端里看一眼输入框': 'It was taken back but could not be returned to the queue. Check their input.',
    '取回后没能清空对方的输入框': 'Their input could not be cleared after the recall.',
    '取回后没能清空对方的输入框，请到对方终端里看一眼': 'Their input could not be cleared after the recall. Check their terminal.',
    '后面还有同文投递，先撤后面的': 'The same message is queued again later. Withdraw the later one first.',
    '认不出这个版本的 Codex 取回排队用哪个键，没敢动': "This Codex version's recall key could not be recognized. Nothing was changed.",
    '按了取回键没反应，这句还在排队': 'The recall key did nothing. This message is still queued.',
    '取回的不是这句，已原样放回排队': 'A different message was recalled. It was put back as it was.',
    '没有这个投递号的排队记录': 'No queued delivery with this id.',
    '这句已经撤回过了': 'This message was already withdrawn.',
    '连不上 iTerm2': 'Could not reach iTerm2.',
    '这句话现在不能撤回': 'This message cannot be withdrawn right now.',
    '对方窗口正有别的投递在进行，稍后再试': 'Another delivery is in progress in their window. Try again shortly.',
    '连不上 Codex 桌面版，或者这个版本不支持撤回排队': 'Codex Desktop could not be reached, or this version cannot withdraw a queued message.',
    '撤回未确认，请稍后再试': 'The withdraw was not confirmed. Try again shortly.',
    '正在确认投递结果': 'Checking the delivery result.',
    '找不到对方的 iTerm 会话': 'Their iTerm session could not be found.',
    '这句不是这次打开后从这里发的，撤不了': 'This message was not sent from here during this session. It cannot be withdrawn.',
    '马上插话': 'Send now',
    '确认插话': 'Confirm send now',
    '会打断对方正在写的这段，并把排队的几条一起送出': 'This interrupts the response being written and sends all queued messages together.',
    '正在插话…': 'Requesting send now…',
    '该窗口已执行插话，请查看当前对话': 'Send now was requested for this terminal. Check the conversation.',
    '已发出插话快捷键': 'Sent the send-now shortcut.',
    '队列或窗口已变化，未插话': 'The queue or terminal changed. Nothing was interrupted.',
    '未确认插话结果，请查看对话': 'Send-now could not be confirmed. Check the conversation.',
    '已排队，对方这一步做完就看到': 'Queued. They will see this after their current step.',
    '看不出对方现在的状态，没敢发': 'Could not determine their current state. Nothing was sent.',
    '对方正在确认或选择，未发送': 'They have a confirmation or menu open. Nothing was sent.',
    '没送到，对方框里有没发出的字': 'Not delivered. There is unsent text in their input box.',
    '对方不认这个斜杠命令，没发出去': 'They do not recognize this slash command. It was not sent.',
    '没送到，对方正忙，可以再点一次发送': 'Not delivered. They are busy. Send again.',
    '读不到 iTerm，干活状态可能不准': 'iTerm unavailable. Status may be inaccurate.',
    '状态提示': 'Status',
    '请打开 iTerm，再到「系统设置 → 隐私与安全性 → 自动化」允许 Starfix 控制 iTerm。如果弹出授权询问，请点允许。': 'Open iTerm, then allow Starfix to control iTerm in System Settings → Privacy & Security → Automation. If asked for permission, choose Allow.',
    '移动': 'Move',
    '退出移动': 'Done moving',
    '开启移动模式，拖动各模块调整位置': 'Enter move mode to drag and arrange modules',
    '正在移动模式，点击退出并锁住位置': 'Move mode is on. Click to exit and lock positions',
    '对方框里有折叠的粘贴内容，无法确认是谁留下的，已保留原样': 'Their input contains a folded paste. Its owner could not be verified, so it was left in place.',
    '没送到，无法在对方输入框里核对完整原文': 'Not sent. The full message could not be verified in their input.',
    '没送到，正文超过本机终端可接收的长度，请分段发送': 'Not sent. The message exceeds the local terminal limit. Send it in parts.',
    '暂未确认送达，请先查看对话再重发': 'Delivery is unconfirmed. Check the conversation before resending.',
    '未确认': 'Unconfirmed', '发送失败': 'Delivery failed',
    '查看原文': 'View text', '路径': 'Path', '没有原文内容': 'No document text', '正在写…': 'typing…',
    '舰队': 'Fleet', '主': 'Lead',
    '书记日报': 'Secretary report', '题等你定': 'to decide', '在干活': 'Working',
    '等你定': 'Decide', '今天做成的': 'Done today', '在飞的': 'In flight', '明天先做': 'First tomorrow',
    '往期': 'Earlier', '今天': 'Today', '再点一次确定': 'Click again to send',
    '已发给书记': 'Sent to the secretary', '还没认书记': 'No secretary yet',
    '回书记一句（发到书记的会话里）': 'Reply to the secretary (goes to their chat)',
    '新建舰长': 'New captain', '导入舰队': 'Import fleet',
    '要开一位做什么的舰长': 'What should the new captain do?',
    '让书记开': 'Ask the secretary',
    '我自己直接建': 'Create one myself',
    '还没认书记，先认一位就能交给书记开': 'Name a secretary so they can open captains for you',
    '已交给书记，开好会自己出现在左栏': 'Sent to the secretary. The new captain will appear in the sidebar.',
    '清单里在干活 {count} 位': '{count} working on the roster',
    '· 另有 {count} 位看不出': '· {count} unknown',
    '· 另有 {count} 位已退出': '· {count} exited',
    '已退出的成员：{names}。': 'Exited: {names}.',
    '看不出忙闲的成员：{names}。': 'Activity unknown for {names}.',
    '{names}等 {count} 位': '{names} and others ({count} total)',
    '只算登记在清单里的。书记看板那个数算的是这台电脑上 90 秒内有动静的会话，所以常常更多。': 'Only registered members count here. The secretary’s dashboard counts sessions on this computer that were active in the last 90 seconds, so that number is often higher.',
    '上传文件': 'Upload a file', '上传图片': 'Upload an image',
    '回车发送 · Shift+回车换行': 'Enter to send · Shift+Enter for a new line',
    '给舰长发话': 'Message the captain', '给这个人发话': 'Message this person',
    '有没发出的话': 'Unsent draft',
    '请先切到具体成员再拖入文件': 'Switch to a person before dropping files',
    '图片还在存，存好再发': 'Still saving the image — send once it finishes',
    '全队状态': 'Fleet status',
    '书记每晚写好投进来，这里只负责显示': 'The secretary files this each evening. This page only shows it.',
    '书记还没投日报。书记每晚投一份，投了这里就有。': 'No report yet. The secretary files one each evening, and it shows up here.',
    '没有更早的日报': 'No earlier reports',
    '已发到书记那里': 'Sent to the secretary',
    '给舰长发一句话，往来会记在这里。': 'Send the captain a message. The exchange will show up here.',
    '拖动调整左栏宽度，双击恢复': 'Drag to resize the sidebar. Double-click to reset.',
    '额度与用量': 'Quota and usage',
    'Cursor 桌面版只读，不能发话': 'Cursor Desktop is read-only and cannot receive messages',
    '提题人的会话已关闭': 'The asker’s session is closed',
    '无法在可发话的成员清单中确认提题人': 'Could not verify the asker on the roster',
    '当前没有待答题目': 'No pending questions',
    '正在答复…': 'Sending reply…',
    '正在关闭题目': 'Closing question',
    '正在关闭题目…': 'Closing question…',
    '未能送出，请重试': 'Could not send. Try again.',
    '未找到直属舰长，答复仅保存在 Fleet': 'No registered lead found. Answer saved in Fleet only.',
    '没答上，请再试': 'Could not save the answer. Please try again.',
    '没关上，请再试': 'Could not close this question. Please try again.',
    '负责人关掉了': 'Closed by owner',
    '已取消答复': 'Reply cancelled',
    '题目已更新': 'Question updated',
    '答复已更新，请刷新事项': 'This answer has changed. Refresh matters and try again.',
    '答案未重新发送，请核对当前记录': 'Answer was not resent. Check the saved record.',
    '投递回执未能保存，请先核对收件会话': 'Delivery receipt could not be saved. Check the chat first.',
    '提醒未能保存，请再试一次': 'Reminder could not be saved. Try again.',
    '已答复': 'Answered',
    '未确认送达': 'Delivery unconfirmed',
    '题目已关闭': 'This question is already closed',
    '取消补充': 'Cancel note',
    '另有 {count} 位看不出忙闲': '{count} unknown',
    '当前没有在干活的成员': 'No members are working right now',
  };

  // 成员卡按钮和菜单共用这张表，将禁用顶班操作的原因码映射为提示文字。
  const SWAP_REASONS = {
    agy_quota: ['agy 的额度也快用完了，等它恢复再换', 'agy is low on quota too. Try again after it recovers.'],
    agy_unavailable: ['agy 现在用不了，稍后再试', 'agy is not available right now. Try again later.'],
    untrusted_dir: ['请先在 agy 里信任这个成员的工作目录', "Trust this member's working folder in agy first."],
    locked: ['这个成员正在换座或顶班，等它做完再换', 'A seat switch or swap is already running for this member. Wait for it to finish.'],
    handoff_running: ['交接管家正在给这个成员交接，交接完再换', 'The handoff steward is handing this member off. Try again after it finishes.'],
    not_claude: ['只有 Claude 成员能换顶班', 'Only Claude members can swap to agy.'],
    secretary: ['书记不换顶班', 'The secretary is never swapped.'],
    // 这些原因码禁用按钮并显示说明。
    binding_required: ['这个成员还没绑定会话，换不了；可先迁入 tmux', "This member has no bound session yet, so it cannot be swapped. Move it into tmux first."],
    read_only: ['当前看板只能查看，换顶班只能在本机看板上做', 'This board is view-only. Swapping works only on the local board.'],
  };
  const SWAP_UNAVAILABLE = ['暂时不能换顶班', 'Swapping is not available right now'];

  // 认识的码走码表；不认识的码中文用后端原话（没给就用通用句），英文一律用通用句，不露中文。
  function swapReason(swap, lang) {
    const en = lang === 'en' ? 1 : 0;
    const code = swap && typeof swap.reason_code === 'string' ? swap.reason_code : '';
    if (Object.prototype.hasOwnProperty.call(SWAP_REASONS, code)) return SWAP_REASONS[code][en];
    const raw = swap && typeof swap.reason === 'string' ? swap.reason.trim() : '';
    return !en && raw ? raw : SWAP_UNAVAILABLE[en];
  }

  // 撤回原因有两句是拼出来的，整句对不上词典：后面还排着几条，以及终端报错原文。
  function recallEnglish(zh) {
    const behind = /^Codex 只能撤回最后排进去的那条，这句后面还排着 (\d+) 条，先撤后面的$/.exec(zh);
    if (behind) {
      const n = Number(behind[1]);
      const queued = n === 1 ? '1 line is still queued after it' : `${n} lines are still queued after it`;
      const next = n === 1 ? 'Withdraw that one first.' : 'Withdraw those first.';
      return `Codex can withdraw only its newest queued message. ${queued}. ${next}`;
    }
    const down = /^连不上对方的终端：([\s\S]*)$/.exec(zh);
    if (down) return `Cannot reach their terminal: ${down[1]}`;
    return '';
  }

  function tr(zh, lang) {
    if (!zh) return '';
    if (lang === 'en') {
      if (zh === 'Owner') return 'Owner';
      return EN_TERMS[zh] || recallEnglish(zh) || zh;
    }
    return zh === 'Owner' ? '负责人' : zh;
  }

  function canonRole(raw) {
    const s = String(raw || '').trim();
    if (!s) return '';
    if (s === 'Owner' || s === '指挥官') return '负责人';
    if (s.toLowerCase() === 'captain' || s === '主窗' || s === '主窗口' || s === '主舰长') return '舰长';
    return s;
  }

  function conclusionHuman(code) {
    const map = { PASS: '通过', FAIL: '失败', BLOCKED: '受阻' };
    return map[String(code || '').toUpperCase()] || '';
  }

  function statusToState(status) {
    const map = { '施工中': 'working', '已交回执待验收': 'waiting', '卡住': 'blocked', '已完成': 'done', '等负责人定': 'asking' };
    return map[status] || 'idle';
  }

  function normalizeStatusHuman(raw) {
    const s = String(raw || '').trim();
    if (['施工中', '已交回执待验收', '卡住', '已完成', '等负责人定', '待开工'].includes(s)) return s;
    const low = s.toLowerCase();
    if (low === 'working') return '施工中';
    if (low === 'done') return '已完成';
    if (low === 'blocked') return '卡住';
    return '待开工';
  }

  function collectCrewTaskMap(board) {
    const map = new Map();
    for (const person of (board?.crew || [])) {
      const owner = canonRole(person?.role);
      if (person?.task_id) {
        map.set(person.task_id, { owner, status: person.status || '', conclusion: person.conclusion || '', title: person.task_title || '' });
      }
      for (const other of (person?.others || [])) {
        if (other?.id) {
          map.set(other.id, { owner, status: other.status || '', conclusion: other.conclusion || '', title: other.title || '' });
        }
      }
    }
    return map;
  }

  function diffBoards(prev, next) {
    if (!prev || !next) return [];
    const events = [];
    const seen = new Set();
    const emit = (ev) => {
      const key = `${ev.kind}:${ev.ref}:${ev.from}:${ev.to}`;
      if (!seen.has(key)) { seen.add(key); events.push(ev); }
    };

    const prevExMap = new Map();
    for (const ex of (prev.exchanges || [])) {
      if (ex?.id) prevExMap.set(ex.id, ex);
    }
    for (const ex of [...(next.exchanges || [])].reverse()) {
      if (!ex?.id) continue;
      const old = prevExMap.get(ex.id);
      const who = canonRole(ex.who) || '舰员';
      if (ex.kind === 'dispatch' && !old) {
        emit({ kind: 'task', from: '舰长', to: who, ref: ex.ref || '', label: `任务书 ${ex.ref || ''}`.trim(), text: ex.title || ex.detail || '' });
      } else if (ex.kind === 'receipt' && (!old || old.conclusion !== ex.conclusion)) {
        const c = conclusionHuman(ex.conclusion);
        emit({ kind: 'receipt', from: who, to: '舰长', ref: ex.ref || '', label: c ? `回执 ${ex.ref} · ${c}` : `回执 ${ex.ref || ''}`.trim(), text: ex.title || ex.preview || '' });
      } else if (ex.kind === 'acceptance' && !old) {
        emit({ kind: 'accept', from: '舰长', to: who, ref: ex.ref || '', label: `验收通过 ${ex.ref || ''}`.trim(), text: ex.detail || ex.title || '' });
      }
    }

    const prevTasks = collectCrewTaskMap(prev);
    const nextTasks = collectCrewTaskMap(next);
    for (const [tid, cur] of nextTasks.entries()) {
      const old = prevTasks.get(tid);
      const who = cur.owner || '舰员';
      if (!old) {
        emit({ kind: 'task', from: '舰长', to: who, ref: tid, label: `任务书 ${tid}`, text: cur.title || '' });
      } else {
        if (cur.conclusion && cur.conclusion !== old.conclusion) {
          const c = conclusionHuman(cur.conclusion);
          emit({ kind: 'receipt', from: who, to: '舰长', ref: tid, label: c ? `回执 ${tid} · ${c}` : `回执 ${tid}`, text: cur.title || '' });
        }
        if (cur.status === '已完成' && old.status !== '已完成') {
          emit({ kind: 'accept', from: '舰长', to: who, ref: tid, label: `验收通过 ${tid}`, text: cur.title || '' });
        }
      }
    }

    const prevQMap = new Map();
    for (const q of (prev.questions || [])) {
      if (q?.qid) prevQMap.set(q.qid, q);
    }
    for (const q of (next.questions || [])) {
      if (!q?.qid) continue;
      const old = prevQMap.get(q.qid);
      if (!old && (q.unanswered || !q.answer)) {
        emit({ kind: 'ask', from: q.source === 'terminal' ? q.who : '舰长', to: '负责人', ref: q.qid, label: `问题 ${q.qid}`, text: q.question || q.body || '' });
      } else if (q.answer && (!old || !old.answer || old.answer !== q.answer)) {
        emit({ kind: 'answer', from: '负责人', to: '舰长', ref: q.qid, label: `已答 ${q.qid} · ${q.answer}`, text: q.answer });
      }
    }

    const prevChatCounts = new Map();
    const chatSig = (c) => `${c.ts || ''}\0${c.from || ''}\0${c.to || ''}\0${c.text || ''}`;
    for (const c of (prev.chat || [])) {
      if (c) prevChatCounts.set(chatSig(c), (prevChatCounts.get(chatSig(c)) || 0) + 1);
    }
    for (const c of (next.chat || [])) {
      if (!c) continue;
      const sig = chatSig(c);
      const rem = prevChatCounts.get(sig) || 0;
      if (rem > 0) prevChatCounts.set(sig, rem - 1);
      else events.push({ kind: 'chat', from: canonRole(c.from || '负责人'), to: canonRole(c.to || '舰长'), ref: c.ts || '', label: '对话', text: c.text || '' });
    }
    return events;
  }

  function planPlayback(queue, max = 5) {
    if (!Array.isArray(queue) || queue.length === 0) return { play: [], jump: false };
    if (queue.length > max) return { play: [], jump: true };
    return { play: queue.slice(), jump: false };
  }

  function monoForName(name, isOwner, isCaptain, isSecretary) {
    if (isOwner) return '负';
    if (isSecretary) return '书';
    if (isCaptain) return '舰';
    const s = String(name || '').trim();
    if (!s) return '员';
    return s.startsWith('舰员') && s.length >= 3 ? s[2] : s[0];
  }

  const PRIORITY_STATUS = new Set(['等负责人定', '卡住', '已交回执待验收']);

  // 任务文件没话可说时看进程：闲着写「闲着」，判不出来写「看不出忙闲」。
  function restStatus(live) {
    if (live === 'idle') return '闲着';
    if (live === 'exited') return '已退出';
    return '看不出忙闲';
  }

  // 真有一张还没开工的任务书，才写「待开工」。
  function hasPendingTask(person) {
    return Boolean(person?.task_id) && normalizeStatusHuman(person.status) === '待开工';
  }

  // 任务文件里的「等负责人定 / 卡住 / 已交回执待验收」优先。没有这三样时，进程正在干活显示「施工中」。
  // `registered`：清单里登记过的会话才判得出忙闲；只在任务文件里出现的人照任务状态写。
  function shownStatus(person, live, registered, basis) {
    if (live === 'exited') return '已退出';
    const task = person ? normalizeStatusHuman(person.status) : '';
    if (PRIORITY_STATUS.has(task)) return task;
    if (basis === 'screen' && live === 'busy') return '靠屏幕猜的，像在干活';
    if (basis === 'screen' && live === 'idle') return '靠屏幕猜的，像闲着';
    if (live === 'busy') return '施工中';
    if (live === 'waiting') return '等你确认';
    if (task && task !== '待开工') return task;
    if (hasPendingTask(person) || (task && !registered)) return '待开工';
    return restStatus(live);
  }

  // 看板这一行的 live_hint。只有 trim 之后还有字的字符串算有提示；没字段、null、空串、全空白、数字、对象都当没有。
  function liveHintText(row) {
    const raw = row ? row.live_hint : undefined;
    if (typeof raw !== 'string') return '';
    return raw.trim();
  }

  // 已退出和三种要人管的任务优先。其余有提示时，状态和详情改成提示原文，颜色跟卡住一样。
  // 提示按看板行的 key 取，live 是 null、没有 live_basis 时也读得到。带队那一行只看自己的提示。
  function applyLiveHint(node, hint) {
    if (!hint) return;
    node.liveHint = hint;
    if (node.status === '已退出' || PRIORITY_STATUS.has(node.status)) return;
    const previous = node.status;
    node.status = hint;
    if (node.detail === previous) node.detail = hint;
    else if (typeof node.detail === 'string' && node.detail.startsWith(`${previous} · `)) {
      node.detail = `${hint} · ${node.detail.slice(previous.length + 3)}`;
    }
    node.state = 'blocked';
  }

  function memberRow(board, member, boardRows) {
    if (!member) return null;
    if (member.live || member.live_basis) return member;
    if (boardRows) return member.key ? (boardRows.get(member.key) || null) : null;
    const rows = Array.isArray(board?.members) ? board.members : [];
    return rows.find((item) => item && item.key && item.key === member.key) || null;
  }

  function liveOf(board, member, boardRows) {
    if (member?.backend?.endsWith('-desktop') && member.execution_location !== 'local') return null;
    const row = memberRow(board, member, boardRows);
    if (!row) return null;
    // A screen guess belongs on that member only. It does not make the captain look busy.
    if (row.live_basis === 'screen') return null;
    if (row.live === 'busy' || row.live === 'idle' || row.live === 'waiting' || row.live === 'exited') return row.live;
    return null;
  }

  function taskIdsOf(person) {
    const ids = [];
    if (person?.task_id) ids.push(person.task_id);
    for (const other of person?.others || []) if (other?.id) ids.push(other.id);
    return ids;
  }

  // 只有一位舰长、没有书记时，沿用整队那一格的算法，老清单看起来不变。
  function legacyCaptainStatus(board, memberList, ownLive, boardRows) {
    const capBoard = board?.captain || null;
    const unanswered = (board?.questions || []).filter((q) => q?.unanswered);
    const awaitingCount = Array.isArray(capBoard?.awaiting_ids) ? capBoard.awaiting_ids.length : 0;
    const pendingQCount = typeof capBoard?.pending_questions === 'number' ? capBoard.pending_questions : unanswered.length;
    const crewArr = Array.isArray(board?.crew) ? board.crew : [];
    const busy = memberList.some((m) => liveOf(board, m, boardRows) === 'busy');
    if (pendingQCount > 0) return '等负责人定';
    if (awaitingCount > 0) return '已交回执待验收';
    if (busy || crewArr.some((c) => c?.status === '施工中')) return '施工中';
    if (!busy && crewArr.length > 0 && crewArr.every((c) => c?.status === '已完成')) return '已完成';
    if (crewArr.some(hasPendingTask)) return '待开工';
    return restStatus(ownLive);
  }

  // 每位舰长、书记只看自己这一摊，不拿全队的状态来填。
  function teamLeadStatus(persons, lives, board, nested = false) {
    const ids = new Set(persons.flatMap(taskIdsOf));
    const pending = (board?.questions || []).filter((q) => q?.unanswered && (q.tasks || []).some((id) => ids.has(id)));
    const statuses = persons.map((person) => normalizeStatusHuman(person?.status));
    if (pending.length > 0 || statuses.includes('等负责人定')) return '等负责人定';
    if (nested && statuses.includes('卡住')) return '卡住';
    if (statuses.includes('已交回执待验收')) return '已交回执待验收';
    if (lives.some((live) => live === 'busy') || statuses.includes('施工中')) return '施工中';
    if (persons.length > 0 && statuses.every((status) => status === '已完成')) return '已完成';
    if (persons.some(hasPendingTask)) return '待开工';
    return restStatus(lives[0]);
  }

  // 清单没写厂商时，用启动命令里的程序名认家。跳过环境变量和 exec，和名单用的是同一批程序。
  const LAUNCH_FAMILIES = new Set(['agy', 'claude', 'codex', 'cursor-agent', 'opencode', 'kimi', 'zcode', 'dsh', 'gemini']);

  function commandFamily(command) {
    let text = String(command || '').trim().replace(/(?:;|&&|\|\|)\s*$/, '');
    if (!text) return '';
    let cut = -1;
    let width = 0;
    for (const [sep, size] of [['&&', 2], ['||', 2], [';', 1], ['|', 1]]) {
      const at = text.lastIndexOf(sep);
      if (at > cut) {
        cut = at;
        width = size;
      }
    }
    if (cut >= 0) text = text.slice(cut + width).trim();
    const words = text.split(/\s+/).filter(Boolean);
    let i = 0;
    while (i < words.length) {
      const word = words[i];
      if (word === 'exec' || /^[A-Za-z_][A-Za-z0-9_]*=/.test(word)) {
        i += 1;
        continue;
      }
      if (word === 'env') {
        i += 1;
        while (words[i] === '-u' || words[i] === '--unset') i += 2;
        if (words[i] === '--') i += 1;
        continue;
      }
      break;
    }
    const token = (words[i] || '').replace(/^['"]|['"]$/g, '');
    const name = token.split(/[/\\]/).pop().toLowerCase();
    if (name === 'antigravity' && token.toLowerCase().includes('antigravity-cli')) return 'agy';
    return LAUNCH_FAMILIES.has(name) ? name : '';
  }

  function shownVendor(member) {
    if (!member) return '';
    const live = liveVendor(member);
    if (live) return live;
    return rosterShownVendor(member);
  }

  // 看板每行里后端新给的三个字段。后端定了别的名字只改这里。
  const LIVE_FIELDS = { vendor: 'vendor_live', model: 'model_live', basis: 'vendor_basis' };

  function liveVendor(member) {
    if (!member || member[LIVE_FIELDS.basis] !== 'live') return '';
    return String(member[LIVE_FIELDS.vendor] || '').trim();
  }

  function liveModel(member) {
    if (!member || member[LIVE_FIELDS.basis] !== 'live') return '';
    return String(member[LIVE_FIELDS.model] || '').trim();
  }

  // 名册自己写的厂商；没有就从启动命令认。
  function rosterShownVendor(member) {
    if (!member) return '';
    const saved = member.display_vendor || member.vendor || '';
    if (saved) return saved;
    return commandFamily(member.cmd) || commandFamily(member.original_cmd) || '';
  }

  // 厂商家族：「MiniMax M2.5」「Codex（custom）」都只看头一个词。
  function vendorFamily(label) {
    return String(label || '').trim().toLowerCase().split(/[\s（(-]/)[0] || '';
  }

  // 一位成员现在该显示的厂商：先看板行的 live，再名册，再名册命令。
  function shownVendorOf(member, boardRow) {
    const live = liveVendor(boardRow) || liveVendor(member);
    if (live) return live;
    return rosterShownVendor(member) || rosterShownVendor(boardRow);
  }

  // 一位成员现在该显示的模型：live 优先。live 没给模型时，只有同一家（或看板没认过、旧看板）才沿用名册模型；
  // 换了厂商还留着的名册模型是另一家的，不借（后端补签「跨厂商不借用旧模型」），这时留空、modelUnknown 置真。
  function shownModelOf(member, boardRow) {
    const live = liveModel(boardRow) || liveModel(member);
    if (live) return live;
    const rosterModel = String(member?.model || boardRow?.model || '').trim();
    const liveFamily = vendorFamily(liveVendor(boardRow) || liveVendor(member));
    if (liveFamily && liveFamily !== vendorFamily(rosterShownVendor(member) || rosterShownVendor(boardRow))) return '';
    return rosterModel;
  }

  // 模型处该写的字：有模型写模型；认出了实跑厂商却没给可用的模型，就写「模型未知」；否则空。
  // （switches.js 另有一个 FleetSwitches.modelLabel(raw)，是把内部模型名写成人话，不是这个。）
  function modelText(node, lang) {
    if (!node) return '';
    const shown = String(node.displayModel || '').trim();
    if (shown) return shown;
    return node.modelUnknown ? tr('模型未知', lang) : '';
  }

  // 名册和实际在跑的对不上时的一句话。一致、basis=roster、名册没写、负责人自己：都不提。
  function vendorHint(node, lang) {
    if (!node || node.isOwner || node.vendorBasis !== 'live') return '';
    const live = String(node.displayVendor || '').trim();
    const roster = String(node.rosterVendor || '').trim();
    if (live && roster && vendorFamily(live) !== vendorFamily(roster)) {
      return tr('名册写的是 {roster}，实际在跑 {live}', lang)
        .replace('{roster}', tr(roster, lang)).replace('{live}', tr(live, lang));
    }
    const liveModelName = String(node.displayModel || '').trim();
    const rosterModel = String(node.rosterModel || '').trim();
    if (liveModelName && rosterModel && liveModelName.toLowerCase() !== rosterModel.toLowerCase()) {
      return tr('名册写的模型是 {roster}，实际在跑 {live}', lang)
        .replace('{roster}', rosterModel).replace('{live}', liveModelName);
    }
    return '';
  }

  function memberView(board, members) {
    const memberList = Array.isArray(members) ? members : (Array.isArray(board?.members) ? board.members : []);
    const boardRows = new Map();
    for (const row of Array.isArray(board?.members) ? board.members : []) {
      if (row?.key) boardRows.set(row.key, row);
    }
    const unanswered = (board?.questions || []).filter((q) => q?.unanswered);
    const ownerAsking = unanswered.length > 0;
    const nodes = [{
      id: 'owner', key: '', name: '负责人', mono: '负', vendor: '拍板的人',
      status: ownerAsking ? '等负责人定' : '没有待定问题',
      detail: ownerAsking ? `${unanswered.length} 道待定` : '没有待定问题',
      state: ownerAsking ? 'asking' : 'idle',
      watermark: null, hasWatermark: false, hasTerminal: false, isOwner: true, isCaptain: false,
      lead: false, captainKey: '',
    }];

    const secretaries = memberList.filter((m) => m?.role === 'secretary');
    const captains = memberList.filter((m) => m?.role === 'captain');
    const captainKeys = new Set(captains.map((c) => c.key).filter(Boolean));
    const deputies = memberList.filter(m => m?.role === 'deputy');
    const explicitMain = captains.find((m) => m.main) || null;
    let primary = explicitMain;
    if (!primary && secretaries.length === 0 && captains.length === 1) primary = captains[0];
    if (!primary && !deputies.length && secretaries.length === 0 && captains.length === 0) {
      primary = memberList.find((m) => m && (m.key === 'captain' || canonRole(m.name) === '舰长')) || null;
    }
    // 明确的主舰长才接收没主的人。只有一位舰长、又没有书记时，仍算他的（老清单）。
    const hangKey = explicitMain?.key
      || (secretaries.length === 0 && captains.length <= 1 && primary?.key)
      || '';
    const useLegacy = !deputies.length && secretaries.length === 0 && captains.length <= 1 && Boolean(primary);
    const leadKeys = new Set();
    for (const m of [...secretaries, ...captains, ...deputies]) if (m?.key) leadKeys.add(m.key);
    if (primary?.key) leadKeys.add(primary.key);

    const capBoard = board?.captain || null;
    const capWm = typeof capBoard?.watermark === 'number' && Number.isFinite(capBoard.watermark) ? capBoard.watermark : null;
    const crewArr = Array.isArray(board?.crew) ? board.crew : [];
    const crewByRole = new Map();
    for (const c of crewArr) {
      if (c?.role) crewByRole.set(canonRole(c.role), c);
    }
    const matchedRoles = new Set();

    const otherCaptains = captains.filter((m) => m !== primary);
    const leadRows = [
      ...secretaries.map((member) => ({ member, rank: '书记', featured: false })),
      ...(primary ? [{ member: primary, rank: '舰长', featured: true }] : []),
      ...deputies.map(member => ({ member, rank: '副舰长', featured: false })),
      ...otherCaptains.map((member) => ({ member, rank: '舰长', featured: false })),
    ];
    const leadSet = new Set(leadRows.map((item) => item.member));

    function personFor(member) {
      const person = crewByRole.get(canonRole(member?.name || member?.key || '')) || null;
      if (person?.role) matchedRoles.add(canonRole(person.role));
      return person;
    }

    function ownerOf(member) {
      return leadKeys.has(member?.captain) ? member.captain : (deputies.length ? '' : hangKey);
    }

    const crewOf = new Map();
    const loose = [];
    for (const m of memberList) {
      if (!m || leadSet.has(m)) continue;
      const owner = ownerOf(m);
      if (!owner) loose.push(m);
      else {
        if (!crewOf.has(owner)) crewOf.set(owner, []);
        crewOf.get(owner).push(m);
      }
    }

    const pushPerson = (id, key, name, vendor, person, live, hasTerminal, lead, captainKey, rank, mono, watermark, basis) => {
      const status = shownStatus(person, live, Boolean(key), basis);
      const wm = watermark !== undefined ? watermark
        : ((person && typeof person.watermark === 'number' && Number.isFinite(person.watermark)) ? person.watermark : null);
      nodes.push({
        id, key, name, rosterName: name, mono, vendor: vendor || '', rank: rank || '', status, live,
        detail: person?.task_id ? `${status} · ${person.task_id}` : status,
        watermark: wm, hasWatermark: wm !== null, state: statusToState(status),
        hasTerminal, isOwner: false, isCaptain: false,
        lead, captainKey: captainKey || '',
      });
    };

    const terminalFirstQuestion = new Map();
    for (const q of unanswered) {
      if (q.source === 'terminal' && !terminalFirstQuestion.has(q.asker_key)) {
        terminalFirstQuestion.set(q.asker_key, q.question);
      }
    }
    const deputiesOf = new Map();
    for (const deputy of deputies) {
      if (!deputiesOf.has(deputy.captain)) deputiesOf.set(deputy.captain, []);
      deputiesOf.get(deputy.captain).push(deputy);
    }
    for (const item of leadRows) {
      const m = item.member;
      const key = m.key || '';
      const crew = crewOf.get(key) || [];
      const persons = [];
      const lives = [liveOf(board, m, boardRows)];
      const selfPerson = personFor(m);
      if (selfPerson) persons.push(selfPerson);
      const subteams = item.rank === '舰长' ? deputiesOf.get(key) || [] : [];
      const team = [...crew, ...subteams.flatMap(deputy => [deputy, ...(crewOf.get(deputy.key) || [])])];
      for (const one of team) {
        const person = personFor(one);
        if (person) persons.push(person);
        lives.push(liveOf(board, one, boardRows));
      }
      const leadRow = memberRow(board, m, boardRows);
      let status = item.featured && useLegacy ? legacyCaptainStatus(board, memberList, lives[0], boardRows)
        : teamLeadStatus(persons, lives, board, deputies.length > 0);
      if (leadRow?.live_basis === 'screen' && (!deputies.length || status === restStatus(lives[0]))) {
        status = shownStatus(selfPerson, leadRow.live, Boolean(key), leadRow.live_basis);
      }
      if (deputies.length && team.some(member => terminalFirstQuestion.has(member.key))) status = '等负责人定';
      const wm = item.featured ? capWm
        : ((selfPerson && typeof selfPerson.watermark === 'number' && Number.isFinite(selfPerson.watermark)) ? selfPerson.watermark : null);
      const displayName = item.featured ? (m.name ? canonRole(m.name) : '舰长') : (m.name || canonRole(m.key));
      nodes.push({
        id: item.featured ? 'captain' : (key || displayName),
        key, name: displayName, rosterName: m.name || '',
        mono: monoForName(displayName, false, item.rank === '舰长', item.rank === '书记'),
        vendor: m.vendor || '', rank: item.rank, status, detail: status, live: lives[0],
        state: statusToState(status), watermark: wm, hasWatermark: wm !== null,
        hasTerminal: Boolean(key), isOwner: false, isCaptain: Boolean(item.featured),
        lead: true, captainKey: m.role === 'deputy' && captainKeys.has(m.captain) ? m.captain : '',
      });
      for (const one of crew) {
        const person = crewByRole.get(canonRole(one.name || one.key)) || null;
        const crewRow = memberRow(board, one, boardRows);
        const live = crewRow && crewRow.live_basis === 'screen' ? crewRow.live : liveOf(board, one, boardRows);
        const statusCrew = shownStatus(person, live, Boolean(one.key), crewRow && crewRow.live_basis);
        const crewWm = (person && typeof person.watermark === 'number' && Number.isFinite(person.watermark)) ? person.watermark : null;
        const crewName = one.name || canonRole(one.key);
        nodes.push({
          id: one.key || crewName, key: one.key || '', name: crewName,
          mono: monoForName(crewName, false, false), vendor: one.vendor || '', status: statusCrew, live,
          detail: person?.task_id ? `${statusCrew} · ${person.task_id}` : statusCrew,
          watermark: crewWm, hasWatermark: crewWm !== null, state: statusToState(statusCrew),
          hasTerminal: Boolean(one.key), isOwner: false, isCaptain: false,
          lead: false, captainKey: key,
        });
      }
    }
    for (const one of loose) {
      const person = personFor(one);
      const crewName = one.name || canonRole(one.key);
      const looseRow = memberRow(board, one, boardRows);
      const looseLive = looseRow && looseRow.live_basis === 'screen' ? looseRow.live : liveOf(board, one, boardRows);
      pushPerson(one.key || crewName, one.key || '', crewName, one.vendor || '', person, looseLive, Boolean(one.key), false, '', '', monoForName(crewName, false, false), undefined, looseRow && looseRow.live_basis);
    }
    if (hangKey) {
      for (const person of crewArr) {
        if (!person?.role) continue;
        const cName = canonRole(person.role);
        if (!matchedRoles.has(cName)) {
          pushPerson(cName, '', cName, '', person, null, false, false, hangKey, '', monoForName(cName, false, false));
        }
      }
    }
    const roster = new Map(memberList.filter(Boolean).map(member => [member.key, member]));
    for (const node of nodes) {
      const member = roster.get(node.key);
      const boardRow = boardRows.get(node.key) || null;
      node.seatInfo = globalThis.ClaudeSeats?.member(boardRow, member);
      node.displayVendor = shownVendorOf(member, boardRow) || node.vendor || '';
      node.rosterVendor = rosterShownVendor(member) || rosterShownVendor(boardRow) || node.vendor || '';
      node.displayModel = shownModelOf(member, boardRow);
      node.rosterModel = String(member?.model || boardRow?.model || '').trim();
      node.vendorBasis = liveVendor(boardRow) || liveVendor(member) ? 'live' : '';
      node.modelUnknown = node.vendorBasis === 'live' && !node.displayModel;
      const liveFam = node.vendorBasis === 'live' ? vendorFamily(node.displayVendor) : '';
      const rosterFam = vendorFamily(node.rosterVendor);
      const liveQuotaMap = {
        claude: 'Claude', codex: 'Codex', glm: 'GLM', minimax: 'MiniMax',
        cursor: 'Cursor', 'cursor-agent': 'Cursor', opencode: 'opencode', agy: 'agy', gemini: 'Gemini',
      };
      node.quotaSeat = (liveFam && liveFam !== rosterFam)
        ? (liveQuotaMap[liveFam] || node.displayVendor || '')
        : (member?.quota_seat ?? (vendorFamily(node.displayVendor || node.vendor) === 'codex' ? 'Codex' : ''));
      applyLiveHint(node, liveHintText(boardRow));
      if (terminalFirstQuestion.has(node.key)) {
        node.status = '等负责人定';
        node.detail = terminalFirstQuestion.get(node.key);
        node.state = 'asking';
      }
    }
    return nodes;
  }

  // 把成员按舰长分格：负责人单独一行；每位舰长一格，带他名下的舰员，
  // 和这一格有没有事要负责人过来（有人等负责人定是 asking，没有但有人卡住是 blocked）。
  // 书记排在舰长前面时，中间加一条分隔，表示他高一层。
  function memberColumnItems(groups) {
    const items = [];
    if (groups?.owner) items.push({ kind: 'row', node: groups.owner });
    let needGap = false;
    let placedGap = false;
    for (const cell of groups?.cells || []) {
      if (cell.lead?.rank === '书记') needGap = true;
      else if (needGap && !placedGap) {
        items.push({ kind: 'gap' });
        placedGap = true;
      }
      items.push({ kind: 'cell', cell });
    }
    return items;
  }

  function usageCount(usage, key) {
    const n = Number(usage && key ? usage[key] : 0);
    return Number.isFinite(n) ? n : 0;
  }

  // 正在干活的在前；次数一样时留着原来的先后。
  function orderedByWorkThenUse(items, working, score) {
    return items
      .map((item, index) => ({ item, index }))
      .sort((a, b) => {
        const work = (working(b.item) ? 1 : 0) - (working(a.item) ? 1 : 0);
        if (work) return work;
        const used = score(b.item) - score(a.item);
        if (used) return used;
        return a.index - b.index;
      })
      .map((row) => row.item);
  }

  // 层还是负责人、书记、舰长。层里面先排正在干活的，再按次数从多到少。
  // 舰长（和书记）的次数算上名下舰员，和屏幕边成员栏同一套。次数用外面传进来的当天定稿，这里不改它。
  function applyMemberOrder(items, order, key) {
    if (!Array.isArray(order)) return items;
    const current = new Map(items.map(item => [key(item),item]));
    const placed = order.filter(id => current.has(id)).map(id => current.get(id));
    const explicit = new Set(placed);
    return [...placed, ...items.filter(item => !explicit.has(item))];
  }

  function memberGroups(nodes, usage, custom = {}) {
    const list = Array.isArray(nodes) ? nodes : [];
    const counts = usage && typeof usage === 'object' && !Array.isArray(usage) ? usage : {};
    const owner = list.find((n) => n.isOwner) || null;
    const children = new Map();
    const nested = list.some(n => n.rank === '副舰长');
    for (const node of list) {
      if (node.isOwner || (!node.captainKey && (node.lead || nested))) continue;
      const key = node.captainKey || '';
      if (!children.has(key)) children.set(key, []);
      children.get(key).push(node);
    }
    const withDescendants = rows => rows.flatMap(node => node.rank === '副舰长'
      ? [node, ...(children.get(node.key) || [])] : [node]);
    const needOf = team => team.some(n => n.state === 'asking') ? 'asking'
      : team.some(n => n.state === 'blocked') ? 'blocked' : '';
    const built = list.filter(n => n.lead).map(lead => {
      const crew = children.get(lead.key || '') || [];
      const team = [lead, ...withDescendants(crew)];
      return {
        id: lead.id,
        lead,
        crew: applyMemberOrder(orderedByWorkThenUse(crew, (node) => node.state === 'working', (node) => usageCount(counts, node.key)), custom['crew:' + lead.id], n => n.key),
        need: needOf(team),
      };
    });
    const secretaries = [];
    const captains = [];
    const deputies = new Map();
    for (const cell of built) {
      if (cell.lead.rank === '副舰长') { deputies.set(cell.lead.key, cell); continue; }
      if (cell.lead?.rank === '书记') secretaries.push(cell);
      else captains.push(cell);
    }
    const loose = list.filter(n => !n.isOwner && (!n.lead || n.rank === '副舰长') && !n.captainKey);
    const unassigned = deputies.size && loose.length ? {
      id: '@unassigned', lead: {id: '@unassigned', name: '未归属', mono: '·', groupOnly: true},
      crew: applyMemberOrder(loose, custom['crew:@unassigned'], n => n.key), need: needOf(withDescendants(loose)),
    } : null;
    const workingLead = (cell) => Boolean(cell.lead && cell.lead.state === 'working');
    const teamScore = cell => withDescendants(cell.crew).reduce(
      (sum, node) => sum + usageCount(counts, node.key), usageCount(counts, cell.lead.key));
    return {
      owner, deputies, unassigned,
      cells: [
        ...applyMemberOrder(orderedByWorkThenUse(secretaries, workingLead, teamScore), custom.secretaries, cell => cell.lead.key),
        ...applyMemberOrder(orderedByWorkThenUse(captains, workingLead, teamScore), custom.captains, cell => cell.lead.key),
      ],
    };
  }

  // 英文标题用清单里的名字；清单写的就是舰长时用 Captain。冒号半角加空格。
  function captainEnglishName(rosterName) {
    const raw = String(rosterName || '').trim();
    if (!raw || raw === '舰长' || raw === '主舰长' || raw.toLowerCase() === 'captain') return 'Captain';
    return raw;
  }

  function clientHeading(node, lang) {
    if (!node) return '';
    const status = tr(node.status || '', lang);
    if (lang === 'en') return `${captainEnglishName(node.rosterName)}: ${status}`;
    return `${node.name || '舰长'}：${status}`;
  }

  function parseQuestionOptions(q, lang) {
    const rawQ = (lang === 'en' && q.question_en) ? q.question_en : (q.question || q.body || '');
    if (q.source === 'terminal') {
      return { stem: rawQ, options: (q.options || []).map((title, index) => ({
        value: String(index + 1), label: String(index + 1), title, note: '', recommended: false,
      })) };
    }
    const matches = [...rawQ.matchAll(/(?:^|[\s，。、；;）)?？.])([ABCD])\s*=\s*/g)];
    if (matches.length >= 2) {
      const stem = rawQ.slice(0, matches[0].index).trim() || rawQ;
      const options = matches.map((m, i) => {
        const code = m[1];
        const start = m.index + m[0].length;
        const end = i + 1 < matches.length ? matches[i + 1].index : rawQ.length;
        let desc = rawQ.slice(start, end).trim().replace(/[。.；;]+$/, '');
        let recommended = /推荐|recommended/i.test(desc);
        let note = '';
        const pm = desc.match(/[（(]([^）)]+)[）)]/);
        if (pm && /推荐|recommended/i.test(pm[1])) {
          recommended = true;
          note = pm[1].replace(/^(推荐|recommended)[，,:：\s]*/i, '').trim();
          desc = desc.replace(pm[0], '').trim();
        }
        return { value: code, label: code, title: desc, note, recommended };
      });
      return { stem, options };
    }
    return {
      stem: rawQ,
      options: [
        { value: '按此办', label: 'A', title: tr('按此办', lang), note: '', recommended: true },
        { value: '先不管', label: 'B', title: tr('先不管', lang), note: '', recommended: false },
      ],
    };
  }

  function parseChatStamp(ts) {
    const s = String(ts || '').trim();
    const fic = s.match(/^(<日期>|<前日>)\s+(\d{1,2}):(\d{2})(?::(\d{2}))?$/);
    if (fic) {
      if (+fic[2] > 23 || +fic[3] > 59 || +(fic[4] || 0) > 59) return null;
      const d = new Date();
      d.setHours(Number(fic[2]), Number(fic[3]), Number(fic[4] || 0), 0);
      if (fic[1] === '<前日>') d.setDate(d.getDate() - 1);
      return d.getTime() / 1000;
    }
    const ms = time.parseTimeMs(ts);
    return ms == null ? null : ms / 1000;
  }

  const SHORT_TIME_FORMATTERS = {
    en: new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
    zh: new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
  };

  function formatTimeShort(epochSec, lang) {
    if (epochSec == null || !Number.isFinite(epochSec) || epochSec <= 0) return '';
    const d = new Date(epochSec * 1000);
    if (Number.isNaN(d.getTime())) return '';
    return (lang === 'en' ? SHORT_TIME_FORMATTERS.en : SHORT_TIME_FORMATTERS.zh).format(d);
  }

  const time = typeof require === 'function' && typeof module !== 'undefined' && module.exports
    ? require('./time-dividers.js') : globalThis.FleetTime;

  const deliveryReceipts = new Map([
    ['（没送到，排队失败）', 'queue-failed'],
    ['（没送到）', 'failed'],
    ['（未确认送达）', 'unconfirmed'],
    ['（已送到会话）', 'desktop-delivered'],
    ['（送不进）', 'desktop-failed'],
    ['（已排队，这轮做完再给他）', 'desktop-queued'],
    ['（已排队，对方这一步做完就看到）', 'queued'],
    ['（这家不支持插话，做完这一步才看到）', 'queued-wait'],
    ['（对方已经退出（会话不在了））', 'session-gone'],
    ['（清单里的窗口号对不上，找不到会话）', 'session-mismatch'],
    ['（对方这一轮还没跑完，跑完才读得到）', 'cursor-turn'],
    ['（已撤回，没发出去）', 'recalled'],
    ['（看不出对方现在的状态，没敢发）', 'target-state-unknown'],
    ['（对方正在确认或选择，未发送）', 'target-interactive'],
  ]);
  const deliveryReceiptPrefixes = Array.from(deliveryReceipts.keys());

  function deliveryKey(key, id) {
    return JSON.stringify([key, id]);
  }

  function deliveryStageApplies(status) {
    return ['queued', 'queued-wait', 'queued-local', 'pending-local', 'desktop-queued',
      'written', 'unconfirmed', 'delivered', 'desktop-delivered'].includes(status);
  }

  let visibleDirectReceipts = new Set();
  // Member sends can finish before their journal row reaches the page. Keep at most
  // one board window of new replies until the next snapshot. Main sends also have a local bubble.
  const incomingDirectReceipts = new Set();
  const chatWindowSize = 200;

  function buildTimeline(board, lang, failedDeliveries) {
    const items = [];
    const seenEx = new Map();
    (board?.exchanges || []).forEach((ex, i) => {
      if (!ex) return;
      const who = canonRole(ex.who || '') || '舰员';
      let from = '舰长', to = who, kind = 'task', label = '';
      if (ex.kind === 'dispatch') {
        label = `${tr('任务书', lang)} ${ex.ref || ''}`.trim();
      } else if (ex.kind === 'receipt') {
        from = who; to = '舰长'; kind = 'receipt';
        const c = tr(conclusionHuman(ex.conclusion), lang);
        label = c ? `${tr('回执', lang)} ${ex.ref || ''} · ${c}` : `${tr('回执', lang)} ${ex.ref || ''}`.trim();
      } else if (ex.kind === 'acceptance') {
        kind = 'accept'; label = `${tr('验收通过', lang)} ${ex.ref || ''}`.trim();
      } else if (ex.kind === 'question') {
        to = '负责人'; kind = 'ask'; label = `${tr('问题', lang)} ${ex.ref || ''}`.trim();
      } else if (ex.kind === 'answer') {
        from = '负责人'; to = '舰长'; kind = 'answer'; label = `${tr('已答', lang)} ${ex.ref || ''}`.trim();
      }
      const title = (lang === 'en' && ex.title_en) ? ex.title_en : (ex.title || '');
      const detail = (lang === 'en' && ex.detail_en) ? ex.detail_en : (ex.detail || '');
      const preview = (lang === 'en' && ex.preview_en) ? ex.preview_en : (ex.preview || '');
      const hasDoc = Boolean(preview || detail || ex.path);
      const exBase = ex.id
        ? String(ex.id)
        : `ex-${ex.kind || ''}-${ex.ref || ''}-${ex.at ?? ''}-${ex.who || ''}-${String(ex.title || '').slice(0, 32)}`;
      const exCount = seenEx.get(exBase) || 0;
      seenEx.set(exBase, exCount + 1);
      const exId = exCount ? `${exBase}#${exCount}` : exBase;
      items.push({
        id: exId, at: (time.parseTimeMs(ex.at) ?? 0) / 1000, order: i,
        kind, from, to, ref: ex.ref || '', label, text: title || detail.split('\n')[0] || '', sealed: ex.kind === 'acceptance',
        doc: hasDoc ? {
          heading: `${tr(from, lang)} → ${tr(to, lang)} · ${label}`,
          path: ex.path || '', content: preview || detail || title || '',
          missing: Boolean(ex.file_missing && !preview && !detail),
        } : null,
      });
    });

    const seenChat = new Map();
    (board?.chat || []).forEach((c, i) => {
      if (!c) return;
      const from = canonRole(c.from || '负责人');
      const to = canonRole(c.to || '舰长');
      const rawText = c.text || '';
      const text = (lang === 'en' && c.text_en) ? c.text_en : rawText;
      const tracked = from === '负责人' && c.deliveryId && c.recipientKey;
      const key = tracked && deliveryKey(c.recipientKey, c.deliveryId);
      const direct = c.from === '负责人' && key && visibleDirectReceipts.has(key);
      const receipt = !direct && from === '负责人' && deliveryReceiptPrefixes.find(prefix => rawText.startsWith(prefix));
      const nativeStatus = deliveryReceipts.get(receipt);
      let boardStatus = tracked ? c.deliveryStatus : undefined;
      if (tracked && !(direct && boardStatus) && (nativeStatus === 'queue-failed' || failedDeliveries?.has(key))) {
        boardStatus = 'queue-failed';
      }
      let fallback = nativeStatus;
      if (tracked && nativeStatus === 'queued') fallback = 'pending-local';
      if (tracked && nativeStatus === 'queued-wait') fallback = 'queued';
      const deliveryStatus = boardStatus || (direct ? 'delivered' : fallback);
      const originalText = receipt ? rawText.slice(receipt.length) : rawText;
      const chatBase = c.id
        ? `chat-${c.id}`
        : `chat-${c.ts || ''}-${from}-${to}-${rawText.slice(0, 48)}`;
      const chatCount = seenChat.get(chatBase) || 0;
      seenChat.set(chatBase, chatCount + 1);
      const chatId = chatCount ? `${chatBase}#${chatCount}` : chatBase;
      items.push({
        id: chatId, at: parseChatStamp(c.ts) ?? 0, order: 1000 + i,
        kind: 'chat', from, to, ref: '', label: '',
        text: tracked ? originalText : (receipt && text.startsWith(receipt) ? text.slice(receipt.length) : text),
        originalText, deliveryStatus, boardStatus, deliveryId: tracked ? c.deliveryId : undefined,
        recipientKey: c.recipientKey, room: c.room === true,
        ...(deliveryStageApplies(deliveryStatus) && typeof c.deliveryStage === 'string' && c.deliveryStage ? {
          deliveryStage: c.deliveryStage,
          ...(typeof c.deliveryEvidence === 'string' && c.deliveryEvidence ? { deliveryEvidence: c.deliveryEvidence } : {}),
          ...(typeof c.deliveryQueue === 'string' && c.deliveryQueue ? { deliveryQueue: c.deliveryQueue } : {}),
        } : {}),
        sealed: false, doc: null,
      });
    });

    items.sort((a, b) => (a.at !== b.at ? a.at - b.at : a.order - b.order));
    return items;
  }

  function svgEl(doc, tag, attrs, parent) {
    const node = doc.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v != null) node.setAttribute(k, String(v));
    }
    if (parent) parent.appendChild(node);
    return node;
  }

  const providerFaces = {
    codex: { icon: 'codex.png' }, claude: { icon: 'claude.png' },
    cursor: { icon: 'cursor.svg' }, opencode: { icon: 'opencode.svg' },
    glm: { mark: 'G' }, minimax: { mark: 'M' }, agy: { icon: 'agy.png' }, gemini: { mark: 'G' },
  };
  function providerFace(label) {
    const key = String(label || '').toLowerCase().split(/[ （-]/)[0];
    return Object.hasOwn(providerFaces, key) ? providerFaces[key] : {};
  }

  const failedProviderIcons = new Set();

  function fallbackFaceText(face, node, lang) {
    return face.mark || (lang === 'en'
      ? (node.isOwner ? 'O' : node.isCaptain ? 'C' : (tr(node.name, 'en').split(' ').pop() || 'M')[0])
      : node.mono);
  }

  function paintFace(group, r, node, lang) {
    const face = providerFace(node.isOwner ? '' : node.displayVendor);
    const mono = group.querySelector('.mono');
    const fallbackMono = fallbackFaceText(face, node, lang);
    const nextHref = face.icon ? 'quota-icons/' + face.icon : '';
    const useIcon = Boolean(nextHref && !failedProviderIcons.has(nextHref));
    const nextMono = useIcon ? '' : fallbackMono;
    if (mono.textContent !== nextMono) mono.textContent = nextMono;
    let icon = group.querySelector('.provider-icon');
    if (useIcon) {
      if (!icon) {
        icon = svgEl(group.ownerDocument, 'image', { class: 'provider-icon', x: -r*.7, y: -r*.7, width: r*1.4, height: r*1.4, href: nextHref }, group);
        icon.addEventListener?.('error', () => {
          const info = icon.__fallback;
          if (!info) return;
          failedProviderIcons.add(info.href);
          icon.remove?.();
          if (info.mono && info.mono.textContent !== info.text) info.mono.textContent = info.text;
        });
      } else if (icon.getAttribute?.('href') !== nextHref) {
        icon.setAttribute('href', nextHref);
      }
      icon.__fallback = { mono, text: fallbackMono, href: nextHref };
    } else if (icon) icon.remove();
  }

  function renderSvgAvatar(doc, parent, x, y, r, node, lang) {
    const cls = ['av', node.state || 'idle'];
    if (node.isOwner) cls.push('owner');
    const g = svgEl(doc, 'g', { class: cls.join(' '), transform: `translate(${x},${y})` }, parent);
    svgEl(doc, 'circle', { r: r + 8, class: 'halo' }, g);

    if (node.hasWatermark && node.watermark != null) {
      svgEl(doc, 'circle', { r: r + 5, class: 'track' }, g);
      const C = 2 * Math.PI * (r + 5);
      const pct = Math.max(0, Math.min(100, Number(node.watermark)));
      const arcCls = pct >= 85 ? 'arc high' : (pct >= 60 ? 'arc mid' : 'arc');
      const arc = svgEl(doc, 'circle', { r: r + 5, class: arcCls, transform: 'rotate(-90)' }, g);
      arc.style.strokeDasharray = `${(C * pct) / 100} ${C}`;
    }
    svgEl(doc, 'circle', { r: r + 10, class: 'spin' }, g);
    svgEl(doc, 'circle', { r, class: 'body' }, g);
    svgEl(doc, 'text', { class: 'mono', 'font-size': Math.round(r * 0.8) }, g);
    paintFace(g, r, node, lang);
    return g;
  }

  function miniAvatarSvg(doc, node, r, lang) {
    const svg = doc.createElementNS(SVG_NS, 'svg');
    const pad = r + 11;
    svg.setAttribute('viewBox', `${-pad} ${-pad} ${pad * 2} ${pad * 2}`);
    svg.__fleetR = r;
    renderSvgAvatar(doc, svg, 0, 0, r, node, lang);
    return svg;
  }

  // 已经画好的头像只改状态：换类名、改水位、换字。不重画，刷新就不闪。
  function syncAvatar(svg, node, lang) {
    if (!svg) return;
    const g = svg.querySelector('.av');
    if (!g) return;
    const nextClass = ['av', node.state || 'idle', node.isOwner ? 'owner' : ''].filter(Boolean).join(' ');
    if (g.getAttribute?.('class') !== nextClass) g.setAttribute('class', nextClass);
    const r = svg.__fleetR || 14;
    const ringR = r + 5;
    const circumference = 2 * Math.PI * ringR;
    const hasWatermark = node.hasWatermark && node.watermark != null;
    let track = svg.querySelector('.track');
    let arc = svg.querySelector('.arc');
    if (!hasWatermark) {
      if (track) track.remove();
      if (arc) arc.remove();
    } else {
      const pct = Math.max(0, Math.min(100, Number(node.watermark) || 0));
      const spin = svg.querySelector('.spin');
      if (!track) {
        track = svgEl(svg.ownerDocument, 'circle', { r: ringR, class: 'track' }, g);
        g.insertBefore(track, spin);
      }
      if (!arc) {
        arc = svgEl(svg.ownerDocument, 'circle', { r: ringR, class: 'arc', transform: 'rotate(-90)' }, g);
        g.insertBefore(arc, spin);
      }
      const nextArcClass = pct >= 85 ? 'arc high' : (pct >= 60 ? 'arc mid' : 'arc');
      if (arc.getAttribute?.('class') !== nextArcClass) arc.setAttribute('class', nextArcClass);
      const nextDash = `${(circumference * pct) / 100} ${circumference}`;
      if (arc.style.strokeDasharray !== nextDash) arc.style.strokeDasharray = nextDash;
    }
    paintFace(g, r, node, lang);
  }

  // 按钥匙对齐子节点：留下的原地改，新的插进来，没了的删掉。
  // 刷新不再整列重画，动画和滚动位置都留得住。
  // 容器归钥匙管：没钥匙的节点（上一回留下的「空状态」提示）一并清掉，不然会留在列表末尾。
  function reconcile(parent, items, keyOf, create, update) {
    const existing = new Map();
    for (const child of Array.from(parent.children)) {
      const key = child.__fleetKey;
      if (key == null) child.remove();
      else existing.set(key, child);
    }
    const used = new Set();
    let cursor = parent.firstChild;
    for (const item of items) {
      const key = keyOf(item);
      let node = existing.get(key);
      if (!node) {
        node = create(item);
        node.__fleetKey = key;
      } else if (node.__fleetItem !== item) {
        update(node, item);
      }
      used.add(key);
      node.__fleetItem = item;
      if (node !== cursor) parent.insertBefore(node, cursor);
      else cursor = cursor.nextSibling;
    }
    for (const [key, node] of existing) {
      if (!used.has(key)) node.remove();
    }
    return parent;
  }

  // 成员列表一行一个：头像圈、名字、状态字。客户端左栏和成员抽屉共用这一段。
  // 点整行去哪由各自的页面决定。这里只画这一行。
  function memberRowKey(node) {
    return (node && (node.id || node.name)) || '';
  }

  // 左栏一行里的显示名：名册里的真人名原样（记录员乙…）；应用自己规范出来的名字
  // （舰长、舰员甲…）过词条。这一行是单独显示，英文首字母大写；句子里用的仍是小写那条词条。
  function railDisplayName(node, lang) {
    const raw = (node && node.name) || '';
    if (!raw) return '';
    const word = tr(raw, lang);
    if (lang !== 'en' || word === raw || !/^[a-z]/.test(word)) return word;
    return word.charAt(0).toUpperCase() + word.slice(1);
  }

  function shortRailLabel(name, isOwner, lang) {
    if (isOwner) return lang === 'en' ? 'You' : '你';
    const raw = String(name || '').trim();
    if (!raw) return '';
    const cleaned = raw.replace(/(?:主舰长|舰长)$/, '').trim() || raw;
    if (/^[\u4e00-\u9fff]/.test(cleaned)) return Array.from(cleaned).slice(0, 2).join('');
    const ascii = cleaned.match(/^[A-Za-z0-9]+/)?.[0];
    if (ascii) return ascii.slice(0, 4);
    return Array.from(cleaned).slice(0, 2).join('');
  }

  function createMemberRow(doc, node, lang) {
    const row = doc.createElement('div');
    row.className = `mrow ${node.state || 'idle'}`;
    row.dataset.id = node.id || '';
    row.dataset.key = node.key || '';
    row.dataset.name = node.name || '';
    const wrap = doc.createElement('span');
    wrap.className = 'av-wrap';
    wrap.appendChild(miniAvatarSvg(doc, node, 14, lang));
    row.appendChild(wrap);

    const shortLabel = doc.createElement('span');
    shortLabel.className = 'm-short';
    shortLabel.setAttribute('aria-hidden', 'true');
    row.appendChild(shortLabel);

    const mt = doc.createElement('div');
    mt.className = 'mt';
    const mn = doc.createElement('div');
    mn.className = 'mn';
    const ms = doc.createElement('div');
    ms.className = 'ms';
    mt.appendChild(mn);
    mt.appendChild(ms);
    row.appendChild(mt);

    const go = doc.createElement('span');
    go.className = 'term-go';
    go.setAttribute('aria-hidden', 'true');
    row.appendChild(go);
    updateMemberRow(row, node, lang);
    return row;
  }

  // 左栏地方小：状态写短的说法，后面跟一小段说明（舰员用的哪家工具、舰长带几个人）。
  const RAIL_STATUS = { '等负责人定': '等你定', '已交回执待验收': '等验收' };

  function railStatus(status, lang) {
    return tr(RAIL_STATUS[status] || status, lang);
  }

  // 一行两段：`status` 是状态，`extra` 是说明。给了 `crewCount` 就是舰长那一行，没带人就只写状态。
  function railLine(node, lang, crewCount) {
    const hinted = Boolean(node && node.liveHint && node.status === node.liveHint);
    const status = hinted ? tr('发话受阻', lang) : railStatus(node && node.status, lang);
    const extra = typeof crewCount === 'number'
      ? (crewCount > 0 ? (lang === 'en' ? `${crewCount} crew` : `${crewCount} 个舰员`) : '')
      : (node && !node.lead && !node.isOwner ? tr(node.displayVendor || node.vendor || '', lang) : '');
    const line = { status, extra };
    if (hinted) line.title = tr(node.liveHint, lang);
    return line;
  }

  // 看板每 3 秒来一次，多数时候这一行的字没变：没变就不动它。
  // 有发话提示时，这一行的 title 是全文；没有提示不加 title。
  function fillRailLine(ms, line) {
    const title = line.title || '';
    const stamp = `${line.status}\n${line.extra}\n${title}`;
    if (ms.__railLine === stamp) return;
    ms.__railLine = stamp;
    const doc = ms.ownerDocument || document;
    ms.replaceChildren();
    const status = doc.createElement('span');
    status.className = 'ms-st';
    status.textContent = line.status;
    ms.appendChild(status);
    if (line.extra) {
      const more = doc.createElement('span');
      more.className = 'mx';
      more.textContent = line.status ? ` · ${line.extra}` : line.extra;
      ms.appendChild(more);
    }
    if (title) {
      ms.title = title;
      if (typeof ms.setAttribute === 'function') ms.setAttribute('title', title);
    } else {
      if (ms.title) ms.title = '';
      if (typeof ms.removeAttribute === 'function' && ms.getAttribute?.('title') != null) ms.removeAttribute('title');
    }
  }

  // 额度告警的小标记：贴在头像右上角，不占行宽；颜色按告警等级，悬停说哪家、哪个窗口、多少。
  // 只有客户端取 /api/usage，抽屉里 state.usage 为空，不出标记。返回悬停那句，没有告警返回空串。
  function syncQuotaMark(row, node, lang) {
    const wrap = row.querySelector('.av-wrap');
    const usage = globalThis.FleetUsage;
    const alert = wrap && node.key && !node.isOwner && usage ? usage.memberQuotaAlert(state.usage, node.key) : null;
    let mark = wrap ? wrap.querySelector('.quota-mark') : null;
    if (!alert) {
      if (mark) mark.remove();
      return '';
    }
    if (!mark) {
      mark = (row.ownerDocument || document).createElement('i');
      mark.className = 'quota-mark';
      wrap.appendChild(mark);
    }
    const tone = usage.quotaAlertTone(alert);
    const title = usage.quotaAlertTitle(alert, lang);
    if (mark.dataset.tone !== tone) mark.dataset.tone = tone;
    if (mark.title !== title) {
      mark.title = title;
      mark.setAttribute('aria-label', title);
    }
    return title;
  }

  // `crewCount`：舰长那一行传进来他带几个人，第二行跟在状态后面写。
  function updateMemberRow(row, node, lang, crewCount, extraClass = '') {
    const classes = ['mrow', node.state || 'idle'];
    if (node.isOwner) classes.push('is-owner');
    if (node.hasTerminal && node.key) classes.push('has-term');
    if (extraClass) classes.push(extraClass);
    if (row.classList?.contains?.('selected')) classes.push('selected');
    if (row.classList?.contains?.('ping')) classes.push('ping');
    const nextClass = classes.join(' ');
    if (row.className !== nextClass) row.className = nextClass;
    const nextId = node.id || '';
    const nextKey = node.key || '';
    const nextName = node.name || '';
    if (row.dataset.id !== nextId) row.dataset.id = nextId;
    if (row.dataset.key !== nextKey) row.dataset.key = nextKey;
    if (row.dataset.name !== nextName) row.dataset.name = nextName;
    const nextDrag = Boolean(node.key);
    if (row.draggable !== nextDrag) row.draggable = nextDrag;
    const interactive = Boolean(node.key || node.isOwner || node.isCaptain || node.groupOnly);
    const nextTab = interactive ? 0 : -1;
    if (row.tabIndex !== nextTab) row.tabIndex = nextTab;
    if (interactive) {
      if (row.getAttribute?.('role') !== 'button') row.setAttribute('role', 'button');
    } else if (row.getAttribute?.('role') != null) {
      row.removeAttribute('role');
    }
    const nextVendor = node.isOwner ? '' : node.displayVendor || node.vendor || '';
    if (row.dataset.displayVendor !== nextVendor) row.dataset.displayVendor = nextVendor;
    const displayName = railDisplayName(node, lang);
    const seatLabel = node.seatInfo ? tr(globalThis.ClaudeSeats.seatName(node.seatInfo.seat), lang) : '';
    const quotaAlert = syncQuotaMark(row, node, lang);
    // 悬停：名字 · 厂商 · 座位；名册和实际在跑的对不上时再加一句；在额度告警里再加一句。
    const nextTitle = [displayName, nextVendor, seatLabel, vendorHint(node, lang), quotaAlert].filter(Boolean).join(' · ');
    if (row.title !== nextTitle) row.title = nextTitle;
    const shortEl = row.querySelector('.m-short');
    if (shortEl) {
      const shortText = shortRailLabel(displayName, node.isOwner, lang);
      if (shortEl.textContent !== shortText) shortEl.textContent = shortText;
    }
    if (node.rank) {
      if (row.dataset.rank !== node.rank) row.dataset.rank = node.rank;
    } else if (row.dataset.rank !== undefined) {
      delete row.dataset.rank;
    }
    const mn = row.querySelector('.mn');
    if (mn) {
      const capTag = node.isCaptain ? tr('主', lang) : node.rank === '副舰长' ? tr(node.rank, lang) : '';
      const mnStamp = `${displayName}\n${capTag}\n${seatLabel}\n${node.seatInfo?.reported}`;
      if (mn.__mnStamp !== mnStamp) {
        mn.__mnStamp = mnStamp;
        const doc = mn.ownerDocument || document;
        mn.replaceChildren();
        const prefix = displayName.match(/^(?:UX|脚本入码|MCP)-(?=\S)/)?.[0];
        if (prefix) {
          const direction = doc.createElement('span');
          direction.className = 'rail-direction';
          direction.textContent = prefix;
          mn.appendChild(direction);
        }
        mn.appendChild(doc.createTextNode(prefix ? displayName.slice(prefix.length) : displayName));
        if (capTag) {
          const tag = doc.createElement('span');
          tag.className = 'tag';
          tag.textContent = capTag;
          mn.appendChild(tag);
        }
        if (seatLabel) {
          const seat = doc.createElement('span');
          seat.className = 'rail-seat' + (node.seatInfo.reported ? '' : ' legacy-seat');
          seat.textContent = seatLabel;
          mn.appendChild(seat);
        }
      }
    }
    const ms = row.querySelector('.ms');
    if (ms) {
      if (node.isOwner && typeof node.railHint === 'string') {
        ms.__railLine = null;
        if (ms.textContent !== node.railHint) ms.textContent = node.railHint;
        if (node.railAsk) {
          if (ms.dataset.state !== 'asking') ms.dataset.state = 'asking';
        } else if (ms.dataset.state !== undefined) {
          delete ms.dataset.state;
        }
      } else {
        fillRailLine(ms, railLine(node, lang, crewCount));
        // 这两种状态在忙闲统计中都算空闲，清单上仍需分别提示。
        const nextState = node.status === '已退出' ? 'exited'
          : node.status === '等你确认' ? 'confirm' : node.state || 'idle';
        if (ms.dataset.state !== nextState) ms.dataset.state = nextState;
      }
    }
    syncAvatar(row.querySelector('svg'), node, lang);
    if (node.isOwner) {
      const glyph = row.querySelector('.mono');
      const you = lang === 'en' ? 'You' : '你';
      if (glyph && glyph.textContent !== you) glyph.textContent = you;
    }
  }

  function renderMemberRows(doc, container, nodes, lang, members) {
    delete container.dataset.rail;
    if (Array.isArray(members) && members.length === 0) {
      container.replaceChildren();
      const hint = doc.createElement('div');
      hint.className = 'empty-members';
      hint.textContent = tr('尚未登记终端成员', lang);
      container.appendChild(hint);
      return;
    }
    reconcile(container, nodes, memberRowKey,
      (node) => createMemberRow(doc, node, lang),
      (row, node) => updateMemberRow(row, node, lang));
  }

  // 左栏画法：负责人一行，往下是书记层，再往下是舰长层。排序和归属仍由 memberGroups 决定。
  function railTiers(cells) {
    const secretaries = [];
    const captains = [];
    for (const cell of cells || []) {
      if (cell?.lead?.rank === '书记') secretaries.push(cell);
      else captains.push(cell);
    }
    return { secretaries, captains };
  }

  // 客户端左栏：一个舰长一格抽屉，格子里是他的舰员；`openId` 是拉开的那一格（一般只拉开一格）。
  // 行还是 `.mrow`，所以头像圈、放大、闪一下这些照旧。
  function renderMemberGroups(doc, container, nodes, lang, members, openId, customOrder) {
    if (Array.isArray(members) && members.length === 0) {
      renderMemberRows(doc, container, nodes, lang, members);
      return;
    }
    const groups = memberGroups(nodes, state.railUsage, customOrder);
    const tiers = railTiers(groups.cells);
    if (container.dataset.rail !== 'tiers') {
      container.replaceChildren();
      container.dataset.rail = 'tiers';
    }

    const setDepth = (row, depth) => {
      if (!groups.deputies.size) {
        if (row.dataset.depth !== undefined) delete row.dataset.depth;
      } else if (row.dataset.depth !== String(depth)) row.dataset.depth = String(depth);
    };
    const updateCell = (el, cell, depth = 0) => {
      if (el.dataset.cap !== cell.id) el.dataset.cap = cell.id;
      const expandable = cell.lead?.rank !== '书记' || cell.crew.length > 0;
      el.classList.toggle('is-standalone', !expandable);
      const open = cell.id === openId || cell.crew.some(n => n.rank === '副舰长' && n.id === openId);
      el.classList.toggle('open', expandable && open);
      const row = el.querySelector('.mrow');
      // 没带人就只写状态；「还没有舰员」那句在拉开的格子里说（书记不带人时不展开空盒）。
      setDepth(row, depth);
      updateMemberRow(row, cell.lead, lang, cell.crew.length, 'lead');
      if (cell.crew.some(n => n.lead)) {
        const line = railLine(cell.lead, lang);
        fillRailLine(row.querySelector('.ms'), {
          status: line.status,
          extra: tr(cell.crew.length === 1 ? '1 位直属成员' : '{n} 位直属成员', lang).replace('{n}', cell.crew.length),
          title: line.title,
        });
      }
      if (expandable) {
        const expanded = String(window.matchMedia?.('(max-width: 719px)').matches
          && !el.parentElement?.closest('.cap-cell') ? !!el.querySelector(':scope > .cap-crew[popover]') : open);
        if (row.getAttribute?.('aria-expanded') !== expanded) row.setAttribute('aria-expanded', expanded);
      } else if (row.getAttribute?.('aria-expanded') != null) {
        row.removeAttribute('aria-expanded');
      }
      const chev = el.querySelector('.cap-chev');
      if (chev && chev.hidden !== !expandable) chev.hidden = !expandable;
      const crewBox = el.querySelector('.cap-crew');
      if (crewBox && crewBox.hidden !== !expandable) crewBox.hidden = !expandable;
      const needEl = el.querySelector('.cap-need');
      const nextNeed = `cap-need ${cell.need}`;
      if (needEl && needEl.className !== nextNeed) needEl.className = nextNeed;
      const inner = el.querySelector('.cap-crew-in');
      if (expandable && !cell.crew.length) {
        const msg = tr('还没有舰员。舰长自己起了舰员，会登记到这里。', lang);
        const existingNone = inner.children.length === 1 && inner.children[0].classList?.contains('cap-none')
          ? inner.children[0] : null;
        if (existingNone) {
          if (existingNone.textContent !== msg) existingNone.textContent = msg;
        } else {
          const none = doc.createElement('div');
          none.className = 'cap-none';
          none.textContent = msg;
          inner.replaceChildren(none);
        }
      } else {
        reconcile(inner, cell.crew, node => (node.lead ? 'lead:' : 'row:') + memberRowKey(node),
          node => {
            if (node.lead) return createCell(groups.deputies.get(node.key), depth + 1);
            const row = createMemberRow(doc, node, lang);
            setDepth(row, depth + 1);
            return row;
          },
          (element, node) => {
            if (node.lead) updateCell(element, groups.deputies.get(node.key), depth + 1);
            else {
              setDepth(element, depth + 1);
              updateMemberRow(element, node, lang);
            }
          });
      }
    };

    const createCell = (cell, depth = 0) => {
      const el = doc.createElement('div');
      el.className = 'cap-cell';
      const row = createMemberRow(doc, cell.lead, lang);
      const need = doc.createElement('span');
      need.className = 'cap-need';
      const chev = doc.createElement('span');
      chev.className = 'cap-chev';
      chev.setAttribute('aria-hidden', 'true');
      row.appendChild(need);
      row.appendChild(chev);
      const crew = doc.createElement('div');
      crew.className = 'cap-crew';
      const inner = doc.createElement('div');
      inner.className = 'cap-crew-in';
      crew.appendChild(inner);
      el.appendChild(row);
      el.appendChild(crew);
      updateCell(el, cell, depth);
      return el;
    };

    const fillLabel = (el, num, title, count) => {
      const stamp = `${num}\n${title}\n${count ?? ''}`;
      if (el.__labelStamp === stamp) return;
      el.__labelStamp = stamp;
      el.replaceChildren();
      const n = doc.createElement('span');
      n.className = 'lv-n';
      n.textContent = String(num);
      const name = doc.createElement('span');
      name.className = 'lv-name';
      name.textContent = title;
      el.append(n, name);
      if (count != null) {
        const b = doc.createElement('b');
        b.textContent = String(count);
        el.append(b);
      }
    };

    const directTier = (parent, key) => [...parent.children].find((node) => node.classList && node.classList.contains('lvl') && node.dataset.tier === key) || null;

    const tierBox = (parent, key) => {
      let lvl = directTier(parent, key);
      if (!lvl) {
        lvl = doc.createElement('div');
        lvl.className = 'lvl';
        lvl.dataset.tier = key;
        const label = doc.createElement('div');
        label.className = 'lv-label';
        const cells = doc.createElement('div');
        cells.className = 'lvl-cells';
        lvl.append(label, cells);
        parent.appendChild(lvl);
      }
      return lvl;
    };

    const dropTier = (parent, key) => {
      const lvl = directTier(parent, key);
      if (lvl) lvl.remove();
    };

    let ownerRow = [...container.children].find((node) => node.classList && node.classList.contains('is-owner'));
    if (groups.owner) {
      if (!ownerRow) {
        ownerRow = createMemberRow(doc, groups.owner, lang);
        container.insertBefore(ownerRow, container.firstChild);
      }
      updateMemberRow(ownerRow, groups.owner, lang);
    } else if (ownerRow) {
      ownerRow.remove();
    }

    const place = (host, cells) => {
      reconcile(host.querySelector(':scope > .lvl-cells'), cells,
        (cell) => cell.id,
        createCell,
        updateCell);
    };

    const captainHeading = lang === 'en' ? (tiers.captains.length === 1 ? 'Captain' : 'Captains') : '舰长';
    if (tiers.secretaries.length) {
      dropTier(container, 'cap');
      const sec = tierBox(container, 'sec');
      fillLabel(sec.querySelector(':scope > .lv-label'), 2, tr('书记', lang));
      place(sec, tiers.secretaries);
      if (tiers.captains.length) {
        const cap = tierBox(sec, 'cap');
        fillLabel(cap.querySelector(':scope > .lv-label'), 3, captainHeading, tiers.captains.length);
        place(cap, tiers.captains);
      } else {
        dropTier(sec, 'cap');
      }
    } else {
      dropTier(container, 'sec');
      if (tiers.captains.length) {
        const cap = tierBox(container, 'cap');
        fillLabel(cap.querySelector(':scope > .lv-label'), 2, captainHeading, tiers.captains.length);
        place(cap, tiers.captains);
      } else {
        dropTier(container, 'cap');
      }
    }
    let loose = container.querySelector(':scope > .unassigned');
    if (groups.unassigned) {
      if (!loose) {
        loose = doc.createElement('div');
        loose.className = 'unassigned';
      }
      if (container.lastElementChild !== loose) container.appendChild(loose);
      reconcile(loose, [groups.unassigned], cell => cell.id, createCell, updateCell);
    } else { loose?.remove(); }
  }

  function postNative(payload) {
    try {
      if (typeof window !== 'undefined' && window.webkit?.messageHandlers?.fleet) {
        window.webkit.messageHandlers.fleet.postMessage(payload);
        return true;
      }
    } catch (_) { /* ignore */ }
    return false;
  }

  function prefersReducedMotion() {
    return typeof window === 'undefined' || !window.matchMedia || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  }

  // 成员坞：鼠标停上去，头像按离鼠标的距离放大，像程序坞。客户端左栏和抽屉共用。
  function attachDock(list) {
    const M = typeof window !== 'undefined' ? window.FleetMotion : null;
    if (!list || !M) return;
    let hover = -1;
    let raf = 0;
    // 合上的格子里的行看不见，不算进放大的邻居里。
    const visibleRows = () => [...list.querySelectorAll('.mrow')]
      .filter(row => !row.closest('.cap-cell:not(.open) > .cap-crew'));
    const apply = () => {
      raf = 0;
      const rows = visibleRows();
      const scales = M.dockScales(rows.length, hover, { radius: 2.4, max: 1.2 });
      rows.forEach((row, i) => row.style.setProperty('--dock', scales[i].toFixed(3)));
    };
    const schedule = () => { if (!raf) raf = requestAnimationFrame(apply); };
    list.addEventListener('pointermove', (ev) => {
      const row = ev.target && ev.target.closest ? ev.target.closest('.mrow') : null;
      const next = row ? visibleRows().indexOf(row) : -1;
      if (next !== hover) { hover = next; schedule(); }
    });
    list.addEventListener('pointerleave', () => {
      if (hover !== -1) { hover = -1; schedule(); }
    });
  }

  // 坞里一个头像停上去时提示里的两行：名字、状态。
  function dockTip(node, lang) {
    return {
      name: tr(node && node.name, lang) || '',
      status: [tr(node && node.status, lang), node && !node.isOwner && node.displayVendor, vendorHint(node, lang)].filter(Boolean).join(' · '),
      state: (node && node.state) || 'idle',
    };
  }

  // 读屏用的名字：坞里没有看得见的文字，名字和状态都在这里。
  function dockLabel(node, lang) {
    const tip = dockTip(node, lang);
    if (!tip.status) return tip.name;
    return `${tip.name}${lang === 'en' ? ', ' : '，'}${tip.status}`;
  }

  function createDockItem(doc, node, lang) {
    const item = doc.createElement('button');
    item.type = 'button';
    item.className = 'dock-item';
    item.appendChild(miniAvatarSvg(doc, node, 20, lang));
    updateDockItem(item, node, lang);
    return item;
  }

  function updateDockItem(item, node, lang) {
    item.dataset.key = node.key || '';
    item.dataset.name = node.name || '';
    item.setAttribute('aria-label', dockLabel(node, lang));
    syncAvatar(item.querySelector('svg'), node, lang);
  }

  // 成员坞那一列头像：只有圈和字。没有成员就什么都不画，坞里没有东西可放，也不放提示文字。
  function renderDockItems(doc, container, nodes, lang, members) {
    if (Array.isArray(members) && members.length === 0) {
      container.replaceChildren();
      return;
    }
    reconcile(container, nodes, memberRowKey,
      (node) => createDockItem(doc, node, lang),
      (item, node) => updateDockItem(item, node, lang));
  }

  // 竖着的程序坞。鼠标到哪个头像近，哪个连同两边的邻居按距离放大，上下让位；
  // 排版位置不动（offsetTop 不受放大影响），只在原位上缩放，所以不会越放越抖。
  // 鼠标停一会儿出提示（名字、状态）；键盘落到头像上直接出。减弱动态时不放大，只留提示。
  function attachDockColumn(list, tipEl, opts) {
    const M = typeof window !== 'undefined' ? window.FleetMotion : null;
    if (!list || !M) return null;
    const o = opts || {};
    const base = o.base || 56;
    const wave = o.wave || { radius: 96, max: 1.5 };
    const magnify = o.magnify !== false && !prefersReducedMotion();
    const tipDelay = o.tipDelay == null ? 220 : o.tipDelay;
    let raf = 0;
    let pointer = null;
    let lastClientX = 0;
    let lastClientY = 0;
    let hover = null;
    let shown = null;
    let tipTimer = 0;

    const items = () => Array.from(list.querySelectorAll('.dock-item'));
    // 指针底下是哪个头像：滚轮滚的时候鼠标没动、头像在动，要按位置重新认。
    const underPointer = () => {
      if (typeof document === 'undefined' || !document.elementFromPoint) return null;
      const hit = document.elementFromPoint(lastClientX, lastClientY);
      const item = hit && hit.closest ? hit.closest('.dock-item') : null;
      return item && list.contains(item) ? item : null;
    };

    function apply() {
      raf = 0;
      const its = items();
      if (!magnify || !its.length) return;
      const centers = its.map((item) => item.offsetTop + item.offsetHeight / 2);
      const scales = M.dockWave(centers, pointer, wave);
      const shifts = M.dockShifts(scales, base, centers, pointer);
      its.forEach((item, index) => {
        item.style.setProperty('--dock', scales[index].toFixed(4));
        item.style.setProperty('--dy', `${shifts[index].toFixed(2)}px`);
      });
    }
    const schedule = () => { if (!raf) raf = requestAnimationFrame(apply); };

    function hideTip() {
      clearTimeout(tipTimer);
      shown = null;
      if (tipEl) tipEl.hidden = true;
    }

    function placeTip() {
      if (!shown || !tipEl) return;
      const top = list.offsetTop + shown.offsetTop - list.scrollTop + shown.offsetHeight / 2;
      tipEl.style.top = `${top}px`;
    }

    function showTip(item) {
      const parts = dockTip(item.__fleetItem, state.lang);
      const nameEl = tipEl.querySelector('b');
      const statusEl = tipEl.querySelector('span');
      if (nameEl) nameEl.textContent = parts.name;
      if (statusEl) {
        statusEl.textContent = parts.status;
        statusEl.className = `s-${parts.state}`;
        statusEl.hidden = !parts.status;
      }
      shown = item;
      placeTip();
      tipEl.hidden = false;
    }

    // 换了一个头像：已经出着的提示马上换过去，没出着的停一会儿再出。
    function hoverTip(item) {
      if (item === hover) return;
      hover = item;
      clearTimeout(tipTimer);
      if (!item || !tipEl) { hideTip(); return; }
      if (shown) { showTip(item); return; }
      tipTimer = setTimeout(() => { if (hover === item) showTip(item); }, tipDelay);
    }

    function trackPointer(ev) {
      lastClientX = ev.clientX;
      lastClientY = ev.clientY;
      const rect = list.getBoundingClientRect();
      pointer = lastClientY - rect.top + list.scrollTop;
    }

    function rest() {
      items().forEach((item) => {
        item.style.setProperty('--dock', '1');
        item.style.setProperty('--dy', '0px');
      });
    }

    list.addEventListener('pointermove', (ev) => {
      list.classList.remove('settling');
      trackPointer(ev);
      hoverTip(ev.target && ev.target.closest ? ev.target.closest('.dock-item') : null);
      schedule();
    });
    list.addEventListener('pointerleave', () => {
      pointer = null;
      hover = null;
      hideTip();
      if (!magnify) return;
      list.classList.add('settling');
      rest();
    });
    // 滚轮滚的时候鼠标没动、头像在动，照旧按鼠标所在的位置重算。
    list.addEventListener('scroll', () => {
      if (pointer != null) {
        trackPointer({ clientX: lastClientX, clientY: lastClientY });
        // 指针底下换了人，提示也跟着换。
        hoverTip(underPointer());
        schedule();
      }
      placeTip();
    }, { passive: true });
    list.addEventListener('focusin', (ev) => {
      const item = ev.target && ev.target.closest ? ev.target.closest('.dock-item') : null;
      hover = item;
      clearTimeout(tipTimer);
      if (item && tipEl) showTip(item); else hideTip();
    });
    list.addEventListener('focusout', () => { hover = null; hideTip(); });

    return {
      // 收回去、重画以后调一次：放大和提示都清掉。
      reset() {
        pointer = null;
        hover = null;
        hideTip();
        list.classList.remove('settling');
        rest();
      },
    };
  }

  const LANG_KEY = 'fleet.lang';

  function loadLang() {
    try {
      return typeof window !== 'undefined' && window.localStorage?.getItem(LANG_KEY) === 'en' ? 'en' : 'zh';
    } catch (_) {
      return 'zh';
    }
  }

  const state = {
    features: {}, mode: null, lang: loadLang(), boardUrl: '', prevBoard: null, board: null,
    members: null, applyWatchRunning: true, readySent: false,
    usage: null, usageUrl: '', usageTimer: null, usageStale: false, usageAt: 0,
    railUsage: {},
    localAnswered: new Map(), pendingDeliveries: [],
    animating: false, eventQueue: [], pollTimer: null, onUpdate: null, onPlayEvent: null,
  };

  function maybeSendReady() {
    if (state.readySent || !state.board) return;
    state.readySent = true;
    const memberCount = Array.isArray(state.members)
      ? state.members.length
      : ((state.board.crew || []).length + (state.board.captain ? 1 : 0));
    const questionCount = (state.board.questions || []).filter((q) => q?.unanswered).length;
    postNative({ type: 'ready', members: memberCount, questions: questionCount });
  }

  // 各窗口是不同的 file 页面，本地存储互不相通。客户端切了语言，经原生再推给抽屉和灵动岛。
  function setLang(lang, silent) {
    state.lang = lang === 'en' ? 'en' : 'zh';
    try { window.localStorage?.setItem(LANG_KEY, state.lang); } catch (_) { /* ignore */ }
    if (state.onUpdate) state.onUpdate();
    if (!silent) postNative({ type: 'setLang', lang: state.lang });
  }

  function applyLang(lang) {
    if ((lang === 'en' ? 'en' : 'zh') === state.lang) return;
    setLang(lang, true);
  }

  function syncLang() {
    const lang = loadLang();
    if (lang !== state.lang) {
      state.lang = lang;
      if (state.onUpdate) state.onUpdate();
    }
  }

  function allowedMember(member) {
    return !(member?.backend === 'codex-desktop' && state.features.codexDesktop === false ||
             member?.backend === 'cursor-desktop' && state.features.cursorDesktop === false ||
             member?.backend === 'gemini-desktop' && state.features.geminiDesktop === false);
  }

  function setFeatures(features) {
    const previous = state.features;
    state.features = features;
    if (previous.codexDesktop !== features.codexDesktop || previous.cursorDesktop !== features.cursorDesktop || previous.geminiDesktop !== features.geminiDesktop) {
      state.usage = null;
    }
    if (previous.quota !== features.quota || previous.tokens !== features.tokens) {
      if (state.usage) state.usage = maskUsage(state.usage);
      scheduleUsage();
    }
    if (previous.modules !== false && features.modules === false) globalThis.FleetModules?.closeUsage();
    if (features && Object.prototype.hasOwnProperty.call(features, 'sessionFlagSide')) {
      globalThis.FleetChat?.setSessionFlagSide?.(features.sessionFlagSide);
    }
    globalThis.FleetClient?.featuresChanged?.(previous, features);
    const hidden = (state.members || []).filter(member => !allowedMember(member));
    if (hidden.length) {
      globalThis.FleetClient?.hideMembers(hidden.map(member => member.key));
      state.members = state.members.filter(allowedMember);
    }
    if (Array.isArray(state.board?.members)) state.board.members = state.board.members.filter(allowedMember);
    state.onUpdate?.();
  }

  function setMembers(members) {
    state.members = Array.isArray(members) ? members.filter(allowedMember) : [];
    if (state.onUpdate) state.onUpdate();
    maybeSendReady();
  }

  function railCounts(usage) {
    const next = {};
    if (!usage || typeof usage !== 'object' || Array.isArray(usage)) return next;
    for (const [key, value] of Object.entries(usage)) {
      const n = Number(value);
      if (key && Number.isFinite(n)) next[key] = n;
    }
    return next;
  }

  function sameCounts(left, right) {
    const keys = Object.keys(left);
    if (keys.length !== Object.keys(right).length) return false;
    return keys.every((key) => left[key] === right[key]);
  }

  // 屏幕边成员栏当天定下的次数。同一天再推同一份就不重画，免得左栏跟着跳。
  function setRailUsage(usage) {
    const next = railCounts(usage);
    if (sameCounts(state.railUsage || {}, next)) return;
    state.railUsage = next;
    if (state.onUpdate) state.onUpdate();
  }

  function setApplyWatch(running) {
    state.applyWatchRunning = Boolean(running);
    if (state.onUpdate) state.onUpdate();
  }

  function deliveryResult(id, status, queuedFor, recipientKey) {
    const item = state.pendingDeliveries.find((d) => d.id === id);
    if (item) item.status = status;
    let alreadyVisible = false;
    if (id && recipientKey && status === 'delivered' && !item?.leftBoard) {
      const key = deliveryKey(recipientKey, id);
      alreadyVisible = state.board?.chat?.some(c => c?.from === '负责人' && c.deliveryId === id && c.recipientKey === recipientKey);
      if (alreadyVisible) {
        visibleDirectReceipts.add(key);
      } else if (!item) {
        incomingDirectReceipts.add(key);
        if (incomingDirectReceipts.size > chatWindowSize) {
          incomingDirectReceipts.delete(incomingDirectReceipts.values().next().value);
        }
      }
      if (item) {
        item.recipientKey = recipientKey;
        item.direct = true;
      }
    }
    if (typeof window !== 'undefined' && typeof window.__onFleetDeliveryResult === 'function') {
      window.__onFleetDeliveryResult(id, status, queuedFor);
    }
    if (item && alreadyVisible) state.pendingDeliveries = state.pendingDeliveries.filter(p => p !== item);
    if (state.onUpdate) state.onUpdate();
  }

  async function drainEventQueue() {
    if (state.animating) return;
    state.animating = true;
    try {
      while (state.eventQueue.length > 0) {
        const batch = state.eventQueue.splice(0, state.eventQueue.length);
        const plan = planPlayback(batch, 5);
        if (plan.jump || state.features.messageMotion === false || prefersReducedMotion() || !state.onPlayEvent) {
          if (state.onUpdate) state.onUpdate();
          continue;
        }
        for (const ev of plan.play) await state.onPlayEvent(ev);
        if (state.onUpdate) state.onUpdate();
      }
    } finally {
      state.animating = false;
    }
  }

  function receiveBoard(data) {
    if (!data || typeof data !== 'object') return;
    syncLang();
    if (Array.isArray(data.members)) data.members = data.members.filter(allowedMember);
    for (const q of (data.questions || [])) {
      if (q?.qid && q.answer) state.localAnswered.delete(q.qid);
    }
    const chat = Array.isArray(data.chat) ? data.chat : [];
    const ids = new Set(chat.filter(c => c?.from === '负责人' && c.deliveryId && c.recipientKey)
      .map(c => deliveryKey(c.recipientKey, c.deliveryId)));
    visibleDirectReceipts = new Set([...ids].filter(key => visibleDirectReceipts.has(key) || incomingDirectReceipts.has(key)));
    incomingDirectReceipts.clear();
    const texts = new Set(chat.filter(c => !c?.deliveryId).map(c => c?.text));
    state.pendingDeliveries = state.pendingDeliveries.filter(p => {
      if (p.status === 'sending') return true; // The native callback still owns its draft.
      if (p.leftBoard) return false;
      const key = deliveryKey(p.recipientKey, p.id);
      if (p.direct && p.status === 'delivered') {
        if (!ids.has(key)) return true;
        visibleDirectReceipts.add(key);
        return false;
      }
      // Older native clients and untracked failures can retire their local bubble.
      // Their text never supplies a status to a journal row.
      return !ids.has(key) && !texts.has(p.text)
        && !deliveryReceiptPrefixes.some(prefix => texts.has(prefix + p.text))
        && !texts.has(`（没送到，对方正忙）${p.text}`)
        && !texts.has(`（没送到，对方框里有没发出的字）${p.text}`);
    });
    const diff = diffBoards(state.prevBoard, data);
    state.prevBoard = data;
    state.board = data;
    if (state.onUpdate) state.onUpdate();
    maybeSendReady();
    if (diff.length > 0) {
      state.eventQueue.push(...diff);
      drainEventQueue();
    }
  }

  function fetchOnce() {
    if (!state.boardUrl || typeof fetch !== 'function') return;
    const url = state.boardUrl;
    const management = url.endsWith('/api/board') && globalThis.BoardRequest;
    const nativeManagement = management && globalThis.webkit?.messageHandlers?.boardRequest;
    const reader = management ? management.fetch : fetch;
    reader(url, { cache: 'no-store' })
      .then((res) => { if (!res.ok) throw new Error('bad'); return res.json(); })
      .then(data => { if (url === state.boardUrl) receiveBoard(data); })
      .catch(() => { if (!nativeManagement && url === state.boardUrl) postNative({ type: 'fetchBoard', url }); });
  }

  function setBoard(url, usageUrl) {
    const trimmed = String(url || '').replace(/\/+$/, '');
    const previous = state.boardUrl;
    state.boardUrl = (!trimmed || trimmed.endsWith('/api/board') || trimmed.endsWith('.json')) ? trimmed : `${trimmed}/api/board`;
    if (previous !== state.boardUrl) {
      visibleDirectReceipts.clear();
      incomingDirectReceipts.clear();
      for (const p of state.pendingDeliveries) p.leftBoard = true;
      state.onBoardChange?.();
    }
    state.usageUrl = usageUrlFor(state.boardUrl, state.mode, usageUrl);
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
    if (state.boardUrl) {
      fetchOnce();
      state.pollTimer = setInterval(fetchOnce, 3000);
    }
    scheduleUsage();
  }

  function wantsUsage() {
    return state.features.quota !== false || state.features.tokens !== false;
  }

  function maskUsage(data) {
    return { ...data, quota: state.features.quota === false ? null : data.quota,
             quota_alerts: state.features.quota === false ? null : data.quota_alerts,
             tokens: state.features.tokens === false ? null : data.tokens };
  }

  function scheduleUsage() {
    if (state.usageTimer) { clearInterval(state.usageTimer); state.usageTimer = null; }
    if (state.usageUrl && wantsUsage()) {
      fetchUsageOnce();
      state.usageTimer = setInterval(fetchUsageOnce, 5000);
    }
  }

  // 额度和实时 token 只有客户端显示。抽屉和灵动岛不取，省得三个窗口每 5 秒各敲一次服务。
  function usageUrlFor(boardUrl, mode, explicit) {
    if (mode === 'drawer' || mode === 'island') return '';
    if (explicit) return String(explicit);
    return boardUrl.endsWith('/api/board') ? boardUrl.replace(/\/api\/board$/, '/api/usage') : '';
  }

  // 额度和实时 token：跟看板同一个服务，另一个口。取不到就留着上一份，标成旧数据。
  const USAGE_STALE_MS = 15000;

  // 上一份放了多久算旧：三次取数（15 秒）都没换过。还没取到过不算。
  function usageStaled(lastAt, now) {
    if (!(lastAt > 0)) return false;
    return (now == null ? Date.now() : now) - lastAt > USAGE_STALE_MS;
  }

  function fetchUsageOnce() {
    if (!wantsUsage() || !state.usageUrl || typeof fetch !== 'function') return;
    // 取之前先看上一份是不是放久了。网页和原生都取不到时没有人来回话，只能靠时间判。
    if (state.usage && !state.usageStale && usageStaled(state.usageAt)) {
      state.usageStale = true;
      if (state.onUpdate) state.onUpdate();
    }
    fetch(state.usageUrl, { cache: 'no-store' })
      .then((res) => { if (!res.ok) throw new Error('bad'); return res.json(); })
      .then((data) => receiveUsage(data))
      .catch(() => { if (wantsUsage()) postNative({ type: 'fetchUsage', url: state.usageUrl }); });
  }

  function receiveUsage(data) {
    if (!data || typeof data !== 'object') return;
    state.usageStale = false;
    state.usage = wantsUsage() ? maskUsage(data) : null;
    state.usageAt = Date.now();
    if (state.onUpdate) state.onUpdate();
  }

  function receiveTranscript(id, data) {
    if (typeof state.onTranscript === 'function') state.onTranscript(id, data);
  }

  // 组字结束之后，这么短的时间里再来的回车仍算上屏，不算发送。
  const COMPOSE_ENTER_MS = 80;

  // 组字中的回车只上屏。WebKit 在组字结束那一下可能已经把 isComposing 清掉，keyCode 仍是 229。
  function enterCommits(event, stamp) {
    if (!event || event.key !== 'Enter' || event.shiftKey) return false;
    if (event.isComposing || stamp?.composing) return false;
    const code = Number(event.keyCode || event.which || 0);
    if (code === 229) return false;
    const now = Number(stamp?.now);
    const endedAt = Number(stamp?.endedAt);
    if (Number.isFinite(now) && Number.isFinite(endedAt) && endedAt > 0 && now - endedAt < COMPOSE_ENTER_MS) return false;
    return true;
  }

  const compositions = new WeakMap();
  function afterComposition(input, action) {
    const pending = compositions.get(input);
    if (!pending) return false;
    pending.add(action);
    return true;
  }

  // Patch siblings on either side without detaching the live text editor.
  function replaceAround(live, marker) {
    const source = marker.parentNode;
    while (live.previousSibling) live.previousSibling.remove();
    while (live.nextSibling) live.nextSibling.remove();
    while (marker.previousSibling) live.before(source.firstChild);
    while (marker.nextSibling) live.after(source.lastChild);
  }

  function bindEnterToSend(input, submit, now) {
    if (!input || typeof input.addEventListener !== 'function' || typeof submit !== 'function') return;
    const clock = typeof now === 'function' ? now : () => Date.now();
    const stamp = { composing: false, endedAt: 0 };
    input.addEventListener('compositionstart', () => { stamp.composing = true; compositions.set(input, new Set()); });
    input.addEventListener('compositionend', () => {
      stamp.composing = false;
      stamp.endedAt = clock();
      const pending = compositions.get(input);
      compositions.delete(input);
      if (pending?.size) setTimeout(() => pending.forEach(action => action()), 0);
    });
    input.addEventListener('keydown', (event) => {
      if (!enterCommits(event, { composing: stamp.composing, endedAt: stamp.endedAt, now: clock() })) return;
      if (event && typeof event.preventDefault === 'function') event.preventDefault();
      submit();
    });
  }

  const Fleet = {
    SVG_NS, providerFace, shortRailLabel, tr, canonRole, conclusionHuman, diffBoards, planPlayback, memberView, memberGroups, memberColumnItems, railTiers, railLine, renderMemberGroups, clientHeading,
    shownVendor, shownModelOf, modelText, vendorHint, LIVE_FIELDS, SWAP_REASONS, swapReason,
    parseQuestionOptions, deliveryKey, deliveryStageApplies, buildTimeline, formatTimeShort, ...time, svgEl, renderSvgAvatar,
    miniAvatarSvg, syncAvatar, renderMemberRows, renderDockItems, dockTip, dockLabel, reconcile, postNative,
    prefersReducedMotion, attachDock, attachDockColumn, state,
    COMPOSE_ENTER_MS, enterCommits, bindEnterToSend, afterComposition, replaceAround,
    setFeatures, setMembers, setRailUsage, setApplyWatch, setBoard, refreshBoard: fetchOnce, setLang, applyLang, syncLang, receiveBoard, receiveUsage, receiveTranscript, deliveryResult,
    usageUrlFor, usageStaled,
  };

  if (typeof exports === 'object' && typeof module !== 'undefined') {
    exports.diffBoards = diffBoards;
    exports.planPlayback = planPlayback;
    exports.memberView = memberView;
    exports.memberGroups = memberGroups;
    exports.setRailUsage = setRailUsage;
    exports.memberColumnItems = memberColumnItems;
    exports.railTiers = railTiers;
    exports.railLine = railLine;
    exports.shortRailLabel = shortRailLabel;
    exports.clientHeading = clientHeading;
    exports.shownVendor = shownVendor;
    exports.shownModelOf = shownModelOf;
    exports.modelText = modelText;
    exports.vendorHint = vendorHint;
    exports.LIVE_FIELDS = LIVE_FIELDS;
    exports.parseQuestionOptions = parseQuestionOptions;
    exports.buildTimeline = buildTimeline;
    exports.reconcile = reconcile;
    exports.syncAvatar = syncAvatar;
    exports.renderDockItems = renderDockItems;
    exports.dockTip = dockTip;
    exports.dockLabel = dockLabel;
    exports.USAGE_STALE_MS = USAGE_STALE_MS;
    exports.usageStaled = usageStaled;
    exports.usageUrlFor = usageUrlFor;
    exports.COMPOSE_ENTER_MS = COMPOSE_ENTER_MS;
    exports.enterCommits = enterCommits;
    exports.bindEnterToSend = bindEnterToSend;
    exports.Fleet = Fleet;
  }
  if (typeof window !== 'undefined') {
    window.Fleet = Fleet;
    window.addEventListener?.('storage', (ev) => { if (ev.key === LANG_KEY) syncLang(); });
  }
})();
