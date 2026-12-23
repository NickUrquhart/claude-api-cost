// Claude API Cost: menu bar view of your plan's usage limits and this cycle's API-price cost.
//
// It only reads three small JSON files in the data folder's status subfolder: limits.json
// (written by `claude-api-cost statusline` from what Claude Code reports), summary.json and
// report.json (written by the background refresh). It has no network code, and it runs in the
// App Sandbox without the network entitlement, with read-only access to that subfolder
// only, so macOS itself stops it from going online or reading anything else (the usage
// history and settings beside it included). The report window is in Report.swift.

import AppKit

struct LimitWindow {
    let key: String
    let label: String
    let used: Double
    let resetsAt: Date
}

enum Band {
    case good, warning, serious, critical

    init(_ used: Double) {
        switch used {
        case ..<50: self = .good
        case ..<75: self = .warning
        case ..<90: self = .serious
        default: self = .critical
        }
    }

    var colour: NSColor {
        switch self {
        case .good: return .systemGreen
        case .warning: return .systemYellow
        case .serious: return .systemOrange
        case .critical: return .systemRed
        }
    }

    var word: String {
        switch self {
        case .good: return "fine"
        case .warning: return "watch"
        case .serious: return "close to the limit"
        case .critical: return "at or near the limit"
        }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let dataDir: URL
    private lazy var report = ReportWindow(file: dataDir.appendingPathComponent("report.json")) { [weak self] in
        self?.readJSON("summary.json").flatMap { self?.staleNote($0) }
    }
    private var timer: Timer?
    private var shownTitle: NSAttributedString?
    /// When the Mac last woke (or this app started): the background job needs a moment after that.
    private var lastWake = Date()

    override init() {
        // The account's real home folder (inside the sandbox, NSHomeDirectory() is the container).
        let home = String(cString: getpwuid(getuid()).pointee.pw_dir)
        dataDir = URL(fileURLWithPath: home)
            .appendingPathComponent("Library/Application Support/claude-api-cost/status", isDirectory: true)
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false
        statusItem.menu = menu
        statusItem.button?.toolTip = "Claude API Cost"
        refresh()
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(didWake), name: NSWorkspace.didWakeNotification, object: nil)
        // The tolerance lets macOS do this together with other work instead of waking up for it.
        let t = Timer(timeInterval: 20, repeats: true) { [weak self] _ in
            self?.refresh()
            self?.report.refresh()
        }
        t.tolerance = 10
        RunLoop.main.add(t, forMode: .common)
        timer = t
        if CommandLine.arguments.contains("--report") { report.show() }  // started by `claude-api-cost open`
    }

