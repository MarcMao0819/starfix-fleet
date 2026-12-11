import OSLog

public enum FleetLog {
    public static let subsystem = "org.multi-agent-commander.fleet"
    public static let board = Logger(subsystem: subsystem, category: "board")
    public static let delivery = Logger(subsystem: subsystem, category: "delivery")
    public static let web = Logger(subsystem: subsystem, category: "web")
    public static let webContent = Logger(subsystem: subsystem, category: "webcontent")
    public static let update = Logger(subsystem: subsystem, category: "update")

    /// 传进来的句子已经打过码。标成公开，系统才不会再收成 private，日志里才读得到。
    public static func error(_ logger: Logger, _ message: String) {
        logger.error("\(message, privacy: .public)")
    }
}
