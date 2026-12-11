# Gemini 桌面版会话（本地 MCP 链路）

通过本地 MCP 服务 `Starfix`（默认安装于 `~/.local/share/starfix-mcp`），Gemini 桌面版可在不抢前台焦点、不模拟按键轮询的前提下，与 Starfix 收发任务、上报进度、回传交付文件并同步忙闲状态。

## 部署本地 MCP 服务

运行控制脚本可将服务端与控制脚本安装到 `~/.local/share/starfix-mcp` 并自动赋予可执行权限：

```sh
python3 scripts/sessions/starfix_mcp_ctl.py install
```

在 Gemini 桌面版「设置 → Local MCP」中将启动命令指向 `~/.local/share/starfix-mcp/starfix-mcp`（或 `starfix_mcp_server.py`）即可完成挂载。

## 登记与新建成员

可在「新建舰长 / 新建舰员 → 在桌面版里开 → Gemini」直接创建，或在「导入舰队 → Gemini 桌面版」中导入已有会话；也可以使用命令行登记：

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/fleet-member.py add \
  --key gem --name "Gemini 舰长" --role captain --gemini-desktop \
  --agent-session "$SESSION_ID" --cwd "$WORK_DIR" --execution-location local
```

删除成员时传入 `--stop` 会一并清理该会话尚未被认领的排队任务：

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/fleet-member.py remove --stop gem
```

## 修改工作文件夹

成员建好以后，Gemini 桌面版成员的工作文件夹可以改：打开这位成员的对话页，点右上角的 ⋯，菜单里「工作文件夹」一行显示当前目录，点它会弹出系统的选文件夹框，选好就保存。别的成员类型没有这一项。菜单下面那句小字是提醒：Gemini 自己能不能读写这个文件夹，要在 Gemini 设置里连接这个文件夹（或它的上层文件夹）。Starfix 只管登记和派活，不碰 Gemini 桌面版自己的配置。

也可以用命令行：

```sh
FLEET_HOME="$FLEET_DIR" python3 scripts/fleet-member.py set gem --cwd "$NEW_WORK_DIR"
```

目录必须已经存在，否则报「工作目录不存在，请重新选择文件夹」，登记保持原样；存的是绝对路径。改的同时会更新本地 MCP 会话元数据里的 `cwd`（`starfix_mcp_ctl.register_session`）。之后新派的活带新目录；已经在 `inbox/` 里排队、还没被认领的活保持派发时写进去的目录，不会跟着改——要让它们用新目录，先撤回再重发。

## 队列状态、回执与撤回

- **发话与回执**：发话写入本地队列 `inbox/`，回执先记为「已排队」，本地 `dispatch.log` 以 `via=gemini-desktop` 记录。当 Gemini 会话调用 `wait_for_task` 锁定任务进入 `inflight/` 后，回执自动升级为「已送到会话」。
- **撤回**：任务仍在 `inbox/` 未被认领时，把纸飞机拖回输入框或运行 `fleet-member.py recall <投递号>` 可原样撤回原文；已被 `wait_for_task` 认领后不再撤回。
- **长轮询心跳与租约回收**：`wait_for_task` 默认最长等待 20 秒，空载超时返回 `idle_retry` 心跳避免客户端超时报错；`report_progress` 会续期任务锁定租约，超时未续期的任务自动退回 `inbox/`；`complete_task` 将结果与交付文件落入 `done/` 或 `failed/` 并同步至成员对话页。

[English](gemini-desktop.en.md)
