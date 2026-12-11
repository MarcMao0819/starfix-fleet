import Foundation

public enum FleetFolderError: Error, Equatable {
    case pathEmpty
    case pathIsFile
}

public enum FleetFolder {
    public static let defaultDirectoryName = "fleet-data"

    public struct Prepared: Equatable, Sendable {
        public var createdDirectory: Bool
        public var createdTable: Bool

        public init(createdDirectory: Bool, createdTable: Bool) {
            self.createdDirectory = createdDirectory
            self.createdTable = createdTable
        }
    }

    public static func defaultPath(homeDirectory: String) -> String {
        URL(fileURLWithPath: homeDirectory).appendingPathComponent(defaultDirectoryName).path
    }

    public static func prepare(_ path: String, fileManager: FileManager = .default) throws -> Prepared {
        let trimmed = path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw FleetFolderError.pathEmpty }
        var isDirectory: ObjCBool = false
        let exists = fileManager.fileExists(atPath: trimmed, isDirectory: &isDirectory)
        if exists && !isDirectory.boolValue {
            throw FleetFolderError.pathIsFile
        }
        var createdDirectory = false
        if !exists {
            try fileManager.createDirectory(atPath: trimmed, withIntermediateDirectories: true)
            createdDirectory = true
        }
        let table = URL(fileURLWithPath: trimmed).appendingPathComponent("fleet-table.json")
        var createdTable = false
        if !fileManager.fileExists(atPath: table.path) {
            try Data("{}\n".utf8).write(to: table, options: .atomic)
            createdTable = true
        }
        return Prepared(createdDirectory: createdDirectory, createdTable: createdTable)
    }
}
