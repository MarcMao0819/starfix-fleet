import Foundation

public struct StartupProblem: Error, Equatable, Sendable {
    public var step: String
    public var why: String
    public var remedy: String

    public init(step: String, why: String, remedy: String) {
        self.step = step
        self.why = why
        self.remedy = remedy
    }

    public var diagnostics: String {
        "步骤：\(step)\n原因：\(why)\n怎么办：\(remedy)"
    }
}

public enum StartupProblems {
    public static func scriptsMissing() -> StartupProblem {
        StartupProblem(
            step: "找舰队脚本",
            why: "程序包里没有脚本，也没有另外指定脚本目录。",
            remedy: "重新下载安装包再打开。如果是从源码跑的，先按说明设好脚本目录。"
        )
    }

    public static func tmuxMissing(path: String?) -> StartupProblem {
        let why: String
        if let path, !path.isEmpty {
            why = "设置里的 tmux 路径现在打不开：\(path)。"
        } else {
            why = "这台电脑上还没找到 tmux。"
        }
        return StartupProblem(
            step: "找 tmux",
            why: why,
            remedy: "安装 tmux（可以复制这条命令：\(DependencyCheck.installCommand(for: "tmux"))），或在设置里改成它实际所在的位置，然后重新打开。"
        )
    }

    public static func tableUnreadable(path: String) -> StartupProblem {
        StartupProblem(
            step: "读舰队清单",
            why: "\(path) 不是一份能读的清单。",
            remedy: "打开舰队文件夹，把这份文件改回正确的写法，或先把它挪走。挪走之后重新打开，会建一份空清单。"
        )
    }

    public static func fleetHomeMissing(path: String) -> StartupProblem {
        StartupProblem(
            step: "打开舰队文件夹",
            why: "上次保存的文件夹不在了：\(path)。",
            remedy: "在设置里重新选一个文件夹，或把原来的文件夹放回去，然后重新打开。"
        )
    }

    public static func board(_ error: BoardServerError) -> StartupProblem {
        switch error {
        case .missingCaptain:
            return StartupProblem(
                step: "打开看板",
                why: "清单里还没有舰长。",
                remedy: "先新建一位舰长，或先看演示。"
            )
        case .noAvailablePort(let base):
            return StartupProblem(
                step: "打开看板",
                why: "从端口 \(base) 起，连着试了 20 个端口都打不开。",
                remedy: "退出占着这些端口的程序，然后重新打开。"
            )
        case .startTimeout(let port):
            return StartupProblem(
                step: "打开看板",
                why: "看板服务在端口 \(port) 上没有在限定时间内准备好。",
                remedy: "确认已经安装 Python 3，然后重新打开。若仍不行，把诊断信息留着排查。"
            )
        }
    }

    public static func demoFailed(_ detail: String) -> StartupProblem {
        StartupProblem(
            step: "开始演示",
            why: detail,
            remedy: "先确认 tmux 和 Python 3 都在。演示用的是临时文件夹，失败时会清掉，不会改你自己的舰队。"
        )
    }
}
