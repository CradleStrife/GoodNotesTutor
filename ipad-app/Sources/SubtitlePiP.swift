import AVFoundation
import AVKit
import UIKit

/// 用「画中画」做一条永远浮在 GoodNotes 上面的字幕条。
/// 画面内容是我们自己画的字幕图片（AVSampleBufferDisplayLayer），
/// 小窗上的 ▶︎/⏸ 被当作「讲解当前页 / 暂停」按钮。
final class SubtitlePiP: NSObject, ObservableObject {
    let displayLayer = AVSampleBufferDisplayLayer()
    @Published private(set) var isActive = false
    @Published private(set) var isPossible = false
    @Published private(set) var lastError: String?

    /// 用户点了小窗里的 ▶︎（true）或 ⏸（false）
    var onPlayPause: ((Bool) -> Void)?

    private(set) var paused = true
    private var controller: AVPictureInPictureController?
    private var possibleObservation: NSKeyValueObservation?
    private var timer: Timer?
    private var title = "● 未连接 Mac"
    private var text = "用 USB 连接 Mac，并在 Mac 上运行讲解助手"
    private var retriedWithoutMixing = false

    static let renderSize = CGSize(width: 1280, height: 280)

    override init() {
        super.init()
        displayLayer.videoGravity = .resizeAspect
        displayLayer.backgroundColor = UIColor.black.cgColor
        guard AVPictureInPictureController.isPictureInPictureSupported() else {
            lastError = "这台设备不支持画中画"
            return
        }
        let source = AVPictureInPictureController.ContentSource(
            sampleBufferDisplayLayer: displayLayer, playbackDelegate: self)
        let c = AVPictureInPictureController(contentSource: source)
        c.delegate = self
        c.canStartPictureInPictureAutomaticallyFromInline = true
        controller = c
        possibleObservation = c.observe(\.isPictureInPicturePossible, options: [.initial, .new]) { [weak self] c, _ in
            DispatchQueue.main.async { self?.isPossible = c.isPictureInPicturePossible }
        }
        render()
        // 定时重绘，保持画中画一直有新帧
        timer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in self?.render() }
    }

    func update(title: String, text: String, paused: Bool) {
        let changed = title != self.title || text != self.text
        self.title = title
        self.text = text
        if self.paused != paused {
            self.paused = paused
            controller?.invalidatePlaybackState()
        }
        if changed { render() }
    }

    func start() {
        lastError = nil
        controller?.startPictureInPicture()
    }

    func stop() {
        controller?.stopPictureInPicture()
    }

    // MARK: - 渲染

    private func render() {
        guard let sb = makeSampleBuffer() else { return }
        let r = displayLayer.sampleBufferRenderer
        if r.status == .failed { r.flush() }
        r.enqueue(sb)
    }

    private func makeImage() -> CGImage? {
        let size = Self.renderSize
        let fmt = UIGraphicsImageRendererFormat()
        fmt.scale = 1
        fmt.opaque = true
        let title = self.title, text = self.text
        let img = UIGraphicsImageRenderer(size: size, format: fmt).image { ctx in
            UIColor.black.setFill()
            ctx.fill(CGRect(origin: .zero, size: size))

            let titleAttr: [NSAttributedString.Key: Any] = [
                .font: UIFont.systemFont(ofSize: 28, weight: .semibold),
                .foregroundColor: UIColor.systemOrange,
            ]
            (title as NSString).draw(at: CGPoint(x: 34, y: 18), withAttributes: titleAttr)

            let para = NSMutableParagraphStyle()
            para.alignment = .center
            para.lineBreakMode = .byWordWrapping
            let box = CGRect(x: 34, y: 62, width: size.width - 68, height: size.height - 80)
            var fontSize: CGFloat = 56
            var attr: [NSAttributedString.Key: Any] = [:]
            var textHeight: CGFloat = 0
            repeat {  // 文字太长就自动缩小字号
                attr = [.font: UIFont.systemFont(ofSize: fontSize, weight: .medium),
                        .foregroundColor: UIColor.white, .paragraphStyle: para]
                textHeight = (text as NSString).boundingRect(
                    with: CGSize(width: box.width, height: .greatestFiniteMagnitude),
                    options: [.usesLineFragmentOrigin], attributes: attr, context: nil).height
                fontSize -= 4
            } while textHeight > box.height && fontSize > 26
            let y = box.minY + max(0, (box.height - textHeight) / 2)
            (text as NSString).draw(
                with: CGRect(x: box.minX, y: y, width: box.width, height: box.maxY - y),
                options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine], attributes: attr, context: nil)
        }
        return img.cgImage
    }

    private func makeSampleBuffer() -> CMSampleBuffer? {
        guard let cg = makeImage() else { return nil }
        let w = cg.width, h = cg.height
        var pbOut: CVPixelBuffer?
        let attrs = [kCVPixelBufferCGImageCompatibilityKey: true,
                     kCVPixelBufferCGBitmapContextCompatibilityKey: true,
                     kCVPixelBufferIOSurfacePropertiesKey: [String: Any]()] as CFDictionary
        guard CVPixelBufferCreate(kCFAllocatorDefault, w, h, kCVPixelFormatType_32BGRA, attrs, &pbOut) == kCVReturnSuccess,
              let pb = pbOut else { return nil }
        CVPixelBufferLockBaseAddress(pb, [])
        if let ctx = CGContext(data: CVPixelBufferGetBaseAddress(pb), width: w, height: h, bitsPerComponent: 8,
                               bytesPerRow: CVPixelBufferGetBytesPerRow(pb), space: CGColorSpaceCreateDeviceRGB(),
                               bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue) {
            ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
        }
        CVPixelBufferUnlockBaseAddress(pb, [])

        var fmtDesc: CMVideoFormatDescription?
        CMVideoFormatDescriptionCreateForImageBuffer(allocator: kCFAllocatorDefault, imageBuffer: pb,
                                                     formatDescriptionOut: &fmtDesc)
        guard let fd = fmtDesc else { return nil }
        var timing = CMSampleTimingInfo(duration: CMTime(value: 1, timescale: 1),
                                        presentationTimeStamp: CMClockGetTime(CMClockGetHostTimeClock()),
                                        decodeTimeStamp: .invalid)
        var sbOut: CMSampleBuffer?
        CMSampleBufferCreateReadyWithImageBuffer(allocator: kCFAllocatorDefault, imageBuffer: pb,
                                                 formatDescription: fd, sampleTiming: &timing, sampleBufferOut: &sbOut)
        guard let sb = sbOut else { return nil }
        if let atts = CMSampleBufferGetSampleAttachmentsArray(sb, createIfNecessary: true) as NSArray?,
           let first = atts.firstObject as? NSMutableDictionary {
            first.setObject(kCFBooleanTrue as Any, forKey: kCMSampleAttachmentKey_DisplayImmediately as NSString)
        }
        return sb
    }
}

