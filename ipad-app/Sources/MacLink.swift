import Foundation
import Network

/// 在 iPad 上监听一个 TCP 端口；Mac 端优先通过 usbmuxd（USB）连进来，
/// USB 断开时通过 Bonjour 在同一热点 / Wi‑Fi 下直连。协议：一行一个 JSON。
final class MacLink: ObservableObject {
    @Published private(set) var connected = false
    var onMessage: (([String: Any]) -> Void)?

    let port: UInt16
    private var listener: NWListener?
    private var conn: NWConnection?
    private var buffer = Data()

    init(port: UInt16 = 7341) {
        self.port = port
    }

    func start() {
        guard listener == nil, let nwPort = NWEndpoint.Port(rawValue: port) else { return }
        do {
            let params = NWParameters.tcp
            params.allowLocalEndpointReuse = true
            let l = try NWListener(using: params, on: nwPort)
            // 同时用 Bonjour 广播，USB 拔掉后 Mac 可以在同一热点 / Wi‑Fi 下找到这台 iPad
            l.service = NWListener.Service(type: "_gntutor._tcp")
            l.newConnectionHandler = { [weak self] c in self?.accept(c) }
            l.stateUpdateHandler = { [weak self] state in
                if case .failed(let err) = state {
                    print("listener failed: \(err)")
                    self?.scheduleRestart()
                }
            }
            l.start(queue: .main)
            listener = l
        } catch {
            print("listener error: \(error)")
            scheduleRestart()
        }
    }

    /// 从后台回来时调用，保证监听还活着
    func ensureListening() {
        if listener == nil || listener?.state != .ready {
            listener?.cancel()
            listener = nil
            start()
        }
    }

    private func scheduleRestart() {
        listener?.cancel()
        listener = nil
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in self?.start() }
    }

    private func accept(_ c: NWConnection) {
        conn?.cancel()
        conn = c
        buffer.removeAll()
        c.stateUpdateHandler = { [weak self, weak c] state in
            guard let self = self, let c = c, c === self.conn else { return }
            switch state {
            case .ready:
                self.connected = true
            case .failed, .cancelled:
                self.connected = false
                self.conn = nil
            default:
                break
            }
        }
        c.start(queue: .main)
        receive(on: c)
    }

    private func receive(on c: NWConnection) {
        c.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) { [weak self] data, _, isComplete, error in
            guard let self = self else { return }
            if let data = data, !data.isEmpty {
                self.buffer.append(data)
                while let nl = self.buffer.firstIndex(of: 0x0A) {
                    let line = self.buffer.subdata(in: self.buffer.startIndex..<nl)
                    self.buffer.removeSubrange(self.buffer.startIndex...nl)
                    if let obj = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] {
                        self.handle(obj)
                    }
                }
            }
            if isComplete || error != nil {
                if c === self.conn {
                    self.connected = false
                    self.conn = nil
                }
                c.cancel()
                return
            }
            self.receive(on: c)
        }
    }

    private func handle(_ obj: [String: Any]) {
        if obj["t"] as? String == "ping" {
            send(["t": "pong"])
            return
        }
        onMessage?(obj)
    }

    func send(_ obj: [String: Any]) {
        guard let c = conn, var d = try? JSONSerialization.data(withJSONObject: obj) else { return }
        d.append(0x0A)
        c.send(content: d, completion: .contentProcessed { _ in })
    }
}
