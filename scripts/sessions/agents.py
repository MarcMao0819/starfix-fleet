"""One record per coding agent.

Adding a vendor is this record plus a reader. Send scripts still use their own
checks until the captain says to read these fields.
"""

import json
import os
import shlex
from dataclasses import dataclass
from pathlib import Path

from fleet_roster import launch_family, launch_words
from sessions.live_vendor import model_word
from vendor_label import codex_options, family


@dataclass(frozen=True)
class Agent:
    key: str
    resume: frozenset
    process: str
    record: str
    busy: str
    transcript: str
    prompt: str
    queue: str
    submit: str
    quota: str
    handoff: str
    reset_command: str = "/clear"
    default_context_window: int = 200_000


AGENTS = {
    "claude": Agent(
        key="claude",
        resume=frozenset({"--resume", "-r"}),
        process="命令名是 claude，或由 node、bun、python 包一层再调起",
        record="本机 Claude 项目目录下的会话记录",
        busy="读它自己写在会话记录里的忙闲",
        transcript="按行追加的会话记录",
        prompt="行首提示符",
        queue="干活时可以排队，要调用方声明",
        submit="回车送出",
        quota="不从它的本地记录读额度，只走舰队的额度配置",
        handoff="会话记录里这一轮写出的用量",
    ),
    "codex": Agent(
        key="codex",
        resume=frozenset({"resume"}),
        process="命令名是 codex，或名字以 codex- 开头",
        record="本机 Codex 会话目录里的 rollout 记录",
        busy="看记录尾部这一轮是开始还是结束",
        transcript="按行追加的会话记录",
        prompt="行首提示符，空着时有一行占位说明",
        queue="干活时不排队，除非调用方声明",
        submit="回车送出",
        quota="最新一份会话记录里的额度快照，没有再看舰队额度配置",
        handoff="会话记录里的用量事件",
        reset_command="/new",
        default_context_window=200_000,
    ),
    "cursor-agent": Agent(
        key="cursor-agent",
        resume=frozenset({"--resume"}),
        process="命令名是 cursor-agent，或 cursor-crew 包一层",
        record="按工作目录对上的项目目录里，每段聊天一份记录",
        busy="有一轮正在跑的子进程算在干活；窗口还在但进程没了算闲着",
        transcript="按行追加的会话记录",
        prompt="输入框在它自己的窗口里",
        queue="发送脚本还没按这家接上",
        submit="回车送出",
        quota="没有接到看板上的额度来源",
        handoff="没有接到看板上的交接用量",
        reset_command="/clear",
        default_context_window=200_000,
    ),
    "agy": Agent(
        key="agy",
        resume=frozenset({"--conversation"}),
        process="命令名是 agy，或路径里带 antigravity-cli 的 antigravity。桌面应用不算",
        record="每段对话一个库，忙闲看总表里它自己记的运行状态",
        busy="总表说在跑就是在干活，说停了就是闲着；在跑时再看最后一步是不是在等确认",
        transcript="对话库里的步骤",
        prompt="输入框在它自己的窗口里",
        queue="发送脚本还没按这家接上",
        submit="回车送出",
        quota="没有接到看板上的额度来源",
        handoff="对话库里的用量记录",
        reset_command="/clear",
        default_context_window=1_000_000,
    ),
    "opencode": Agent(
        key="opencode",
        resume=frozenset({"--session", "-s"}),
        process="命令名是 opencode",
        record="一份总库，里面按会话号分行",
        busy="会话行上的忙碌时间和闲下来的时间；还有没答完的提问就算等你确认",
        transcript="总库里的会话消息",
        prompt="竖线后面的输入行，空着时能看到命令提示",
        queue="干活时可以排队",
        submit="回车送出",
        quota="会话行里有这一次的用量，没有单独的额度接口接到看板上",
        handoff="没有接到看板上的交接用量",
        reset_command="/new",
        default_context_window=200_000,
    ),
    "kimi": Agent(
        key="kimi",
        resume=frozenset({"--session"}),
        process="命令名是 kimi。这台机器没装，认法按文档。",
        record="每个会话一份事件流，在它自己的数据目录里",
        busy="锁还在，或一轮开了没结束，就是在干活。出现还没回答的提问，是等你确认。",
        transcript="事件流里的用户的话和模型的话",
        prompt="输入框在它自己的窗口里",
        queue="文档没写清干活时能不能排队",
        submit="回车送出",
        quota="用量写在每一轮的事件里，没有接到看板上",
        handoff="没有接到看板上的交接用量",
        reset_command="/new",
        default_context_window=256_000,
    ),
    "zcode": Agent(
        key="zcode",
        resume=frozenset({"--session", "--resume"}),
        process="命令名是 zcode。这台机器没装，认法按公开资料。",
        record="一份总库，里面按会话号分行",
        busy="模型这条还没有完成时间，就是在干活。提问还没答完，是等你确认。",
        transcript="总库里的会话消息",
        prompt="输入框在它自己的窗口里",
        queue="资料没写清干活时能不能排队",
        submit="回车送出",
        quota="用量写在回合记录里，没有接到看板上",
        handoff="没有接到看板上的交接用量",
        reset_command="/new",
        default_context_window=200_000,
    ),
    "dsh": Agent(
        key="dsh",
        resume=frozenset({"--session", "--resume"}),
        process="命令是 dsh cli。dsh-cc、dshline、codsh 启动的也算这一家，会话目录相同才认。",
        record="默认目录是 DSH_HOME 下的 sessions；没设就用家目录里的 .dsh/sessions。DSH_SESSIONS 可以改这一项。",
        busy="一轮开始了还没结束，就是在干活。批准还没定，是等你确认。",
        transcript="明文会话日志里的用户的话和模型的话。压缩文件待装上后核。",
        prompt="输入框在它自己的窗口里",
        queue="文档没写清干活时能不能排队",
        submit="回车送出",
        quota="用量写在回合记录里，没有接到看板上",
        handoff="没有接到看板上的交接用量",
        reset_command="/clear",
        default_context_window=128_000,
    ),
    "gemini": Agent(
        key="gemini",
        resume=frozenset({"--session-id", "--resume"}),
        process="命令名是 gemini",
        record="每个项目一份目录，下面的 chats 里是会话日志。家目录由 GEMINI_CLI_HOME 决定，没设就用家目录里的 .gemini。",
        busy="最后一条还是用户的话，或模型这条还没有用量，就是在干活。工具还在等批准，是等你确认。",
        transcript="日志里用户的话和模型的话",
        prompt="输入框在它自己的窗口里",
        queue="文档没写清干活时能不能排队",
        submit="回车送出",
        quota="用量写在模型这条上，没有单独接到看板上",
        handoff="没有接到看板上的交接用量",
        reset_command="/clear",
        default_context_window=1_000_000,
    ),
}


