import Foundation
import FleetCore

enum DiagnosticDelivery {
    enum Failure: Error {
        case network, rejected(Int), tooLarge, encoding
        func reason(_ lang: String) -> String {
            switch self {
            case .network: L("连不上更新服务，请检查网络和本地网络权限。", "Check the network connection and local network permission.", lang)
            case .tooLarge: L("诊断太大", "The report exceeds the size limit.", lang)
            case .encoding: L("诊断文件生成失败。", "The report could not be prepared.", lang)
            case let .rejected(code): L("更新服务未接收诊断（\(code)）。", "The update service did not accept the report (\(code)).", lang)
            }
        }
    }

    static func endpoint(_ address: String?) -> URL? {
        guard let address, let manifest = UpdateLocation.manifestURL(from: address),
              var parts = URLComponents(url: manifest, resolvingAgainstBaseURL: false),
              parts.user == nil, parts.password == nil else { return nil }
        parts.path = "/diag"
        return parts.url
    }

    private final class NoRedirect: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }

    static func send(_ report: DiagnosticReport, to url: URL) async throws(Failure) {
        guard let data = try? JSONEncoder().encode(report) else { throw .encoding }
        guard data.count <= 1024 * 1024 else { throw .tooLarge }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForResource = 15
        config.httpShouldSetCookies = false
        config.urlCredentialStorage = nil
        let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let response: URLResponse
        do { (_, response) = try await session.upload(for: request, from: data) }
        catch { throw .network }
        guard let http = response as? HTTPURLResponse else { throw .network }
        if http.statusCode == 413 { throw .tooLarge }
        guard http.statusCode == 201 else { throw .rejected(http.statusCode) }
    }
}
