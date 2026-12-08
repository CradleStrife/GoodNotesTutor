// ipadcap — 通过 USB 抓取已连接 iPad 的屏幕（与 QuickTime「新建影片录制 → 选 iPad」同一系统接口），并做 OCR。
//
// 编译：swiftc -O -o ipadcap ipadcap.swift
// 协议（stdin 每行一条命令，stdout 每行一条 JSON）：
//   snap <maxDim> <out.jpg>  → {"ok":true,"path":..,"w":..,"h":..,"lines":[{"t":"文字","x":..,"y":..,"w":..,"h":..,"c":..}]}
//                              坐标为 0~1 归一化，原点左上。
//   ocr <path>               → 对已有图片做 OCR，返回格式同上
//   status                   → {"ok":true,"device":"..","frames":N,"camera":"authorized"}
//   quit
// 日志写 stderr，stdout 只输出 JSON。

import AVFoundation
import CoreImage
import CoreMediaIO
import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision

setvbuf(stdout, nil, _IOLBF, 0)

func log(_ s: String) {
    FileHandle.standardError.write(("[ipadcap] " + s + "\n").data(using: .utf8)!)
}

func emit(_ obj: [String: Any]) {
    if let d = try? JSONSerialization.data(withJSONObject: obj),
       let s = String(data: d, encoding: .utf8) {
        print(s)
        fflush(stdout)
    }
}

/// 允许 AVFoundation 枚举「屏幕捕获设备」（USB 连接的 iPhone/iPad）。
func enableScreenCaptureDevices() {
    var prop = CMIOObjectPropertyAddress(
        mSelector: CMIOObjectPropertySelector(kCMIOHardwarePropertyAllowScreenCaptureDevices),
        mScope: CMIOObjectPropertyScope(kCMIOObjectPropertyScopeGlobal),
        mElement: CMIOObjectPropertyElement(kCMIOObjectPropertyElementMain))
    var allow: UInt32 = 1
    let r = CMIOObjectSetPropertyData(
        CMIOObjectID(kCMIOObjectSystemObject), &prop, 0, nil,
        UInt32(MemoryLayout<UInt32>.size), &allow)
    if r != 0 { log("CMIO enable failed: \(r)") }
}

final class Grabber: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let lock = NSLock()
    private(set) var latest: CVPixelBuffer?
    private(set) var frames = 0
    private(set) var device: AVCaptureDevice?
    private var session: AVCaptureSession?
    private let queue = DispatchQueue(label: "ipadcap.frames")

    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer,
                       from connection: AVCaptureConnection) {
        guard let pb = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        lock.lock()
        latest = pb
        frames += 1
        lock.unlock()
    }

    func currentFrame() -> CVPixelBuffer? {
        lock.lock(); defer { lock.unlock() }
        return latest
    }

    var deviceName: String? {
        lock.lock(); defer { lock.unlock() }
        return device?.localizedName
    }

    private func discover() -> AVCaptureDevice? {
        let types: [AVCaptureDevice.DeviceType]
        if #available(macOS 14.0, *) {
            types = [.external]
        } else {
            types = [.externalUnknown]
        }
        let ds = AVCaptureDevice.DiscoverySession(
            deviceTypes: types, mediaType: .muxed, position: .unspecified)
        var devices = ds.devices
        if devices.isEmpty {
            devices = AVCaptureDevice.devices(for: .muxed)  // 旧接口兜底
        }
        return devices.first(where: { $0.modelID == "iOS Device" }) ?? devices.first
    }

    /// 在主线程定时调用：没有会话就尝试发现 iPad 并开始捕获；iPad 拔掉后自动清理。
    func tick() {
        if let s = session, s.isRunning, let d = device, d.isConnected { return }
        if session != nil { log("capture stopped, retrying") }
        session?.stopRunning()
        lock.lock()
        session = nil
        device = nil
        latest = nil
        lock.unlock()

        guard let d = discover() else { return }
        do {
            let s = AVCaptureSession()
            let input = try AVCaptureDeviceInput(device: d)
            guard s.canAddInput(input) else { log("cannot add input"); return }
            s.addInput(input)
            let out = AVCaptureVideoDataOutput()
            out.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
            out.alwaysDiscardsLateVideoFrames = true
            out.setSampleBufferDelegate(self, queue: queue)
            guard s.canAddOutput(out) else { log("cannot add output"); return }
            s.addOutput(out)
            s.startRunning()
            lock.lock()
            session = s
            device = d
            lock.unlock()
            log("capturing: \(d.localizedName)")
        } catch {
            log("input error: \(error)")
        }
    }
}

let grabber = Grabber()
let ciContext = CIContext(options: [.useSoftwareRenderer: false])