SEND_NOTE = (
    "发话先别改发送脚本。各家输入框、干活时能不能排队、回车怎么送，都写在上面的配置里。"
    "现在 opencode 干活时可以排队，codex 不行，claude 要调用方声明。"
    "等舰长通知，再让发送脚本改读这份配置。"
)


def resume_flags(vendor):
    return AGENTS[transport_vendor(vendor)].resume


def reset_command(vendor):
    agent = AGENTS.get(transport_vendor(vendor))
    return agent.reset_command if agent else "/clear"


CODEX_PROFILES = {"glm", "minimax"}
VENDOR_ALIASES = {"glm-crew": "glm", "mm-crew": "minimax", "cursor-crew": "cursor-agent",
                  "cursor": "cursor-agent", "neon": "agy"}


def transport_vendor(vendor):
    key = vendor.strip().lower() if isinstance(vendor, str) else None
    key = VENDOR_ALIASES.get(key, key)
    return "codex" if key in CODEX_PROFILES else key


def effective_vendor(vendor, *, model=None, row=None, argv=None):
    """Identify a model provider without consulting a personal config or starting a process."""
    row = row if isinstance(row, dict) else {}
    command = shlex.join(argv) if isinstance(argv, (tuple, list)) else argv
    command = command or row.get("cmd") or ""
    words = launch_words(command)
    executable = Path(words[0]).name if words else ""
    key = vendor or executable or row.get("vendor")
    key = key.strip().lower() if isinstance(key, str) else ""
    key = VENDOR_ALIASES.get(key, key)
    if key not in ("codex", "glm", "minimax"):
        return key
    options = codex_options(command)
    for hint in (model, options.get("model"), options.get("profile"), VENDOR_ALIASES.get(executable),
                 key if key in CODEX_PROFILES else None, row.get("model"), row.get("model_provider"),
                 row.get("vendor_label"), row.get("display_vendor"), row.get("vendor")):
        if isinstance(hint, str) and hint.strip():
            label = family(hint.split()[0])
            if label:
                return label.lower()
    return key


