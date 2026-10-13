import Foundation
import AppKit

public struct FolderMeasurement: Sendable {
    public let logicalBytes: Int64
    public let allocatedBytes: Int64
    public let complete: Bool
    public let measuredAt: Date
}

public struct DiskVolumeInfo: Sendable {
    public let totalBytes: Int64
    public let freeBytes: Int64
    public let purgeableBytes: Int64
    public let usedBytes: Int64
    
    public var usedPercentage: Double {
        guard totalBytes > 0 else { return 0 }
        return Double(usedBytes) / Double(totalBytes)
    }
    
    public var freeFormatted: String {
        ByteCountFormatter.string(fromByteCount: freeBytes, countStyle: .file)
    }
    
    public var totalFormatted: String {
        ByteCountFormatter.string(fromByteCount: totalBytes, countStyle: .file)
    }
    
    public var usedFormatted: String {
        ByteCountFormatter.string(fromByteCount: usedBytes, countStyle: .file)
    }
    
    public var purgeableFormatted: String {
        ByteCountFormatter.string(fromByteCount: purgeableBytes, countStyle: .file)
    }
}

public struct SwapMemoryInfo: Sendable {
    public let totalBytes: Int64
    public let usedBytes: Int64
    public let freeBytes: Int64
    
    public var isHigh: Bool {
        usedBytes > 1_500_000_000
    }
    
    public var isCritical: Bool {
        usedBytes > 4_000_000_000
    }
    
    public var usedFormatted: String {
        ByteCountFormatter.string(fromByteCount: usedBytes, countStyle: .memory)
    }
    
    public var totalFormatted: String {
        ByteCountFormatter.string(fromByteCount: totalBytes, countStyle: .memory)
    }
}

public struct WebTabItem: Identifiable, Sendable {
    public let id = UUID().uuidString
    public let title: String
    public let url: String
    public let domain: String
    public let browserName: String
    public let browserBundleId: String
    public let memoryBytes: UInt64?
    
    public var memoryFormatted: String {
        guard let memoryBytes else { return "RAM —" }
        return ByteCountFormatter.string(fromByteCount: Int64(memoryBytes), countStyle: .memory)
    }
}

public struct ProcessTabItem: Identifiable, Sendable {
    public var id: Int32 { pid }
    public let pid: Int32
    public let name: String
    public let memoryBytes: UInt64
    public let isTabOrRenderer: Bool
    
    public var memoryFormatted: String {
        ByteCountFormatter.string(fromByteCount: Int64(memoryBytes), countStyle: .memory)
    }
}

public struct AppResourceItem: Identifiable, Sendable {
    public var id: String { bundleId.isEmpty ? name : bundleId }
    public let pid: Int32
    public let name: String
    public let bundleId: String
    public let isRunning: Bool
    public let memoryBytes: UInt64
    public let tabCount: Int
    public let topTabs: [ProcessTabItem]
    public let cacheBytes: Int64
    public let cachePaths: [String]
    public var cacheMeasurementComplete: Bool = true
    public var logicalCacheBytes: Int64? = nil
    
    public var memoryFormatted: String {
        ByteCountFormatter.string(fromByteCount: Int64(memoryBytes), countStyle: .memory)
    }
    
    public var cacheFormatted: String {
        (cacheMeasurementComplete ? "≈" : "≥") + ByteCountFormatter.string(fromByteCount: cacheBytes, countStyle: .file)
    }
    

}

public struct DeveloperCacheItem: Identifiable, Sendable {
    public var id: String { path }
    public let name: String
    public let path: String
    public let description: String
    public let sizeBytes: Int64
    public let iconName: String
    public var measurementComplete: Bool = true
    public var logicalBytes: Int64? = nil
    
    public var sizeFormatted: String {
        (measurementComplete ? "≈" : "≥") + ByteCountFormatter.string(fromByteCount: sizeBytes, countStyle: .file)
    }
    
    /// Склады SPM: снос = перекачка гигабайт пакетов и бинарных артефактов, а
    /// живые сборки читают их прямо сейчас. Движок держит их в PROTECTED.
    public var isProtected: Bool {
        EngineConfig.isProtected(path)
    }
    
    /// DerivedData чистит только diskcare.py: он знает, какой воркtree жив и
    /// где прямо сейчас идёт сборка. Стирать каталог целиком нельзя.
    public var cleanedByEngine: Bool {
        path.hasSuffix("/Library/Developer/Xcode/DerivedData")
    }
}