func ocrLines(_ image: CGImage) -> [[String: Any]] {
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.recognitionLanguages = ["zh-Hans", "en-US"]
    req.usesLanguageCorrection = true
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    do { try handler.perform([req]) } catch { log("ocr error: \(error)") }
    var lines: [[String: Any]] = []
    for obs in req.results ?? [] {
        guard let cand = obs.topCandidates(1).first else { continue }
        let b = obs.boundingBox
        lines.append([
            "t": cand.string,
            "x": Double(b.minX), "y": Double(1 - b.maxY),
            "w": Double(b.width), "h": Double(b.height),
            "c": Double(cand.confidence),
        ])
    }
    return lines
}

/// 对已有图片做 OCR（无线截屏时，图片由 iPad 发来）
func ocrFile(path: String) -> [String: Any] {
    let url = URL(fileURLWithPath: path) as CFURL
    guard let src = CGImageSourceCreateWithURL(url, nil),
          let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        return ["ok": false, "error": "read_failed"]
    }
    return ["ok": true, "path": path, "w": img.width, "h": img.height, "lines": ocrLines(img)]
}

func snap(maxDim: Int, path: String) -> [String: Any] {
    // 没有 USB iPad 就立刻返回，让上层改走无线截屏；有设备但还没出帧时最多等 4 秒
    guard grabber.deviceName != nil else { return ["ok": false, "error": "no_ipad"] }
    var pb: CVPixelBuffer?
    let deadline = Date().addingTimeInterval(4)
    while Date() < deadline {
        pb = grabber.currentFrame()
        if pb != nil { break }
        Thread.sleep(forTimeInterval: 0.2)
    }
    guard let buf = pb else {
        return ["ok": false, "error": grabber.deviceName == nil ? "no_ipad" : "no_frame"]
    }

    let ci = CIImage(cvPixelBuffer: buf)
    guard let full = ciContext.createCGImage(ci, from: ci.extent) else {
        return ["ok": false, "error": "convert_failed"]
    }
    let srcW = full.width, srcH = full.height

    var outImg = full
    let scale = min(1.0, Double(maxDim) / Double(max(srcW, srcH)))
    if scale < 0.999 {
        let scaled = ci.applyingFilter(
            "CILanczosScaleTransform",
            parameters: [kCIInputScaleKey: scale, kCIInputAspectRatioKey: 1.0])
        if let cg = ciContext.createCGImage(scaled, from: scaled.extent.integral) {
            outImg = cg
        }
    }

    let url = URL(fileURLWithPath: path) as CFURL
    guard let dest = CGImageDestinationCreateWithURL(url, UTType.jpeg.identifier as CFString, 1, nil) else {
        return ["ok": false, "error": "write_failed"]
    }
    CGImageDestinationAddImage(dest, outImg,
                               [kCGImageDestinationLossyCompressionQuality as String: 0.82] as CFDictionary)
    guard CGImageDestinationFinalize(dest) else {
        return ["ok": false, "error": "write_failed"]
    }

    // OCR 用原始分辨率，识别更准
    return ["ok": true, "path": path, "w": outImg.width, "h": outImg.height,
            "srcW": srcW, "srcH": srcH, "lines": ocrLines(full)]
}

func cameraStatus() -> String {
    switch AVCaptureDevice.authorizationStatus(for: .video) {
    case .authorized: return "authorized"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not_determined"
    @unknown default: return "unknown"
    }
}

func commandLoop() {
    while let line = readLine() {
        let parts = line.trimmingCharacters(in: .whitespaces)
            .split(separator: " ", maxSplits: 2).map(String.init)
        guard let cmd = parts.first else { continue }
        switch cmd {
        case "snap":
            guard parts.count == 3, let maxDim = Int(parts[1]) else {
                emit(["ok": false, "error": "usage: snap <maxDim> <path>"])
                continue
            }
            emit(snap(maxDim: maxDim, path: parts[2]))
        case "ocr":
            guard parts.count >= 2 else {
                emit(["ok": false, "error": "usage: ocr <path>"])
                continue
            }
            emit(ocrFile(path: parts.dropFirst().joined(separator: " ")))
        case "status":
            emit(["ok": true, "device": grabber.deviceName ?? "",
                  "frames": grabber.frames, "camera": cameraStatus()])
        case "quit":
            exit(0)
        default:
            emit(["ok": false, "error": "unknown command"])
        }
    }
    exit(0)
}

// ---- main ----
if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
    AVCaptureDevice.requestAccess(for: .video) { ok in log("camera access: \(ok)") }
}
enableScreenCaptureDevices()
let timer = Timer(timeInterval: 1.0, repeats: true) { _ in grabber.tick() }
RunLoop.main.add(timer, forMode: .common)
DispatchQueue.main.async { grabber.tick() }
Thread.detachNewThread { commandLoop() }
RunLoop.main.run()