    /// `claude-api-cost open`, or opening the app again, while it is running.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        report.show()
        return false
    }

    /// Closing the report leaves the menu bar item running.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    @objc private func didWake() {
        lastWake = Date()
        refresh()
    }

    // MARK: data

    private func readJSON(_ name: String) -> [String: Any]? {
        guard let data = try? Data(contentsOf: dataDir.appendingPathComponent(name)),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return obj
    }

    /// The cost so far as a multiple of the plan's price (not the projection, which is only there
    /// once enough of the cycle has passed). Older summaries lack ratio_so_far: work it out.
    private func costSoFarRatio(_ s: [String: Any]) -> Double? {
        func number(_ key: String) -> Double? {
            guard let v = (s[key] as? NSNumber)?.doubleValue, v.isFinite, v >= 0, v < 1e12 else { return nil }
            return v
        }
        var ratio = number("ratio_so_far")
        if ratio == nil, let cost = number("cost"), let price = number("plan_usd"), price > 0 { ratio = cost / price }
        guard let r = ratio, r > 0 else { return nil }
        return r
    }

    private func limitWindows() -> (windows: [LimitWindow], updated: Date?) {
        guard let json = readJSON("limits.json") else { return ([], nil) }
        let now = Date()
        var out: [LimitWindow] = []
        for (key, label) in [("five_hour", "5h"), ("seven_day", "7d")] {
            guard let w = json[key] as? [String: Any],
                  let used = (w["used_percentage"] as? NSNumber)?.doubleValue,
                  let resets = (w["resets_at"] as? NSNumber)?.doubleValue else { continue }
            let resetsAt = Date(timeIntervalSince1970: resets)
            if resetsAt > now { out.append(LimitWindow(key: key, label: label, used: used, resetsAt: resetsAt)) }
        }
        let updated = (json["updated_at"] as? NSNumber).map { Date(timeIntervalSince1970: $0.doubleValue) }
        return (out, updated)
    }

    // MARK: menu bar title

    private func refresh() {
        guard let button = statusItem.button else { return }
        let font = NSFont.monospacedDigitSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
        let plain: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: NSColor.labelColor]
        let title = NSMutableAttributedString()
        let (windows, _) = limitWindows()
        if windows.isEmpty {
            if let s = readJSON("summary.json"), let cost = (s["cost"] as? NSNumber)?.doubleValue {
                title.append(NSAttributedString(string: dollars(cost, decimals: 0), attributes: plain))
            } else {
                title.append(NSAttributedString(string: "Claude –", attributes: plain))
            }
        }
        for (i, w) in windows.enumerated() {
            if i > 0 { title.append(NSAttributedString(string: "  ", attributes: plain)) }
            title.append(dot(Band(w.used), font: font))
            title.append(NSAttributedString(string: " \(w.label) \(percent(w.used))", attributes: plain))
        }
        if let shown = shownTitle, shown.isEqual(to: title) { return }  // nothing to redraw
        shownTitle = title
        button.attributedTitle = title
        button.setAccessibilityLabel(windows.isEmpty ? "Claude API cost this cycle: \(title.string)" : windows.map {
            "\($0.label == "5h" ? "5-hour" : "weekly") limit \(percent($0.used)) used, \(Band($0.used).word)"
        }.joined(separator: ", "))
    }

    // MARK: dropdown

    func menuNeedsUpdate(_ menu: NSMenu) {
        refresh()
        menu.removeAllItems()
        let (windows, updated) = limitWindows()
        let font = NSFont.menuFont(ofSize: 0)
        let digits = NSFont.monospacedDigitSystemFont(ofSize: font.pointSize, weight: .regular)

        if windows.isEmpty {
            menu.addItem(info("Usage limits appear after your next Claude Code reply"))
        }
        for w in windows {
            let line = NSMutableAttributedString()
            line.append(dot(Band(w.used), font: digits))
            let name = w.key == "five_hour" ? "5-hour limit" : "Weekly limit"
            line.append(NSAttributedString(
                string: "  \(name): \(percent(w.used)) used · resets \(resetText(w.resetsAt))",
                attributes: [.font: digits, .foregroundColor: NSColor.labelColor]))
            let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            item.attributedTitle = line
            menu.addItem(item)
        }
        if let updated {
            menu.addItem(info("Updated \(timeText(updated)) from Claude Code"))
        }

        if let s = readJSON("summary.json"), let cost = (s["cost"] as? NSNumber)?.doubleValue {
            menu.addItem(.separator())
            let cycle = (s["cycle"] as? String).map { " (\($0))" } ?? ""
            menu.addItem(info("This cycle at API prices: \(dollars(cost, decimals: 2))\(cycle)", primary: true))
            var line = ""
            if let projected = (s["projected"] as? NSNumber)?.doubleValue {
                line = "Projected \(dollars(projected, decimals: 0))"
            }
            if let ratio = costSoFarRatio(s), let plan = s["plan"] as? String {
                line += (line.isEmpty ? "" : " · ") + "\(times(ratio)) your \(plan) so far"
            }
            if !line.isEmpty { menu.addItem(info(line)) }
            if let note = staleNote(s) {
                menu.addItem(.separator())
                menu.addItem(info(note, primary: true))
            }
            // A newer release (the background job checks once a day; this app has no network access).
            if let u = s["update"] as? [String: Any], let v = u["version"] as? String,
               v.range(of: #"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$"#, options: .regularExpression) != nil {
                menu.addItem(.separator())
                let text = (u["state"] as? String) == "failed"
                    ? "Updating to \(v) didn't work. Run: claude-api-cost update"
                    : "Update available: \(v). Run: claude-api-cost update"
                menu.addItem(info("⬆︎ \(text)", primary: true))
            }
        }

        menu.addItem(.separator())
        let open = NSMenuItem(title: "Open Report", action: #selector(openReport), keyEquivalent: "r")
        open.target = self
        menu.addItem(open)
        let quit = NSMenuItem(title: "Quit", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        menu.addItem(quit)
    }

    @objc private func openReport() { report.show() }

    /// The background job rewrites the summary at least every 10 minutes; much older means it stopped
    /// (unless the Mac has only just woken up, and the job hasn't had its turn yet).
    private func staleNote(_ s: [String: Any]) -> String? {
        guard let generated = (s["generated_at"] as? NSNumber)?.doubleValue,
              Date().timeIntervalSince1970 - generated > 20 * 60, Date().timeIntervalSince(lastWake) > 180 else { return nil }
        return "⚠︎ Not updated since \(timeText(Date(timeIntervalSince1970: generated))). Run: claude-api-cost start"
    }

    // MARK: helpers

    private func info(_ text: String, primary: Bool = false) -> NSMenuItem {
        let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        item.attributedTitle = NSAttributedString(string: text, attributes: [
            .font: NSFont.menuFont(ofSize: 0),
            .foregroundColor: primary ? NSColor.labelColor : NSColor.secondaryLabelColor,
        ])
        return item
    }

    private func dot(_ band: Band, font: NSFont) -> NSAttributedString {
        NSAttributedString(string: "●", attributes: [.font: font, .foregroundColor: band.colour])
    }

    private func percent(_ used: Double) -> String { String(format: "%.0f%%", used) }

    private func dollars(_ value: Double, decimals: Int) -> String {
        let f = NumberFormatter()
        f.locale = Locale(identifier: "en_US")  // "$12", as in the report and status line; some regions write "US$12"
        f.numberStyle = .currency
        f.currencyCode = "USD"
        f.maximumFractionDigits = decimals
        f.minimumFractionDigits = decimals
        return f.string(from: NSNumber(value: value)) ?? "$\(value)"
    }

    /// "0.04×", "0.2×", "2.5×", "1,339×": the same digits as the report and the status line
    /// (cycles.fmt_times), enough to tell small ratios apart.
    private func times(_ ratio: Double) -> String {
        let f = NumberFormatter()
        f.locale = Locale(identifier: "en_US")
        f.numberStyle = .decimal
        let digits = ratio < 0.1 ? 2 : (ratio < 10 ? 1 : 0)
        f.minimumFractionDigits = digits
        f.maximumFractionDigits = digits
        f.roundingMode = .halfEven
        return (f.string(from: NSNumber(value: ratio)) ?? String(format: "%.1f", ratio)) + "×"
    }

    private func resetText(_ date: Date) -> String {
        let f = DateFormatter()
        f.dateFormat = Calendar.current.isDate(date, inSameDayAs: Date()) ? "HH:mm" : "EEE HH:mm"
        return f.string(from: date)
    }

    private func timeText(_ date: Date) -> String {
        let f = DateFormatter()
        f.dateFormat = Calendar.current.isDate(date, inSameDayAs: Date()) ? "HH:mm" : "d MMM HH:mm"
        return f.string(from: date)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
