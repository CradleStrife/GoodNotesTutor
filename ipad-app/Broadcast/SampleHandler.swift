import CoreImage
import Network
import ReplayKit

/// 屏幕广播扩展：只在 USB 断开、走无线时需要。
/// 广播期间只保留最新一帧，不做编码也不上传；Mac 发来 {"t":"snap"} 时才把这一帧压成 JPEG 回传。
/// 监听 7342 端口并用 Bonjour 广播（同一热点 / Wi‑Fi 下 Mac 能找到），USB 下也能经 usbmuxd 连入。
final class SampleHandler: RPBroadcastSampleHandler {
    private let lock = NSLock()
    private var latest: CMSampleBuffer?
    private var listener: NWListener?
    private let queue = DispatchQueue(label: "gntutor.broadcast.net")
    private let ciContext = CIContext(options: [.cacheIntermediates: false])

    override func broadcastStarted(withSetupInfo setupInfo: [String: NSObject]?) {
        startListener()
    }

    override func broadcastFinished() {
        listener?.cancel()
        listener = nil
        lock.lock(); latest = nil; lock.unlock()
    }

    override func processSampleBuffer(_ sampleBuffer: CMSampleBuffer, with sampleBufferType: RPSampleBufferType) {
        guard sampleBufferType == .video else { return }
        lock.lock()
        latest = sampleBuffer
        lock.unlock()
    }

    // MARK: - 网络

    private func startListener() {
        let params = NWParameters.tcp
        params.allowLocalEndpointReuse = true
        guard let port = NWEndpoint.Port(rawValue: 7342), let l = try? NWListener(using: params, on: port) else { return }
        l.service = NWListener.Service(type: "_gntutorcap._tcp")
        l.newConnectionHandler = { [weak self] c in
            guard let self = self else { return }
            CapConnection(connection: c, queue: self.queue) { [weak self] req in
                self?.handle(req) ?? ["ok": false, "error": "gone"]
            }.start()
        }
        l.start(queue: queue)
        listener = l
    }

    private func handle(_ req: [String: Any]) -> [String: Any] {
        guard req["t"] as? String == "snap" else { return ["ok": false, "error": "unknown"] }
        let maxDim = CGFloat((req["max"] as? Int) ?? 1568)
        lock.lock()
        let sb = latest
        lock.unlock()
        guard let sb = sb, let pb = CMSampleBufferGetImageBuffer(sb) else {
            return ["ok": false, "error": "no_frame"]
        }
        var img = CIImage(cvPixelBuffer: pb)
        // ReplayKit 的帧总是竖向的，横屏时要按附带的方向旋转
        if let o = CMGetAttachment(sb, key: RPVideoSampleOrientationKey as CFString, attachmentModeOut: nil) as? NSNumber,
           let orient = CGImagePropertyOrientation(rawValue: o.uint32Value) {
            img = img.oriented(orient)
        }
        img = img.transformed(by: CGAffineTransform(translationX: -img.extent.minX, y: -img.extent.minY))
        let scale = min(1, maxDim / max(img.extent.width, img.extent.height))
        if scale < 1 {
            img = img.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
        }
        guard let cs = CGColorSpace(name: CGColorSpace.sRGB),
              let jpeg = ciContext.jpegRepresentation(
                of: img, colorSpace: cs,
                options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: 0.8])
        else { return ["ok": false, "error": "encode_failed"] }
        return ["ok": true, "jpeg": jpeg.base64EncodedString(),
                "w": Int(img.extent.width), "h": Int(img.extent.height)]
    }
}

/// 一个连接：读一行 JSON 请求，回一行 JSON。
private final class CapConnection {
    private let connection: NWConnection
    private let queue: DispatchQueue
    private let handler: ([String: Any]) -> [String: Any]
    private var buffer = Data()
    private var selfRef: CapConnection?

    init(connection: NWConnection, queue: DispatchQueue, handler: @escaping ([String: Any]) -> [String: Any]) {
        self.connection = connection
        self.queue = queue
        self.handler = handler
    }

    func start() {
        selfRef = self  // 连接存活期间保持自身
        connection.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed, .cancelled: self?.selfRef = nil
            default: break
            }
        }
        connection.start(queue: queue)
        receive()
    }

    private func receive() {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 16 * 1024) { [weak self] data, _, done, error in
            guard let self = self else { return }
            if let data = data { self.buffer.append(data) }
            if let nl = self.buffer.firstIndex(of: 0x0A) {
                let line = self.buffer.subdata(in: self.buffer.startIndex..<nl)
                self.buffer.removeSubrange(self.buffer.startIndex...nl)
                let req = ((try? JSONSerialization.jsonObject(with: line)) as? [String: Any]) ?? [:]
                var out = (try? JSONSerialization.data(withJSONObject: self.handler(req))) ?? Data("{}".utf8)
                out.append(0x0A)
                self.connection.send(content: out, completion: .contentProcessed { [weak self] _ in self?.receive() })
                return
            }
            if done || error != nil {
                self.connection.cancel()
                return
            }
            self.receive()
        }
    }
}
