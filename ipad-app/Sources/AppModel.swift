import Combine
import Foundation

/// 把 Mac 推来的状态显示到字幕条上，把小窗的 ▶︎/⏸ 转发给 Mac。
final class AppModel: ObservableObject {
    let link = MacLink()
    let pip = SubtitlePiP()

    @Published private(set) var connected = false
    @Published private(set) var state = "idle"
    @Published private(set) var text = ""

    private var bag = Set<AnyCancellable>()

    init() {
        link.onMessage = { [weak self] msg in self?.handle(msg) }
        pip.onPlayPause = { [weak self] playing in
            guard let self = self else { return }
            if self.connected {
                self.link.send(["t": playing ? "play" : "pause"])
            } else {
                self.refresh()  // 没连上 Mac：把图标恢复成 ▶︎
            }
        }
        link.$connected
            .receive(on: RunLoop.main)
            .sink { [weak self] c in
                self?.connected = c
                if c { self?.link.send(["t": "hello"]) }
                self?.refresh()
            }
            .store(in: &bag)
        link.start()
        refresh()
    }

    private func handle(_ msg: [String: Any]) {
        guard msg["t"] as? String == "state" else { return }
        state = msg["state"] as? String ?? "idle"
        text = msg["text"] as? String ?? ""
        refresh()
    }

    func refresh() {
        let title: String
        let shown: String
        if !connected {
            title = "● 未连接 Mac"
            shown = "用 USB 连接 Mac，并在 Mac 上运行讲解助手"
        } else {
            switch state {
            case "thinking": title = "● 思考中"
            case "speaking": title = "▶ 讲解中"
            case "paused": title = "❚❚ 已暂停"
            default: title = "● 就绪"
            }
            shown = text.isEmpty ? "轻点小窗，再按 ▶︎ 讲解当前页" : text
        }
        let paused = !(connected && (state == "thinking" || state == "speaking"))
        pip.update(title: title, text: shown, paused: paused)
    }

    func explain() { link.send(["t": "explain"]) }
    func stop() { link.send(["t": "stop"]) }
    func appBecameActive() { link.ensureListening() }
}
