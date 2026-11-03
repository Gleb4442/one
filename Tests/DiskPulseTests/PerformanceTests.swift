import Foundation
import Testing
@testable import DiskPulse

/// Opt-in, isolated polling workload. Run with --filter pollingWorkload.
@Test @MainActor func pollingWorkload() throws {
    guard ProcessInfo.processInfo.environment["DISKPULSE_PERF"] == "1" else { return }
    let bridge = DiskCareBridge()
    #expect(bridge.sessions?.sessions.count == 2000)
    var samples: [Double] = []
    for _ in 0..<30 {
        let start = ProcessInfo.processInfo.systemUptime
        bridge.loadFromDisk()
        samples.append((ProcessInfo.processInfo.systemUptime - start) * 1000)
    }
    samples.sort()
    print("PERF polling_ms median=\(samples[15]) p95=\(samples[28])")
}