def known_model_window(model):
    """Known model-family window; callers can distinguish the generic fallback."""
    name = model.strip().lower().rsplit("/", 1)[-1] if isinstance(model, str) else ""
    if name.startswith("deepseek-"):
        return {"deepseek-v3": 128_000, "deepseek-v4.1-flash": 1_000_000}.get(name)
    if name.startswith("claude-fable-"):
        return {"claude-fable-5-2[1m]": 1_000_000}.get(name)
    if family(name).lower() in CODEX_PROFILES:
        return 258_400
    if "[1m]" in name or "1m" in name.split("-"):
        return 1_000_000
    if name.startswith("gemini-"):
        return 1_000_000
    if name.startswith(("claude-opus", "claude-sonnet", "claude-haiku")):
        return 200_000
    if name.startswith(("gpt-5", "gpt-4.1", "o3", "o4")):
        return 200_000
    if name.startswith("gpt-6"):
        return 1_000_000
    if name.startswith("kimi-"):
        return 256_000
    return None


def claude_default_model():
    """建成员和通用管家共用默认型号，只返回型号字段。"""
    config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        data = json.loads((config_dir / "settings.json").read_bytes())
    except (OSError, ValueError):
        return ""
    value = data.get("model") if isinstance(data, dict) else None
    return value.strip().casefold() if isinstance(value, str) else ""


def _claude_variant(value):
    """把两种百万窗口后缀统一后再核对型号，别把后缀当成版本号。"""
    if value.endswith("-1m"):
        value = value.removesuffix("-1m") + "[1m]"
    return model_word("claude", value)


def claude_window(model, *, row=None, argv=None):
    """通用管家需要核对启动型号，会话记录可能省略百万窗口标记。"""
    recorded = model.strip().lower() if isinstance(model, str) else ""
    variant = _claude_variant(recorded)
    if variant.removesuffix("[1m]") == "haiku" or variant.startswith("claude-haiku-"):
        return 200_000
    if known_model_window(variant) == 1_000_000:
        return 1_000_000
    row = row or {}
    models = []
    for command in (argv, row.get("resume_argv"), row.get("cmd")):
        if isinstance(command, (list, tuple)) and all(isinstance(word, str) for word in command):
            command = shlex.join(command)
        if launch_family(command) != "claude":
            continue
        explicit = codex_options(command).get("model")
        if explicit:
            models.append(explicit.lower())
    if not models:
        models.append(claude_default_model())

    for value in models:
        name = _claude_variant(value)
        if not name:
            continue
        base = name.removesuffix("[1m]")
        if recorded and not (recorded == base or recorded.startswith(base + "-")
                             or recorded.startswith("claude-" + base + "-")
                             or (base in ("default", "opusplan") and recorded.startswith("claude-"))):
            continue
        if base == "haiku" or base.startswith("claude-haiku-"):
            return 200_000
        if name.endswith("[1m]"):
            return 1_000_000
        if name.startswith(("claude-opus-", "claude-sonnet-")):
            return 200_000
        # 裸别名已匹配，不能再沿用更旧的启动命令推算窗口。
        return None
    return None


def context_percentage(tokens, window):
    if type(tokens) is int and tokens >= 0 and type(window) is int and window > 0:
        return tokens * 100 / window
    return None


def model_context_window(vendor=None, model=None):
    window = known_model_window(model)
    if window is not None:
        return window
    if vendor in CODEX_PROFILES:
        return 258_400
    agent = AGENTS.get(vendor)
    return agent.default_context_window if agent else 200_000