// MARK: - 播放控制（小窗里的 ▶︎/⏸）

extension SubtitlePiP: AVPictureInPictureSampleBufferPlaybackDelegate {
    func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController,
                                    setPlaying playing: Bool) {
        paused = !playing  // 先更新图标，实际状态以 Mac 回传为准
        pictureInPictureController.invalidatePlaybackState()
        onPlayPause?(playing)
    }

    func pictureInPictureControllerTimeRangeForPlayback(_ pictureInPictureController: AVPictureInPictureController) -> CMTimeRange {
        CMTimeRange(start: .negativeInfinity, duration: .positiveInfinity)  // 直播式：没有进度条
    }

    func pictureInPictureControllerIsPlaybackPaused(_ pictureInPictureController: AVPictureInPictureController) -> Bool {
        paused
    }

    func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController,
                                    didTransitionToRenderSize newRenderSize: CMVideoDimensions) {}

    func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController,
                                    skipByInterval skipInterval: CMTime, completion completionHandler: @escaping () -> Void) {
        completionHandler()
    }
}

extension SubtitlePiP: AVPictureInPictureControllerDelegate {
    func pictureInPictureControllerDidStartPictureInPicture(_ pictureInPictureController: AVPictureInPictureController) {
        isActive = true
    }

    func pictureInPictureControllerDidStopPictureInPicture(_ pictureInPictureController: AVPictureInPictureController) {
        isActive = false
    }

    func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController,
                                    failedToStartPictureInPictureWithError error: Error) {
        lastError = "画中画启动失败：\(error.localizedDescription)"
        // 某些系统版本下「与其他音频混合」的会话不允许画中画，退一步重试一次
        if !retriedWithoutMixing {
            retriedWithoutMixing = true
            try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback)
            try? AVAudioSession.sharedInstance().setActive(true)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in self?.start() }
        }
    }

    func pictureInPictureController(_ pictureInPictureController: AVPictureInPictureController,
                                    restoreUserInterfaceForPictureInPictureStopWithCompletionHandler completionHandler: @escaping (Bool) -> Void) {
        completionHandler(true)
    }
}
