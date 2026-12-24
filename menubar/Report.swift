// The report window. It draws status/report.json, which the background refresh writes: display text and
// fractions, already worked out (claude_api_cost/dashboard.py, `document`). Plain native views: no web
// view, so nothing in it can run code or go online. All text is shown as it is (verbatim), never
// interpreted.

import AppKit
import SwiftUI

struct ReportDocument: Decodable, Equatable {
    struct Hero: Decodable, Equatable { let label, value, sub: String; let notes: [String] }
    struct Tile: Decodable, Equatable { let label, value, caption: String }
    struct AxisLine: Decodable, Equatable { let text: String; let at: Double }
    struct Bar: Decodable, Equatable { let tip: String; let h: Double; let peak, tick: String?; let today: Bool? }
    struct Daily: Decodable, Equatable { let title: String; let columns: [String]; let rows: [[String]] }
    struct Chart: Decodable, Equatable { let title, label: String; let axis: [AxisLine]; let bars: [Bar]; let table: Daily }
    struct Row: Decodable, Equatable { let cells: [String]; let share: Double?; let flags: [String]? }
    struct Table: Decodable, Equatable { let title: String; let columns: [String]; let rows: [Row] }
    struct Cycle: Decodable, Equatable {
        let title, badge, sub: String
        let chart: Chart
        let tables: [Table]
        let empty: String
        let warnings: [String]
    }

    let version: Int
    let generated_at: Double
    let title, sub: String
    let hero: Hero
    let tiles: [Tile]
    let cycles: [Cycle]
    let footer, warnings: [String]

    static let maxBytes = 500_000  // dashboard.MAX_DOCUMENT

    /// nil if it is missing, too large, or not a report this version understands.
    static func read(_ url: URL) -> ReportDocument? {
        guard let file = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? file.close() }
        guard let data = try? file.read(upToCount: maxBytes + 1), data.count <= maxBytes,
              let doc = try? JSONDecoder().decode(ReportDocument.self, from: data), doc.version == 1 else { return nil }
        return doc
    }
}

final class ReportModel: ObservableObject {
    @Published var document: ReportDocument?
    /// Set when the background job has stopped updating the figures.
    @Published var stale: String?
}

private let accent = Color(nsColor: .controlAccentColor)
private let line = Color(nsColor: .separatorColor)

private struct Card<Content: View>: View {
    @ViewBuilder let content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 10) { content }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(line, lineWidth: 1))
    }
}

private struct ChartView: View {
    let chart: ReportDocument.Chart
    // Not written `@State`: from the macOS 27 SDK that is a macro, whose compiler plug-in comes with Xcode
    // but not with the Command Line Tools, which Homebrew builds with. SwiftUI treats this the same.
    private let hovered = State<Int?>(initialValue: nil)
    private let height: CGFloat = 170, left: CGFloat = 54, top: CGFloat = 20, bottom: CGFloat = 22

    var body: some View {
        GeometryReader { g in
            let slot = max(g.size.width - left, 1) / CGFloat(max(chart.bars.count, 1))
            ZStack(alignment: .topLeading) {
                ForEach(chart.axis.indices, id: \.self) { i in
                    let y = top + height * (1 - fraction(chart.axis[i].at))
                    Rectangle().fill(line).frame(width: max(g.size.width - left, 0), height: 1).offset(x: left, y: y)
                    label(chart.axis[i].text).frame(width: left - 8, alignment: .trailing).offset(y: y - 7)
                }
                ForEach(chart.bars.indices, id: \.self) { i in column(i, slot) }
            }
        }
        .frame(height: top + height + bottom)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(Text(verbatim: chart.label))
    }

    private func fraction(_ v: Double) -> CGFloat { v.isFinite ? CGFloat(min(max(v, 0), 1)) : 0 }

    private func label(_ text: String) -> some View {
        Text(verbatim: text).font(.system(size: 11).monospacedDigit()).foregroundStyle(.secondary).lineLimit(1).fixedSize()
            .accessibilityHidden(true)
    }

    private func column(_ i: Int, _ slot: CGFloat) -> some View {
        let bar = chart.bars[i]
        let h = bar.h > 0 ? max(height * fraction(bar.h), 1) : 0
        return ZStack(alignment: .bottom) {
            Color.clear
            UnevenBar(radius: 4).fill(accent.opacity(hovered.wrappedValue == i ? 0.7 : 1))
                .frame(width: min(24, max(slot - 4, 1)), height: h)
        }
        .frame(width: slot, height: height)
        .contentShape(Rectangle())
        .onHover { inside in
            if inside { hovered.wrappedValue = i } else if hovered.wrappedValue == i { hovered.wrappedValue = nil }
        }
        .help(Text(verbatim: bar.tip))
        .accessibilityElement()
        .accessibilityLabel(Text(verbatim: bar.tip))
        .overlay(alignment: .bottom) {
            if let peak = bar.peak { label(peak).foregroundStyle(.primary).offset(y: -h - 3) }
        }
        .overlay(alignment: .bottom) {
            if let tick = bar.tick { label(tick).fontWeight(bar.today == true ? .bold : .regular).offset(y: 20) }
        }
        .offset(x: left + CGFloat(i) * slot, y: top)
    }
}

