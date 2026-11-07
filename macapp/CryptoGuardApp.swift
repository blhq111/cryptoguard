// CryptoGuard macOS shell.
//
// A thin native window around the local console. It does not reimplement any
// product logic: it starts the Python service on a free loopback port, waits for
// its health endpoint, then loads it in a WKWebView. Everything the research
// console does stays in one place (the Python app), so the desktop build cannot
// drift from the browser build.
//
// Failure is shown, not hidden: if the interpreter or the service cannot start,
// the window displays the actual command and the captured stderr instead of a
// blank page.

import Cocoa
import WebKit

// ---------------------------------------------------------------- configuration

struct AppConfig {
    let python: String
    let projectRoot: String
    let dbPath: String?

    static func load() -> AppConfig {
        // 1. bundled config written at build time
        if let url = Bundle.main.url(forResource: "app-config", withExtension: "json"),
           let data = try? Data(contentsOf: url),
           let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            let python = (object["python"] as? String) ?? "/usr/bin/python3"
            let root = (object["projectRoot"] as? String) ?? FileManager.default.currentDirectoryPath
            return AppConfig(python: python, projectRoot: root, dbPath: object["dbPath"] as? String)
        }
        // 2. environment override, useful when running the binary directly
        let env = ProcessInfo.processInfo.environment
        return AppConfig(
            python: env["CRYPTOGUARD_PYTHON"] ?? "/usr/bin/python3",
            projectRoot: env["CRYPTOGUARD_ROOT"] ?? FileManager.default.currentDirectoryPath,
            dbPath: env["CRYPTOGUARD_DB_PATH"]
        )
    }
}

// ------------------------------------------------------------------- the server

final class ServerController {
    private(set) var port: Int = 0
    private var process: Process?
    private let config: AppConfig
    private let logURL: URL
    private var logHandle: FileHandle?

    init(config: AppConfig) {
        self.config = config
        let logs = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/CryptoGuard", isDirectory: true)
        try? FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
        self.logURL = logs.appendingPathComponent("server.log")
    }

    var command: String {
        "\(config.python) -m cryptoguard serve --port \(port)"
    }

    /// Bind port 0 to let the kernel choose, read it back, then release it.
    /// A tiny race remains between release and the child's bind; retrying the
    /// whole start is cheaper than holding a socket across process launch.
    private static func freePort() -> Int {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return 8787 }
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        addr.sin_port = 0
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        let bound = withUnsafeMutablePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, len) }
        }
        guard bound == 0 else { return 8787 }
        _ = withUnsafeMutablePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { getsockname(fd, $0, &len) }
        }
        return Int(UInt16(bigEndian: addr.sin_port))
    }

    func start() throws {
        port = ServerController.freePort()
        let src = (config.projectRoot as NSString).appendingPathComponent("src")

        var env = ProcessInfo.processInfo.environment
        env["PYTHONPATH"] = src
        env["PYTHONUNBUFFERED"] = "1"
        if let db = config.dbPath { env["CRYPTOGUARD_DB_PATH"] = db }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: config.python)
        proc.arguments = ["-m", "cryptoguard", "serve", "--port", String(port)]
        proc.currentDirectoryURL = URL(fileURLWithPath: config.projectRoot)
        proc.environment = env

        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        logHandle = try? FileHandle(forWritingTo: logURL)
        if let handle = logHandle { proc.standardOutput = handle; proc.standardError = handle }

        try proc.run()
        process = proc
    }

    func waitUntilHealthy(timeout: TimeInterval = 25) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        let url = URL(string: "http://127.0.0.1:\(port)/api/health")!
        while Date() < deadline {
            if let process, !process.isRunning { return false }
            var done = false
            var healthy = false
            var request = URLRequest(url: url)
            request.timeoutInterval = 2
            let task = URLSession.shared.dataTask(with: request) { data, response, _ in
                if let http = response as? HTTPURLResponse, http.statusCode == 200, data != nil {
                    healthy = true
                }
                done = true
            }
            task.resume()
            let spin = Date().addingTimeInterval(0.4)
            while !done && Date() < spin {
                RunLoop.current.run(until: Date().addingTimeInterval(0.05))
            }
            if healthy { return true }
            Thread.sleep(forTimeInterval: 0.25)
        }
        return false
    }

    func stop() {
        process?.terminate()
        let deadline = Date().addingTimeInterval(4)
        while let p = process, p.isRunning, Date() < deadline {
            Thread.sleep(forTimeInterval: 0.1)
        }
        if let p = process, p.isRunning { kill(p.processIdentifier, SIGKILL) }
        try? logHandle?.close()
    }

    func logTail() -> String {
        guard let text = try? String(contentsOf: logURL, encoding: .utf8) else { return "(无日志)" }
        return String(text.suffix(1200))
    }
}

