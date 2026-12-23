// The report window against the report.json that Python writes (tests/data/report.json). Compiled together
// with menubar/Report.swift. With a folder as the second argument it also draws the report to PNG files
// there, for looking at. It never shows a window.

import AppKit
import SwiftUI

func check(_ ok: Bool, _ what: String) {
    if !ok { FileHandle.standardError.write(Data("FAILED: \(what)\n".utf8)); exit(1) }
}

let fixture = URL(fileURLWithPath: CommandLine.arguments[1])
guard let doc = ReportDocument.read(fixture) else { check(false, "the fixture is read"); exit(1) }
check(doc.cycles.count == 3 && !doc.cycles[2].empty.isEmpty, "three cycles, the last one empty")
let names = doc.cycles.flatMap(\.tables).flatMap(\.rows).map { $0.cells[0] }
check(names.contains("café ☕ 日本語 👩🏽‍💻") && names.contains(#"quotes "and" back\slash"#), "names arrive intact")
check(doc.cycles[0].chart.bars.contains { $0.peak != nil && $0.h > 0 }, "the chart has a tallest day")

let tmp = FileManager.default.temporaryDirectory.appendingPathComponent("report-test-\(getpid()).json")
for (what, data) in [("no file", nil), ("not JSON", Data("{".utf8)), ("another version", Data(#"{"version": 2}"#.utf8)),
                     ("too large", Data(repeating: 32, count: ReportDocument.maxBytes + 1))] {
    if let data { try data.write(to: tmp) }
    check(ReportDocument.read(tmp) == nil, "refused: \(what)")
}
try? FileManager.default.removeItem(at: tmp)

func draw(_ name: String, width: CGFloat, dark: Bool) -> NSBitmapImageRep? {
    let view = NSHostingView(rootView: ReportContent(doc: doc, stale: dark ? "⚠︎ Not updated since 09:00" : nil)
        .frame(width: width).background(Color(nsColor: .windowBackgroundColor)))
    view.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
    view.frame = NSRect(origin: .zero, size: NSSize(width: width, height: view.fittingSize.height))
    let window = NSWindow(contentRect: view.frame, styleMask: .borderless, backing: .buffered, defer: false)
    window.appearance = view.appearance
    window.contentView = view  // never ordered in
    view.layoutSubtreeIfNeeded()
    RunLoop.main.run(until: Date().addingTimeInterval(0.3))
    guard let image = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return nil }
    view.cacheDisplay(in: view.bounds, to: image)
    if CommandLine.arguments.count > 2 {
        let file = URL(fileURLWithPath: CommandLine.arguments[2]).appendingPathComponent("\(name).png")
        try? image.representation(using: .png, properties: [:])?.write(to: file)
    }
    return image
}

_ = NSApplication.shared
for (name, width, dark) in [("light", 960.0, false), ("dark", 960.0, true), ("narrow", 620.0, false)] {
    let image = draw(name, width: width, dark: dark)
    check((image?.size.height ?? 0) > 1500, "\(name): the whole report is laid out")
}
print("report window: ok")
