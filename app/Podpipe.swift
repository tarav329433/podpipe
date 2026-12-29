// Podpipe.app - the menu bar button, and the owner of podpipe's permissions.
//
// It holds no logic of its own: everything it does is a ./pods command, so
// whatever can be clicked here can also be scripted.
//
//   click          ./pods on, or ./pods off
//   right-click    a menu (Control-click works too)
//
// It has two more jobs, both described in ./pods under "THE MENU BAR APP":
//   - it keeps "./pods _agent" running, through which commands typed over SSH or
//     in Terminal run as this app's children and so use its permissions
//   - when it starts, usually at login, it runs "./pods _resume"
//
// "./pods login on" starts it with launchd. install.sh builds it as
// engine/Podpipe.app, and finds ./pods from there: two folders up.
//
// The signature is ad hoc, so macOS sees every new build as a new app and asks
// for permission again. install.sh therefore rebuilds only when app/ changes.

import AppKit
import AVFoundation

let root = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
let engine = root.appendingPathComponent("engine")

/// A process that runs ./pods with these arguments. Apple's own Python, because
/// launchd gives us no shell settings that would find another.
func pods(_ arguments: [String]) -> Process {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    process.arguments = [root.appendingPathComponent("pods").path] + arguments
    process.currentDirectoryURL = root
    // Run it here. Without this it would ask us to run it, forever
    process.environment = ProcessInfo.processInfo.environment.merging(["PODS_DIRECT": "1"]) { $1 }
    return process
}

/// One line in engine/app.log, which "./pods log" shows, also over SSH.
func log(_ text: String) {
    FileHandle.standardError.write(Data("\(Date()) app: \(text)\n".utf8))
}

/// The parts of "./pods status --json" used here.
struct Status: Decodable {
    struct Speaker: Decodable {
        let name: String
        let volume: Int
    }
    var capture = false
    var speakers: [Speaker] = []
    var login = "off"
}