// --------------------------------------------------------------------- the app

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var server: ServerController!
    private var titleObservation: NSKeyValueObservation?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let config = AppConfig.load()
        server = ServerController(config: config)
        buildWindow()

        do {
            try server.start()
        } catch {
            showFailure(reason: "无法启动 Python 服务：\(error.localizedDescription)")
            return
        }

        if server.waitUntilHealthy() {
            loadConsole()
        } else {
            showFailure(reason: "服务在 25 秒内未通过健康检查。")
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        server?.stop()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    // ---------------------------------------------------------------- window

    private func buildWindow() {
        let frame = NSRect(x: 0, y: 0, width: 1320, height: 880)
        window = NSWindow(
            contentRect: frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "CryptoGuard · 本地研究台"
        window.titlebarAppearsTransparent = true
        window.minSize = NSSize(width: 980, height: 640)
        window.center()
        window.setFrameAutosaveName("CryptoGuardMainWindow")

        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        webView = WKWebView(frame: frame, configuration: configuration)
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        webView.autoresizingMask = [.width, .height]
        window.contentView = webView

        titleObservation = webView.observe(\.title, options: [.new]) { [weak self] _, change in
            guard let title = change.newValue as? String, !title.isEmpty else { return }
            self?.window.title = title
        }

        buildMenu()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func buildMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于 CryptoGuard", action: #selector(showAbout), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "重新载入", action: #selector(reload), keyEquivalent: "r")
        appMenu.addItem(withTitle: "在浏览器中打开", action: #selector(openInBrowser), keyEquivalent: "o")
        appMenu.addItem(withTitle: "打开日志", action: #selector(openLog), keyEquivalent: "l")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        NSApp.mainMenu = mainMenu
    }

    // ---------------------------------------------------------------- actions

    private func loadConsole() {
        let url = URL(string: "http://127.0.0.1:\(server.port)/")!
        webView.load(URLRequest(url: url))
    }

    @objc private func reload() {
        if webView.url == nil { loadConsole() } else { webView.reload() }
    }

    @objc private func openInBrowser() {
        NSWorkspace.shared.open(URL(string: "http://127.0.0.1:\(server.port)/")!)
    }

    @objc private func openLog() {
        let logs = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/CryptoGuard")
        NSWorkspace.shared.open(logs)
    }

    @objc private func showAbout() {
        let alert = NSAlert()
        alert.messageText = "CryptoGuard 本地研究台"
        alert.informativeText = """
        本地只读研究、风险审查与模拟。没有真实下单、转账、签名或授权能力。
        服务地址：http://127.0.0.1:\(server?.port ?? 0)/
        """
        alert.runModal()
    }

    private func showFailure(reason: String) {
        let log = server?.logTail() ?? "(无日志)"
        let html = """
        <html><head><meta charset="utf-8"><style>
        body{background:#0b0d11;color:#e6e9ef;font:14px -apple-system,"PingFang SC",sans-serif;padding:36px;line-height:1.7}
        code{background:#151922;padding:2px 6px;border-radius:4px;color:#4fd1c5}
        pre{background:#0f131a;border:1px solid #232a36;border-radius:8px;padding:14px;overflow:auto;color:#9aa4b2;font-size:12px;max-height:340px}
        h1{font-size:18px;margin:0 0 12px}
        .hint{color:#9aa4b2}
        </style></head><body>
        <h1>无法启动本地服务</h1>
        <p>\(reason)</p>
        <p class="hint">尝试执行的命令：<br><code>\(server?.command ?? "")</code></p>
        <p class="hint">项目路径需要指向包含 <code>src/cryptoguard</code> 的目录，且 Python 版本需 ≥ 3.11。</p>
        <p class="hint">服务日志：</p><pre>\(log.replacingOccurrences(of: "<", with: "&lt;"))</pre>
        </body></html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }
}

// ----------------------------------------------------------------- entry point

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
