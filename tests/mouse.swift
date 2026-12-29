// A real mouse click for tests/test_mac.py: swift mouse.swift <left|right|option> <x> <y>
// System Events can press things, but not with another button or with a key held.
import CoreGraphics
import Foundation

let kind = CommandLine.arguments[1]
let at = CGPoint(x: Double(CommandLine.arguments[2])!, y: Double(CommandLine.arguments[3])!)
let (down, up, button): (CGEventType, CGEventType, CGMouseButton) = kind == "right"
    ? (.rightMouseDown, .rightMouseUp, .right) : (.leftMouseDown, .leftMouseUp, .left)
CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: at, mouseButton: button)?.post(tap: .cghidEventTap)
usleep(200_000)
for type in [down, up] {
    let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: at, mouseButton: button)
    if kind == "option" { event?.flags = .maskAlternate }
    event?.post(tap: .cghidEventTap)
    usleep(100_000)
}
