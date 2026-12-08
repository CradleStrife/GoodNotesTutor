import AVFoundation
import ReplayKit
import SwiftUI

struct ContentView: View {
    @EnvironmentObject var model: AppModel
    @ObservedObject var pip: SubtitlePiP

    var body: some View {
        ScrollView {
            VStack(spacing: 22) {
                Text("GoodNotes 讲解助手").font(.largeTitle.bold())

                HStack(spacing: 8) {
                    Circle().fill(model.connected ? Color.green : Color.gray).frame(width: 10, height: 10)
                    Text(model.connected ? "已通过 USB 连接 Mac" : "等待 Mac 端连接…（在 Mac 上运行 ./run.sh）")
                        .foregroundStyle(.secondary)
                }

                PiPLayerView(layer: pip.displayLayer)
                    .aspectRatio(SubtitlePiP.renderSize.width / SubtitlePiP.renderSize.height, contentMode: .fit)
                    .frame(maxWidth: 640)
                    .clipShape(RoundedRectangle(cornerRadius: 12))

                Button {
                    pip.start()
                } label: {
                    Label(pip.isActive ? "字幕条已开启" : "开启字幕条（画中画）", systemImage: "pip.enter")
                        .frame(minWidth: 260)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(!pip.isPossible || pip.isActive)

                if let err = pip.lastError {
                    Text(err).font(.footnote).foregroundStyle(.red)
                }

                HStack(spacing: 12) {
                    Button("讲解当前屏幕") { model.explain() }
                    Button("停止") { model.stop() }
                }
                .buttonStyle(.bordered)
                .disabled(!model.connected)

                HStack(spacing: 12) {
                    BroadcastPicker().frame(width: 44, height: 44)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("无线截屏（不插 USB 时才需要）").font(.subheadline.weight(.semibold))
                        Text("点左边的 ⏺ → 选「讲解助手」→ 开始直播。Mac 和 iPad 连同一个热点即可；状态栏会出现红色录制标记。")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
                .frame(maxWidth: 560, alignment: .leading)

                VStack(alignment: .leading, spacing: 8) {
                    Text("用法").font(.headline)
                    Text("1. 点「开启字幕条」，小窗出现后切到 GoodNotes。")
                    Text("2. 把小窗拖到屏幕下方，双指捏合可调大小，也可以推到屏幕边缘藏起来。")
                    Text("3. 轻点小窗出现控制键：▶︎ 讲解当前页，⏸ 暂停 / 停止。")
                    Text("4. 想追问就在 Mac 弹出的聊天框里打字。")
                }
                .font(.callout)
                .foregroundStyle(.secondary)
                .frame(maxWidth: 560, alignment: .leading)
            }
            .padding(32)
        }
    }
}

/// 系统的「屏幕广播」按钮，预选本 App 的广播扩展
struct BroadcastPicker: UIViewRepresentable {
    func makeUIView(context: Context) -> RPSystemBroadcastPickerView {
        let v = RPSystemBroadcastPickerView(frame: CGRect(x: 0, y: 0, width: 44, height: 44))
        v.preferredExtension = (Bundle.main.bundleIdentifier ?? "com.cradle.gntutor") + ".broadcast"
        v.showsMicrophoneButton = false
        return v
    }

    func updateUIView(_ uiView: RPSystemBroadcastPickerView, context: Context) {}
}

/// 把 AVSampleBufferDisplayLayer 放进界面里（画中画要求图层在屏幕上才能启动）
struct PiPLayerView: UIViewRepresentable {
    let layer: AVSampleBufferDisplayLayer

    func makeUIView(context: Context) -> LayerHostView {
        let v = LayerHostView()
        v.hosted = layer
        return v
    }

    func updateUIView(_ uiView: LayerHostView, context: Context) {}
}

final class LayerHostView: UIView {
    var hosted: CALayer? {
        didSet {
            oldValue?.removeFromSuperlayer()
            if let l = hosted { layer.addSublayer(l) }
        }
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        hosted?.frame = bounds
    }
}
