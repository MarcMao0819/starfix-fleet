import Foundation

public enum DemoMarker {
    public static let fileName = ".starfix-demo"
    public static let contents = "starfix-demo-v1\n"
}

public enum DemoPorts {
    public static let protectedRange = 8765...8795
    public static let reserved: Set<Int> = [8765, 8766, 8767, 8769, 8770, 8781]

    public static func next(after start: Int, reserved reservedPorts: Set<Int> = reserved, isFree: (Int) -> Bool) -> Int? {
        guard (1...65535).contains(start) else { return nil }
        for port in start..<min(start + 20, 65536) {
            if !protectedRange.contains(port) && !reservedPorts.contains(port) && isFree(port) {
                return port
            }
        }
        return nil
    }
}