final class App: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    var status = Status()
    var working = false           // A command started here has not finished
    var problem: String?          // Output of the last command that failed
    var agentInput: Pipe?         // Held open: _agent ends when it closes
    var seen: [Date?] = []        // See poll()

    func applicationDidFinishLaunching(_ notification: Notification) {
        item.button?.target = self
        item.button?.action = #selector(clicked)
        item.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        draw()
        startAgent()
        // Ask now, in our own name, rather than when the first sound is due. The
        // answer covers podtap, because we are the app responsible for it
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            log("asking for the microphone; sending at login waits for the answer")
        }
        AVCaptureDevice.requestAccess(for: .audio) { allowed in
            log("the microphone is \(allowed ? "allowed" : "refused")")
            DispatchQueue.main.async {
                if allowed {
                    self.run(["_resume"])
                } else {
                    self.problem = "macOS is not letting Podpipe record BlackHole. Turn it on in "
                        + "System Settings > Privacy & Security > Microphone, then quit and reopen Podpipe."
                    self.draw()
                }
            }
        }
        let timer = Timer(timeInterval: 2, repeats: true) { _ in self.poll() }
        timer.tolerance = 1
        RunLoop.main.add(timer, forMode: .common)
    }

    func startAgent() {
        let process = pods(["_agent"])
        let input = Pipe()
        process.standardInput = input
        process.terminationHandler = { _ in
            // It should not stop while we run. The pause avoids a busy loop
            DispatchQueue.main.asyncAfter(deadline: .now() + 5) { self.startAgent() }
        }
        agentInput = input
        try? process.run()
    }

    // MARK: Commands

    /// Run a command in the background. Then show its result in the button, and
    /// in an alert too if it was asked for with a click.
    func run(_ arguments: [String], clicked: Bool = false, then: (() -> Void)? = nil) {
        working = true
        draw()
        let process = pods(arguments)
        let output = Pipe()
        process.standardOutput = output
        process.standardError = output
        DispatchQueue.global().async {
            var text = ""
            var failed = true
            do {
                try process.run()
                text = String(decoding: output.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
                process.waitUntilExit()
                failed = process.terminationStatus != 0
            } catch {
                text = error.localizedDescription
            }
            DispatchQueue.main.async {
                self.working = false
                if failed { log("\(arguments.joined(separator: " ")) failed:\n\(text)") }
                self.problem = failed ? text.trimmingCharacters(in: .whitespacesAndNewlines) : nil
                self.refresh()
                if failed && clicked {
                    self.alert(self.problem ?? "")
                }
                then?()
            }
        }
    }

    func alert(_ text: String) {
        let alert = NSAlert()
        alert.messageText = "podpipe could not do all of that"
        alert.informativeText = text
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }

    // MARK: State

    /// Commands also come from Terminal and SSH, so watch for changes. Asking
    /// ./pods every time would start Python every 2 s for as long as you are
    /// logged in, so look first at whether the files that record state changed.
    func poll() {
        let now = ["engine/podtap.pid", "engine/previous-output", "settings.json"].map {
            try? FileManager.default.attributesOfItem(atPath: root.appendingPathComponent($0).path)[.modificationDate] as? Date
        }
        // A capture that died leaves its files as they were
        let died = status.capture && !captureAlive()
        if now != seen || died {
            seen = now
            refresh()
        }
    }

    func captureAlive() -> Bool {
        guard let text = try? String(contentsOf: engine.appendingPathComponent("podtap.pid"), encoding: .utf8),
              let pid = Int32(text) else { return false }
        return kill(pid, 0) == 0
    }

    func refresh() {
        let process = pods(["status", "--json"])
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        DispatchQueue.global().async {
            try? process.run()
            let data = output.fileHandleForReading.readDataToEndOfFile()
            // While a command runs, the engine may be unable to answer. The files
            // change again when it finishes, so the next poll puts this right
            let status = try? JSONDecoder().decode(Status.self, from: data)
            DispatchQueue.main.async {
                if let status { self.status = status }
                self.draw()
            }
        }
    }

    var summary: String {
        if working { return "Working…" }
        if status.capture { return "Sending to \(status.speakers.count) speaker\(status.speakers.count == 1 ? "" : "s")" }
        return "Not sending"
    }

    func draw() {
        let name = problem != nil && !working ? "exclamationmark.triangle"
            : status.capture ? "hifispeaker.2.fill" : "hifispeaker.2"
        item.button?.image = NSImage(systemSymbolName: name, accessibilityDescription: "podpipe: " + summary)
        item.button?.appearsDisabled = working
        item.button?.toolTip = "podpipe: \(summary). Click to turn \(status.capture ? "off" : "on"), right-click for more."
    }

    // MARK: Button and menu

    @objc func clicked() {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true {
            showMenu()
        } else {
            toggle()
        }
    }

    @objc func toggle() {
        // "off" interrupts an "on" that is still connecting, so it is always allowed
        run([status.capture ? "off" : "on"], clicked: true)
    }

    func showMenu() {
        let menu = NSMenu()
        menu.delegate = self
        menu.addItem(withTitle: summary, action: nil, keyEquivalent: "")
        for speaker in status.speakers {
            menu.addItem(withTitle: "    \(speaker.name): \(speaker.volume)", action: nil, keyEquivalent: "")
        }
        menu.addItem(.separator())
        add(menu, status.capture ? "Turn Off" : "Turn On", #selector(toggle))
        if problem != nil { add(menu, "Show Last Problem…", #selector(showProblem)) }
        let play = add(menu, "Start Sending at Login", #selector(togglePlay))
        play.state = status.login == "play" ? .on : .off
        add(menu, "Show Log", #selector(showLog))
        menu.addItem(.separator())
        add(menu, "Turn Off and Quit", #selector(quit))
        // Giving the item a menu makes a click open it. menuDidClose undoes that
        item.menu = menu
        item.button?.performClick(nil)
    }

    @discardableResult
    func add(_ menu: NSMenu, _ title: String, _ action: Selector) -> NSMenuItem {
        let entry = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
        entry.target = self
        return entry
    }

    func menuDidClose(_ menu: NSMenu) {
        item.menu = nil
    }

    @objc func showProblem() { alert(problem ?? "") }
    @objc func togglePlay() { run(["login", status.login == "play" ? "on" : "play"], clicked: true) }
    @objc func showLog() { NSWorkspace.shared.open(engine.appendingPathComponent("owntone.log")) }

    @objc func quit() {
        // Exit status 0 tells launchd not to start us again before the next login
        run(["off"]) { exit(0) }
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
