# Fleet 事项
负责人页汇总待定题、提醒和各线事项。左栏负责人旁的数字是尚未作答的题数。每条线的「在跟」统计所有未结事项，等人、卡住和过期是其中的子集。展开先看这三类，点击「其他事项」可查看其余项目。在成员页展开「手上的事」查看本人或其所带线的清单。

## 从成员窗口登记
名册里明确标为 `role=crew` 的舰员可以登记和更新事项。需要负责人决定或留意的事，写请示交舰长。舰员执行提题（含私题）或提醒时，命令会拒绝写入。舰长、副舰长、书记照常使用这些命令。

舰员名下的旧题仍保留原提问人。看板答复、补充、重送和卡片答复只送名册 `captain` 指定的直属上级，不另抄送书记。未指定上级或上级无效时，答案只保存在 Fleet。旧私题的答案仍只记在私题记录里。

在登记过的 iTerm 或本舰队的 tmux 标签执行。命令默认读取 `FLEET_HOME/fleet-table.json`，也可用 `FLEET_TABLE` 指定名册。iTerm 按调用进程的控制终端和会话核准成员，旧窗号核实后会备份名册并改绑。下列命令用脚本目录下的 `fleet-matter.py`，安装包内位于 `Contents/Resources/scripts/`。
```sh
python3 fleet-matter.py 提题 '先核哪一批？' --id count --option 第一批 --option 第二批 --recommend '建议第一批，明天交货'
python3 fleet-matter.py 提题 '这份资料走哪条路？' --option 甲 --option 乙 --private
python3 fleet-matter.py 登记 '复点库存' --id stock --role 仓管 --status 等人 --next 等复核 --due "<月-日>"
python3 fleet-matter.py 更新 stock --status 卡住 --next 等仓管开库
python3 fleet-matter.py 提醒 '明早核库存' --expires "$(date +%F)T18:00"
python3 fleet-matter.py 结事 stock
python3 fleet-matter.py 答复 --limit 20
```
指定编号后重跑同一登记会返回原编号。更新和结事只操作本人成员键下的编号。答复查询输出 JSON 数组，每题一条最近答案，含题号、提问成员、题面、答案、作答时刻和按收件人区分的送达结果。旧看板题另返回原 `qid`，能够还原选项代号时写入 `option`。可用 `--since` 传带时区的 ISO 时间。

负责人离席时（`captain-secretary/tools/away-mode.json` 的 `active` 为 true），看板服务把未答、带选项的题各发一张飞书卡到负责人私聊，离席刚开时把已挂着的题补发。卡上点选和看板上答是同一份答案，先答的算数，另一边显示已答。选项超过二十个的题不发卡，补一次列全选项的文字。卡发不出去或发出后十分钟没人点，补发一次文字；卡已经点了、负责人回来了或题已经答了就不补，下次离席题还没答就接着发。本机要在 `away-card/config.json` 里写明卡片助手目录才会发卡；写了 `python` 的话，必须是存在、可执行的绝对路径，否则不发卡。带 `--private` 的题只发卡，不进看板、答复清单和 `owner.jsonl`，答案只送提问的窗和书记的窗；本机卡片配置缺失或无效、或选项超过二十个时直接报错，题不落盘。

## 从已有看板迁入
在负责人页点「导入事项」，选择已保存的 `board.json`。同目录的「群线」优先，否则使用本舰队的 `captain-secretary/群线/`。同目录可放人工复核好的「事项导入核对.json」。也可直接指定文件和目录。
```sh
python3 fleet-matter.py 导入 --board /path/to/board.json --groups /path/to/群线 --review /path/to/事项导入核对.json
```
导入前先核源数据。群线按已有 gid 去重，原文件没有 gid 时沿用旧看板的算法，对「线名|完整项目名」求 SHA-1，取前十位。清单移除、停跟、状态变化在下次看板请求生效。题用原 qid，跨天保留。核对文件的 `askers` 将旧题号绑定到确切成员键，`lines` 将线绑定到 `member` 和公开岗位名 `name`。群线只绑定清单里唯一对应的舰长。别名可用核对过的舰长键指定。无匹配、重名或设置了 `summaryOnly: true` 的线只展示统计，成员页无明细。未绑定的提问收件人会显示送达失败。拿不准的条目在 `rows` 按编号设置 `{"skip":true}`。人工摘录使用 `{"fingerprint":"…","public":{…}}`，指纹取原条目按键排序、紧凑分隔、UTF-8 不转义的 JSON 的 SHA-256。指纹相同时使用摘录。群线事项按编号保留最近一次核准的摘录。指纹变化时检查整条新原文。干净就显示新内容，再次命中就继续显示旧摘录，行旁标「有更新，待书记核」。悬停可看放行时刻，早期手填的摘录会提示时刻未记。其余类型按原有核对方式处理。明确标了 `skip` 的条目持续挡掉，直到移除这条规则或源条目。

