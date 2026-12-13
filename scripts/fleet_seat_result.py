"""Public operation fields and private human-readable CLI receipts."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Result:
    code: str
    detail: str
    seat: str = None
    reason: str = None
    recovery: str = "none"

    def public(self):
        return dict(code=self.code, seat=self.seat, reason=self.reason, recovery=self.recovery)


def busy(reason, seat=None):
    messages = {"background_task": "原标签挂着后台任务，请先停止监听或后台命令",
                "turn_busy": "等待期内成员未空闲，已保留原座位",
                "state_unknown": "等待期内未空闲或无法核实状态，已保留原座位",
                "draft": "成员有草稿，请先发送或保存",
                "interactive": "成员正在交互，请先完成选择",
                "not_foreground": "原代理未回到前台，已保留原座位",
                "operation_in_progress": "其他迁移或换座正在进行，请稍后重试",
                "scheduled_task": "原会话挂着定时任务，请先记下并删掉，换完再重建"}
    return Result("SKIP_BUSY", messages[reason], seat, reason)


def unsupported(reason):
    return Result("UNSUPPORTED", {"not_claude": "仅支持 Claude 成员",
                                  "unsupported_backend": "终端不支持换座",
                                  "binding_required": "请先核实成员的会话绑定"}[reason], reason=reason)


def failed(reason, seat=None, recovery="none"):
    text = {"pro_unavailable": "读不到第二座位凭据，已保留原座位",
            "binding_changed": "成员绑定已变化",
            "startup_failed": "目标座位启动失败",
            "verification_failed": "座位验收失败",
            "recovery_failed": "座位验收失败，原程序无法启动或恢复未核实"}[reason]
    if recovery == "restored_original":
        text += "；已按原座位续回并核实进程"
    return Result("FAILED", text, seat, reason, recovery)
