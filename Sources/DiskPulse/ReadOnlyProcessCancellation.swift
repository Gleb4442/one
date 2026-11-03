import Foundation
import Darwin

/// Used only for previews. Cleanup processes must finish their safety/journal protocol.
final class ReadOnlyProcessCancellation: @unchecked Sendable {
    private let lock = NSLock()
    private var cancelled = false
    private var process: Process?
    private var stopping = false
    private var escalation: DispatchWorkItem?

    func start(_ process: Process) throws {
        lock.lock(); defer { lock.unlock() }
        guard !cancelled else { throw CancellationError() }
        try process.run()
        self.process = process
        stopping = false
    }

    func cancel() {
        lock.lock(); defer { lock.unlock() }
        guard !cancelled else { return }
        cancelled = true
        stopLocked()
    }

    /// A timed-out browser must not cancel scans of the remaining browsers.
    func stopCurrent(_ expected: Process) {
        lock.lock(); defer { lock.unlock() }
        guard process === expected else { return }
        stopLocked()
    }

    private func stopLocked() {
        guard !stopping, let process else { return }
        stopping = true
        let pid = process.processIdentifier
        // Python creates a separate group before starting any scan children.
        // If cancellation beats setpgrp, terminate just the not-yet-started interpreter.
        if kill(-pid, SIGTERM) != 0, process.isRunning { process.terminate() }
        let work = DispatchWorkItem { _ = kill(-pid, SIGKILL) }
        escalation = work
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + 2, execute: work)
    }

    func finish() {
        lock.lock(); defer { lock.unlock() }
        // A child can close stdout and outlive the interpreter. Keep the escalation
        // until the cancelled group is gone, even if the parent has already exited.
        if !stopping || process.map({ kill(-$0.processIdentifier, 0) != 0 }) != false {
            escalation?.cancel()
        }
        escalation = nil; process = nil; stopping = false
    }
}
