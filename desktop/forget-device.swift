// forget-device.swift -- macOS: "Forget This Device" for one of our boards, through System Settings > Bluetooth.
//
//   swift forget-device.swift "HILmac c3"            # forget it
//   swift forget-device.swift "HILmac c3" --dry-run  # find the row and open its sheet, press nothing destructive
//   swift forget-device.swift --list                 # paired device rows as the pane shows them
//
// blueutil --unpair is a no-op on current macOS (see docs/macos-sdl.md and docs/desktop/findings-macos.md), so this
// drives the Settings pane the way a person would: find the device row whose name is exactly <name>, press its (i)
// button, press "Forget This Device…", then press the confirmation. Only names starting with "HIL" are accepted, so
// it can't forget a keyboard or mouse by mistake.
//
// Uses the native Accessibility API: on macOS 27 the sheet's buttons carry their labels only in AXDescription /
// AXAttributedDescription, which System Events and JXA don't return. Needs Accessibility for the program that runs
// it (the terminal, editor, or the launchd agent's binary), a logged-in unlocked session, and the Settings window
// on the current Space -- Accessibility can't see windows on another Space.
//
// Exit: 0 forgotten (or dry run found it), 1 refused, 2 UI didn't behave as expected, 3 not trusted, 4 not paired.
import AppKit
import ApplicationServices
import IOBluetooth

let settingsID = "com.apple.systempreferences"
let paneURL = "x-apple.systempreferences:com.apple.BluetoothSettings"

func attr(_ e: AXUIElement, _ a: String) -> AnyObject? {
    var v: CFTypeRef?
    return AXUIElementCopyAttributeValue(e, a as CFString, &v) == .success ? v : nil
}
func role(_ e: AXUIElement) -> String { attr(e, "AXRole") as? String ?? "" }
func children(_ e: AXUIElement) -> [AXUIElement] { (attr(e, "AXChildren") as? [AXUIElement]) ?? [] }
/// Everything a person would read as the element's label.
func label(_ e: AXUIElement) -> String {
    for a in ["AXTitle", "AXDescription", "AXValue"] {
        if let s = attr(e, a) as? String, !s.isEmpty { return s }
    }
    if let s = attr(e, "AXAttributedDescription") as? NSAttributedString, !s.string.isEmpty { return s.string }
    return ""
}
func flatten(_ e: AXUIElement, into out: inout [AXUIElement]) {
    out.append(e)
    for c in children(e) { flatten(c, into: &out) }
}
func press(_ e: AXUIElement) -> Bool { AXUIElementPerformAction(e, kAXPressAction as CFString) == .success }

/// The app's windows. macOS 27.3's System Settings answers AXWindows with an empty list (27.2 didn't) while its
/// AXChildren, AXMainWindow and AXFocusedWindow still give the window, so fall back to those, without duplicates.
func windows(_ app: AXUIElement) -> [AXUIElement] {
    if let ws = attr(app, "AXWindows") as? [AXUIElement], !ws.isEmpty { return ws }
    var out: [AXUIElement] = children(app).filter { role($0) == "AXWindow" }
    for a in ["AXMainWindow", "AXFocusedWindow"] {
        if let v = attr(app, a), CFGetTypeID(v) == AXUIElementGetTypeID() {
            let w = v as! AXUIElement
            if !out.contains(where: { CFEqual($0, w) }) { out.append(w) }
        }
    }
    return out
}

func waitFor<T>(_ seconds: Double, _ probe: () -> T?) -> T? {
    let end = Date().addingTimeInterval(seconds)
    repeat {
        if let v = probe() { return v }
        Thread.sleep(forTimeInterval: 0.25)
    } while Date() < end
    return nil
}

func die(_ code: Int32, _ msg: String) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(code)
}

func pairedNamed(_ n: String) -> Bool {
    ((IOBluetoothDevice.pairedDevices() as? [IOBluetoothDevice]) ?? []).contains { $0.name == n }
}

// -- arguments
var args = Array(CommandLine.arguments.dropFirst())
let dryRun = args.contains("--dry-run")
let listOnly = args.contains("--list")
args.removeAll { $0.hasPrefix("--") }
if !listOnly && args.count != 1 { die(1, "usage: forget-device.swift <name> [--dry-run] | --list") }
let name = args.first ?? ""
if !listOnly && !name.hasPrefix("HIL") { die(1, "refusing: \(name) is not one of ours (name must start with HIL)") }