/// Rounded at the top, square on the baseline.
private struct UnevenBar: Shape {
    let radius: CGFloat
    func path(in r: CGRect) -> Path {
        let c = min(radius, r.width / 2, r.height)
        var p = Path()
        p.move(to: CGPoint(x: r.minX, y: r.maxY))
        p.addLine(to: CGPoint(x: r.minX, y: r.minY + c))
        p.addQuadCurve(to: CGPoint(x: r.minX + c, y: r.minY), control: CGPoint(x: r.minX, y: r.minY))
        p.addLine(to: CGPoint(x: r.maxX - c, y: r.minY))
        p.addQuadCurve(to: CGPoint(x: r.maxX, y: r.minY + c), control: CGPoint(x: r.maxX, y: r.minY))
        p.addLine(to: CGPoint(x: r.maxX, y: r.maxY))
        p.closeSubpath()
        return p
    }
}

private struct TableView: View {
    let columns: [String]
    let rows: [ReportDocument.Row]

    var body: some View {
        let meter = rows.contains { $0.share != nil }
        Grid(alignment: .trailing, horizontalSpacing: 16, verticalSpacing: 7) {
            GridRow {
                ForEach(columns.indices, id: \.self) { i in
                    Text(verbatim: columns[i]).foregroundStyle(.secondary).gridColumnAlignment(i == 0 ? .leading : .trailing)
                    if i == 0 && meter { Color.clear.frame(height: 1).gridCellUnsizedAxes(.vertical).accessibilityHidden(true) }
                }
            }
            .font(.system(size: 12))
            ForEach(rows.indices, id: \.self) { r in
                Divider()
                GridRow { cells(rows[r], meter) }.font(.system(size: 13).monospacedDigit())
            }
        }
    }

    @ViewBuilder private func cells(_ row: ReportDocument.Row, _ meter: Bool) -> some View {
        ForEach(row.cells.indices, id: \.self) { i in
            if i == 0 {
                Text(verbatim: row.cells[0]).fontWeight(.medium).lineLimit(2).frame(maxWidth: 320, alignment: .leading)
                    .help(Text(verbatim: row.cells[0]))
                if meter { share(row.share ?? 0) }
            } else if i == row.cells.count - 1, let flags = row.flags {
                VStack(alignment: .trailing, spacing: 1) {
                    Text(verbatim: row.cells[i])
                    ForEach(flags.indices, id: \.self) { Text(verbatim: flags[$0]).font(.system(size: 11)).foregroundStyle(.orange) }
                }
            } else {
                Text(verbatim: row.cells[i]).fixedSize()
            }
        }
    }

    private func share(_ v: Double) -> some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(accent.opacity(0.15))
                Capsule().fill(accent).frame(width: g.size.width * (v.isFinite ? min(max(v, 0), 1) : 0))
            }
        }
        .frame(minWidth: 80, maxWidth: .infinity).frame(height: 8)
        .accessibilityHidden(true)
    }
}

