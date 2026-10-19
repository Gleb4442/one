import Foundation

// The ONLY file in DiskPulse allowed to touch the network (scripts/privacy_check.py enforces it).
// It talks to GitHub Releases for exactly two things: the signed update manifest and the
// update archive. No cookies, no cache, no identifiers; redirects outside the allow-list are refused.

public protocol UpdateFetching: Sendable {
    func fetch(_ url: URL, limit: Int) async throws -> Data
    func download(_ url: URL, expectedSize: Int64, to destination: URL,
                  progress: @escaping @Sendable (Double) -> Void) async throws
}

public final class UpdateTransport: NSObject, UpdateFetching, URLSessionTaskDelegate, @unchecked Sendable {
    private let allowLoopback: Bool
    private let session: URLSession

    public init(allowLoopback: Bool, version: String) {
        self.allowLoopback = allowLoopback
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.urlCache = nil
        configuration.urlCredentialStorage = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        configuration.timeoutIntervalForRequest = 30
        configuration.timeoutIntervalForResource = 15 * 60
        configuration.waitsForConnectivity = false
        configuration.httpAdditionalHeaders = ["User-Agent": "DiskPulse/\(version)"]
        session = URLSession(configuration: configuration)
        super.init()
    }

    public func fetch(_ url: URL, limit: Int) async throws -> Data {
        guard UpdateHostPolicy.isAllowed(url, allowLoopback: allowLoopback) else { throw UpdateError.badResponse }
        let data: Data
        let response: URLResponse
        do { (data, response) = try await session.data(from: url, delegate: self) }
        catch { throw UpdateError.network }
        try check(response)
        guard data.count <= limit else { throw UpdateError.badResponse }
        return data
    }

    public func download(_ url: URL, expectedSize: Int64, to destination: URL,
                         progress: @escaping @Sendable (Double) -> Void) async throws {
        guard UpdateHostPolicy.isAllowed(url, allowLoopback: allowLoopback) else { throw UpdateError.badResponse }
        let watcher = ProgressWatcher(policy: self, expected: expectedSize, progress: progress)
        let temporary: URL
        let response: URLResponse
        do { (temporary, response) = try await session.download(from: url, delegate: watcher) }
        catch { throw watcher.tooLarge ? UpdateError.damaged : UpdateError.network }
        try check(response)
        try? FileManager.default.removeItem(at: destination)
        try FileManager.default.moveItem(at: temporary, to: destination)
        progress(1)
    }

    private func check(_ response: URLResponse) throws {
        guard let http = response as? HTTPURLResponse, let final = http.url,
              UpdateHostPolicy.isAllowed(final, allowLoopback: allowLoopback) else { throw UpdateError.badResponse }
        guard http.statusCode == 200 else { throw http.statusCode == 404 ? UpdateError.badResponse : UpdateError.network }
    }

    // GitHub answers release downloads with a redirect to its asset CDN; anything else stops here.
    public func urlSession(_ session: URLSession, task: URLSessionTask,
                           willPerformHTTPRedirection response: HTTPURLResponse,
                           newRequest request: URLRequest) async -> URLRequest? {
        guard let next = request.url, UpdateHostPolicy.isAllowed(next, allowLoopback: allowLoopback) else { return nil }
        return request
    }

    func allows(_ url: URL?) -> Bool { url.map { UpdateHostPolicy.isAllowed($0, allowLoopback: allowLoopback) } ?? false }
}

private final class ProgressWatcher: NSObject, URLSessionDownloadDelegate, @unchecked Sendable {
    private let policy: UpdateTransport
    private let expected: Int64
    private let progress: @Sendable (Double) -> Void
    private(set) var tooLarge = false

    init(policy: UpdateTransport, expected: Int64, progress: @escaping @Sendable (Double) -> Void) {
        self.policy = policy; self.expected = expected; self.progress = progress
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest) async -> URLRequest? {
        policy.allows(request.url) ? request : nil
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didWriteData bytesWritten: Int64,
                    totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        // A server sending more than the signed manifest promised is cut off immediately.
        if totalBytesWritten > expected || totalBytesExpectedToWrite > expected {
            tooLarge = true
            downloadTask.cancel()
            return
        }
        progress(min(0.99, Double(totalBytesWritten) / Double(max(expected, 1))))
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {}
}
