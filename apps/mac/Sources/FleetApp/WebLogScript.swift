import WebKit

enum WebLogScript {
    /// 只把报错文字和位置送过桥。对象不展开，避免把页面数据写进日志。
    static let source = """
    (function () {
      if (window.__fleetWebLog) return;
      window.__fleetWebLog = true;
      function post(kind, message, file, line) {
        try {
          window.webkit.messageHandlers.fleet.postMessage({
            type: "webError",
            kind: String(kind || ""),
            message: String(message == null ? "" : message).slice(0, 2000),
            file: String(file || "").slice(0, 500),
            line: (line | 0)
          });
        } catch (e) {}
      }
      function textOf(value) {
        if (typeof value === "string") return value;
        if (value instanceof Error) return value.message || "";
        return "";
      }
      window.addEventListener("error", function (event) {
        post("error", event && event.message, event && event.filename, event && event.lineno);
      });
      window.addEventListener("unhandledrejection", function (event) {
        var reason = event && event.reason;
        var file = (reason && reason.fileName) || "";
        var line = (reason && reason.lineNumber) || 0;
        var message = textOf(reason);
        post("rejection", message || "未处理的拒绝", file, line);
      });
      var original = console.error;
      console.error = function () {
        try { original.apply(console, arguments); } catch (e) {}
        var parts = [];
        for (var i = 0; i < arguments.length; i++) {
          var piece = textOf(arguments[i]);
          if (piece) parts.push(piece);
        }
        if (parts.length) post("console", parts.join(" "), "", 0);
      };
    })();
    """

    static func install(on controller: WKUserContentController) {
        let script = WKUserScript(source: source, injectionTime: .atDocumentStart, forMainFrameOnly: false)
        controller.addUserScript(script)
    }

    /// 只在隔离实例设了 STARFIX_WEB_LOG_PROBE 时挂上，用来核对系统日志。
    static func installProbe(on controller: WKUserContentController) {
        let script = WKUserScript(source: probe, injectionTime: .atDocumentEnd, forMainFrameOnly: true)
        controller.addUserScript(script)
    }

    private static let probe = """
    (function () {
      if (window.__fleetWebLogProbe) return;
      window.__fleetWebLogProbe = true;
      setTimeout(function () {
        console.error("探针控制台 token=probevalue");
        Promise.reject(new Error("探针拒绝 token=probevalue"));
        setTimeout(function () { throw new Error("探针错误 0123456789abcdeffedcba9876543210"); }, 0);
        for (var n = 0; n < 100; n++) {
          (function (i) {
            setTimeout(function () { throw new Error("探针连发 " + i); }, 0);
          })(n);
        }
      }, 200);
    })();
    """
}
