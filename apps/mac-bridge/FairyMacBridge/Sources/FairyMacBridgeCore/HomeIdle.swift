import AppKit
import CoreGraphics

extension HomeRequest {
    // Recheck in the action process. A successful scheduler probe can be stale
    // by the time Launch Services has started the helper.
    func checkIdle(_ idle: @autoclosure () -> Bool, dispatched: Bool = false) throws {
        guard requireIdle != true || idle() else {
            throw BridgeError(errorDescription: dispatched ? "outcome_unknown" : "desktop_interrupted")
        }
    }
}

func isIdleSession(_ session: [String: Any]?, owner: uid_t, idleSeconds: Double, frontmost: String?) -> Bool {
    guard let session, idleSeconds.isFinite, idleSeconds >= 120,
        session[kCGSessionOnConsoleKey as String] as? Bool == true,
        session[kCGSessionLoginDoneKey as String] as? Bool == true,
        session[kCGSessionUserIDKey as String] as? Int == Int(owner),
        let frontmost, !frontmost.isEmpty, frontmost != "com.apple.loginwindow",
        !frontmost.hasPrefix("com.apple.ScreenSaver")
    else { return false }
    // Quartz adds this key when the session is locked. A malformed flag must
    // never be mistaken for an unlocked session.
    if let locked = session["CGSSessionScreenIsLocked"] {
        return locked as? Bool == false
    }
    return true
}

@MainActor
public func desktopIdle() -> Bool {
    let display = CGMainDisplayID()
    guard CGDisplayIsActive(display) != 0, CGDisplayIsAsleep(display) == 0,
        let active = NSWorkspace.shared.frontmostApplication, active.isActive,
        let anyInput = CGEventType(rawValue: UInt32.max)  // kCGAnyInputEventType
    else { return false }
    // This query only reads elapsed time. No input events or app names are exported.
    let elapsed = CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: anyInput)
    return isIdleSession(
        CGSessionCopyCurrentDictionary() as? [String: Any], owner: getuid(),
        idleSeconds: elapsed, frontmost: active.bundleIdentifier
    )
}