## 书记或舰长放行群线事项

在已设置 `FLEET_HOME` 的终端，从「挡掉」清单复制完整编号。核过业务内容后，用 `--改` 替换触发词和人名，也可用 `--摘录文件` 提交完整的公开摘录。下面的编号和内容仅作示例。

```sh
python3 fleet-matter.py 挡掉
python3 fleet-matter.py 放行 group/sample --改 '注册资料=流程资料' '同事甲=资料岗'
python3 fleet-matter.py 放行 group/sample --摘录文件 ./公开摘录.json
```

摘录文件示例为 `{"project":"盘点流程资料","status":"等人","next":"请资料岗复核"}`。可写 `site`、`dept`、`role`、`project`、`status`、`next`、`due`，值均为文本，必须有非空的项目名 `project`。提供文件时整份采用，再顺序执行替换。仍命中时，终端列出命中的字，保留原核对记录。成功后显示编号和最多 60 字的摘录预览，自动更新负责人页数据。每次写入前在核对文件旁保存一份原样的 `.bak` 备份。

「放过、更新后待再核」单列编号、所属线和命中的字。它们已有可显示的摘录，不计入负责人页底部的隐藏件数。`挡掉 --json` 在原有隐藏条目之后列出带 `reviewPending: true` 和 `matches` 的待再核条目。

## Releasing a group matter (secretaries and captains)

With `FLEET_HOME` set, run `python3 fleet-matter.py withheld` and copy the full group ID. Review the current source, then release a public excerpt using either command below.

```sh
python3 fleet-matter.py release group/sample --replace 'old wording=public wording' 'person=role'
python3 fleet-matter.py release group/sample --excerpt ./excerpt.json
```

An excerpt file supplies the entire public row. Use text values for the group fields listed above and include a nonempty `project`. Replacements apply in order. If any private wording remains, the command lists the matches and leaves the review file intact. A successful change saves a sibling `.bak` copy, atomically updates the review under a lock, syncs the board and prints the ID and up to 60 characters of the excerpt.

After a source edit, clean content appears immediately. If the source triggers review again, the owner sees the last approved excerpt with an update badge. Its tooltip shows the release time when recorded. The secretary’s separate pending-review list includes the ID, line and matched wording. These visible matters are excluded from the hidden count.

## 书记日结
负责人页「各线手上的事」底部显示当前挡掉的件数，件数为零时隐藏。群线、导入跳过项和成员登记或更新的事项合计按编号去重。成员页也会隐藏这些事项。书记可在设置了 `FLEET_HOME` 的终端查看编号、所属线和本次开始挡的时间：

```sh
python3 fleet-matter.py 挡掉
python3 fleet-matter.py 挡掉 --json
```

清单随源条目移除、群线停跟、成员结事或核对放行而更新。旧快照没有逐条时间，升级时用旧快照最后写入时间作为已挡条目的时间。新导入会记住所选看板和核对文件的路径，后续修改在下次读取时生效。早期导入只记住了群线目录。升级时，程序在群线的同级目录及本舰队的各个 `matters-import` 目录核对已保存的摘录指纹。唯一匹配时自动绑定原看板和核对文件；其余情况可在负责人页重新选择原看板。

成员事项也在同一核对文件的 `rows` 中按完整编号（如 `lead/stock`）给出 `fingerprint` 和 `public`。未绑定导入核对文件时，使用 `FLEET_HOME/matters/事项导入核对.json`。被挡的成员版本在成员日志中留下 `held` 记录，可从中取版本指纹；日志不写入该版本正文。更新时可补齐之前被隐去的字段，再按完整新内容判定。

## 文件与送达
所有路径相对 `FLEET_HOME/matters/`。成员命令加锁追加 `<成员键>.jsonl`，每行含 `kind`、本人成员文件内唯一的 `id`、`at` 及业务字段。提题为 `ask`，提醒为 `alert`，登记及更新为 `item`，结事为 `close`。更新行保留完整当前字段。负责人动作由原生客户端加锁追加 `owner.jsonl`。作答行 `answer` 含带来源的题号、答案、投递批次和目标成员，`receipt` 标出同批次逐人的投递结果，`ack` 收起提醒。重送复用原文，已送到和已排队的收件人分别标记，重送时跳过两者。关闭期间未取得回执的目标显示「送达未确认」，可核对后重送。

旧数据单独保存在 `imported/legacy.json`。这是可从源数据重建的原子快照，包含来源、已采用的记录、群线配置和跳过编号。群线目录需在本机持续可读。日报仍从 `reports/` 取；明确给出的题号跨日报共用，同题在日报和负责人页共用答复记录。旧版写入书记会话的答复按原日志和已有日报回执恢复。