if !AXIsProcessTrusted() {
    die(3, "not trusted for Accessibility: allow this terminal/editor (or the agent's binary) in System Settings > Privacy & Security > Accessibility")
}

// -- open the Bluetooth pane and find its window
NSWorkspace.shared.open(URL(string: paneURL)!)
guard let app = waitFor(10, { NSRunningApplication.runningApplications(withBundleIdentifier: settingsID).first }) else {
    die(2, "System Settings didn't start")
}
let ax = AXUIElementCreateApplication(app.processIdentifier)

/// Paired-device rows: the pane flattens each one to StaticText(name), StaticText(status), Button(i).
struct Row { let name: String; let status: String; let info: AXUIElement }
func rows() -> [Row] {
    var out: [Row] = []
    for w in windows(ax) {
        var flat: [AXUIElement] = []
        for c in children(w) where role(c) != "AXSheet" { flatten(c, into: &flat) }  // not an open info sheet's fields
        for i in 0..<max(0, flat.count - 2)
        where role(flat[i]) == "AXStaticText" && role(flat[i + 1]) == "AXStaticText" && role(flat[i + 2]) == "AXButton" {
            out.append(Row(name: label(flat[i]), status: label(flat[i + 1]), info: flat[i + 2]))
        }
    }
    return out
}
// The pane fills in after the window appears; wait until the rows stop changing.
var seen = -1
let found = waitFor(10) { () -> [Row]? in
    let r = rows()
    defer { seen = r.count }
    return (!r.isEmpty && r.count == seen) ? r : nil
}
guard let all = found else {
    die(2, "no device rows in the Bluetooth pane (window on another Space? screen locked?)")
}

if listOnly {
    for r in all { print("\(r.name)\t\(r.status)") }
    exit(0)
}

let matches = all.filter { $0.name == name }
if matches.isEmpty || !pairedNamed(name) { die(4, "not paired: \(name)") }
if matches.count > 1 { die(1, "refusing: \(matches.count) rows named \(name)") }
let row = matches[0]
print("found: \(row.name) (\(row.status))")

// -- (i) -> sheet -> "Forget This Device…"
func sheetButtons() -> [AXUIElement] {
    var out: [AXUIElement] = []
    for w in windows(ax) {
        for s in children(w) where role(s) == "AXSheet" {
            var flat: [AXUIElement] = []
            flatten(s, into: &flat)
            out += flat.filter { role($0) == "AXButton" }
        }
    }
    return out
}
func button(_ prefix: String, in buttons: () -> [AXUIElement], wait: Double = 5) -> AXUIElement? {
    waitFor(wait) { buttons().first { label($0).hasPrefix(prefix) } }
}
func closeSheet() { if let done = button("Done", in: sheetButtons, wait: 1) { _ = press(done) } }

if !press(row.info) { die(2, "couldn't press the (i) button for \(name)") }
guard let forget = button("Forget This Device", in: sheetButtons) else {
    closeSheet()
    die(2, "the info sheet for \(name) has no Forget This Device button; buttons: \(sheetButtons().map(label))")
}
if dryRun {
    print("dry run: would press \(label(forget))")
    closeSheet()
    exit(0)
}
if !press(forget) { closeSheet(); die(2, "couldn't press Forget This Device") }

// -- confirmation: an alert (sheet on the window, or its own dialog) with a "Forget Device" button
func alertButtons() -> [AXUIElement] {
    var out: [AXUIElement] = []
    for w in windows(ax) {
        var flat: [AXUIElement] = []
        flatten(w, into: &flat)
        out += flat.filter { role($0) == "AXButton" }
    }
    return out
}
guard let confirm = button("Forget Device", in: alertButtons) else {
    let seen = alertButtons().map(label).filter { !$0.isEmpty }
    die(2, "no Forget Device confirmation appeared; buttons now: \(seen)")
}
let confirmLabel = label(confirm)
// On macOS 27.3 the press can report an error although it worked: the alert closes under it. The paired list
// decides, not the press's result.
let pressed = press(confirm)

// -- check the system's paired list (what blueutil reads): the pane keeps showing the row for a while afterwards
if waitFor(10, { pairedNamed(name) ? nil : true }) == nil {
    die(2, pressed ? "pressed \(confirmLabel) but \(name) is still paired" : "couldn't press \(confirmLabel)")
}
print("forgot: \(name)")