struct ReportContent: View {
    let doc: ReportDocument
    let stale: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: doc.title).font(.system(size: 22, weight: .semibold)).accessibilityAddTraits(.isHeader)
                secondary(doc.sub)
                if let stale { warning(stale) }
            }
            Card {
                VStack(alignment: .leading, spacing: 4) {
                    secondary(doc.hero.label)
                    Text(verbatim: doc.hero.value).font(.system(size: 44, weight: .semibold)).minimumScaleFactor(0.5).lineLimit(1)
                    secondary(doc.hero.sub)
                    ForEach(doc.hero.notes.indices, id: \.self) { warning(doc.hero.notes[$0]) }
                }
            }
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 190), spacing: 12, alignment: .top)], spacing: 12) {
                ForEach(doc.tiles.indices, id: \.self) { i in
                    Card {
                        VStack(alignment: .leading, spacing: 4) {
                            secondary(doc.tiles[i].label)
                            Text(verbatim: doc.tiles[i].value).font(.system(size: 22, weight: .semibold))
                            Text(verbatim: doc.tiles[i].caption).font(.system(size: 12)).foregroundStyle(.secondary)
                        }
                    }
                    .accessibilityElement(children: .combine)
                }
            }
            ForEach(doc.cycles.indices, id: \.self) { cycle(doc.cycles[$0]) }
            VStack(alignment: .leading, spacing: 4) {
                ForEach(doc.footer.indices, id: \.self) { Text(verbatim: doc.footer[$0]).foregroundStyle(.secondary) }
                ForEach(doc.warnings.indices, id: \.self) { warning(doc.warnings[$0]) }
            }
            .font(.system(size: 12)).padding(.top, 12)
        }
        .textSelection(.enabled)
        .padding(20)
        .frame(maxWidth: 1040, alignment: .leading)
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder private func cycle(_ c: ReportDocument.Cycle) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 8) {
                Text(verbatim: c.title).font(.system(size: 18, weight: .semibold)).accessibilityAddTraits(.isHeader)
                Text(verbatim: c.badge).font(.system(size: 12)).foregroundStyle(.secondary)
                    .padding(.horizontal, 8).padding(.vertical, 2).overlay(Capsule().strokeBorder(line))
            }
            secondary(c.sub)
        }
        .padding(.top, 18)
        Card {
            heading(c.chart.title)
            ChartView(chart: c.chart)
            DisclosureGroup {
                TableView(columns: c.chart.table.columns,
                          rows: c.chart.table.rows.map { .init(cells: $0, share: nil, flags: nil) })
                    .frame(maxWidth: 420).padding(.top, 6)
            } label: { secondary(c.chart.table.title) }
        }
        ForEach(c.tables.indices, id: \.self) { i in
            Card { heading(c.tables[i].title); TableView(columns: c.tables[i].columns, rows: c.tables[i].rows) }
        }
        if !c.empty.isEmpty { Card { secondary(c.empty) } }
        ForEach(c.warnings.indices, id: \.self) { warning(c.warnings[$0]) }
    }

    private func heading(_ t: String) -> some View {
        Text(verbatim: t).font(.system(size: 13, weight: .semibold)).foregroundStyle(.secondary).accessibilityAddTraits(.isHeader)
    }
    private func secondary(_ t: String) -> some View { Text(verbatim: t).font(.system(size: 13)).foregroundStyle(.secondary) }
    private func warning(_ t: String) -> some View { Text(verbatim: t).font(.system(size: 13)).foregroundStyle(.orange) }
}

private struct ReportWindowView: View {
    @ObservedObject var model: ReportModel
    var body: some View {
        if let doc = model.document {
            ScrollView { ReportContent(doc: doc, stale: model.stale) }.background(Color(nsColor: .windowBackgroundColor))
        } else {
            Text(verbatim: model.stale ?? "The report appears here after the next refresh, within a minute.")
                .foregroundStyle(.secondary).padding(40).frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

/// The one report window. While it is open the app has a Dock icon and is in the app switcher.
final class ReportWindow: NSObject, NSWindowDelegate {
    private let file: URL
    private let model = ReportModel()
    private var window: NSWindow?
    private var shown: Date?

    private let staleNote: () -> String?

    /// `staleNote` says so when the background job has stopped updating the figures.
    init(file: URL, staleNote: @escaping () -> String?) {
        self.file = file
        self.staleNote = staleNote
    }

    func show() {
        if window == nil {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 960, height: 760),
                             styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
            w.title = "Claude API Cost"
            w.contentMinSize = NSSize(width: 620, height: 400)
            w.isReleasedWhenClosed = false
            w.contentView = NSHostingView(rootView: ReportWindowView(model: model))
            w.delegate = self
            w.center()
            w.setFrameAutosaveName("Report")
            window = w
            NSApp.mainMenu = Self.menus()
        }
        load()
        NSApp.setActivationPolicy(.regular)
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    /// The standard shortcuts (⌘C, ⌘A, ⌘W, ⌘M, ⌘Q) come from the menus.
    private static func menus() -> NSMenu {
        let bar = NSMenu()
        func add(_ title: String, _ items: [(String, Selector, String)]) {
            let menu = NSMenu(title: title)
            for (name, action, key) in items { menu.addItem(withTitle: name, action: action, keyEquivalent: key) }
            let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
            item.submenu = menu
            bar.addItem(item)
        }
        add("Claude API Cost", [("Hide Claude API Cost", #selector(NSApplication.hide(_:)), "h"),
                                ("Quit Claude API Cost", #selector(NSApplication.terminate(_:)), "q")])
        add("Edit", [("Copy", #selector(NSText.copy(_:)), "c"), ("Select All", #selector(NSText.selectAll(_:)), "a")])
        add("Window", [("Close", #selector(NSWindow.performClose(_:)), "w"),
                       ("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m")])
        return bar
    }

    /// Bring an open window up to date. Does nothing while it is closed or minimised.
    func refresh() {
        if let window, window.isVisible { load() }
    }

    /// Read the file again if it has changed.
    private func load() {
        let note = staleNote()
        if model.stale != note { model.stale = note }
        let changed = (try? FileManager.default.attributesOfItem(atPath: file.path))?[.modificationDate] as? Date
        if changed != nil && changed == shown && model.document != nil { return }
        let doc = ReportDocument.read(file)
        if doc != model.document { model.document = doc }
        shown = changed
    }

    func windowDidBecomeKey(_ notification: Notification) { load() }

    func windowWillClose(_ notification: Notification) {
        shown = nil
        model.document = nil
        NSApp.setActivationPolicy(.accessory)
    }
}
