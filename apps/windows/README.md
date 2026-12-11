# Starfix Windows 指挥台

解压整个 ZIP 后双击 Starfix.exe。默认使用本机用户的 WezTerm、Python 3.9+ 和桌面版 Edge，舰队目录为 `%LOCALAPPDATA%\Starfix\fleet`。安装及验收步骤见同目录《开通说明.html》。只管本机无须启用 SSH。添加其他电脑时，请填写那台电脑实际的 SSH 和看板端口，并在对方主机完成授权。

每位舰员从「打开舰员终端」或同名 CMD 启动。会话中执行 `join.cmd --role crew --name 名称` 可登记角色和名字。日常事项使用包内 scripts/fleet-matter.py，日报放在舰队目录 reports 下。关闭指挥台会停止它的回环服务和 SSH 连接。

保留旧版只读入口。例：`Starfix.exe -board http://127.0.0.1:<本地转发端口> -host-port <对方看板端口>`。运行原有自备脚本主机时使用 `-host -wezterm=false -fleet-home <目录>`。
