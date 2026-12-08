# GoodNotes 讲解助手

[English](README.md) · 中文

在 iPad 上用 GoodNotes 看课件时，轻点浮在屏幕下方的字幕小窗、按 ▶︎，Claude（Opus 5.5 · effort xhigh）就会讲解这一页以及它和前后页的关系：**声音从 Mac 播放，字幕逐句显示在 iPad 小窗里**；同时 Mac 当前屏幕上会弹出一个置顶聊天框，你可以打字追问。

```
iPad（GoodNotes + 画中画字幕条）
   │  USB：usbmuxd 通道（按钮/字幕）   USB：屏幕捕获（和 QuickTime 录 iPad 屏幕同一个接口）
   ▼
Mac：run.sh → 截屏 + OCR → 在 GoodNotes 的原始 PDF 里定位页码 → claude -p（你的订阅）
          → 分句 → Edge 神经网络语音朗读 → 字幕推回 iPad；聊天框显示全文、接收追问
```

> 为什么按钮是一个「画中画」小窗？iPadOS 不允许任何 App 往 GoodNotes 界面里加按钮，能一直浮在别的 App 上面的只有画中画。

讲解语言：以中文为主，课件里的关键术语直接用英文原词（如 perceptron、activation function），不翻译。

## 连接方式（全自动，USB 优先）

| | 按钮 / 字幕 | 截屏 | 对你操作的影响 |
|---|---|---|---|
| **USB（默认）** | usbmuxd 直连 | Mac 直接抓 iPad 画面 | 无 |
| **同一热点 / Wi‑Fi**（拔掉 USB 后自动切换） | Bonjour 发现后 TCP 直连 | iPad 上开「屏幕广播」，Mac 要截图时才取一帧 | iPad 状态栏多一个红色录制标记；比 USB 多耗一点电 |

- 无线连着时插上 USB，会自动切回 USB。
- 用手机热点时，局域网内 iPad ↔ Mac 的通信不走流量，但 Mac 调用 Claude 和合成语音会用手机流量（每页不到 1 MB）。
- 校园 Wi‑Fi 通常会隔离同一网络下的设备，无线方式可能连不上，这时用热点或 USB。
- **随航（Sidecar）不能用**：它会把 iPad 变成 Mac 的第二块屏幕，iPad 上就没法同时用 GoodNotes 了。**AirPlay 镜像**也不行：它会占满 Mac 屏幕。两者都会影响你当前的操作。

## 一次性安装（约 10 分钟）

1. **Mac 端**
   ```bash
   git clone https://github.com/CradleStrife/GoodNotesTutor.git
   cd GoodNotesTutor && chmod +x setup.sh && ./setup.sh
   ```
   如果还没装 Claude Code：`curl -fsSL https://claude.ai/install.sh | bash`，然后**新开一个终端窗口**运行一次 `claude`，登录你的 Claude 账号，再输入 `/exit` 退出。程序走你的订阅额度：运行时会自动去掉 `ANTHROPIC_API_KEY`，避免误走 API 计费。

2. **iPad App**（需要完整版 Xcode，只有「命令行工具」不够）
   - 从 Mac App Store 免费安装 Xcode，装好后运行：`sudo xcode-select -s /Applications/Xcode.app/Contents/Developer`，再打开一次 Xcode，按提示下载 iOS 组件。
   - 在 iPad App 装好之前，也可以先只用 Mac 端：点 Mac 聊天框里的「讲解当前页」，同样会截 iPad 画面、在 Mac 上朗读，字幕显示在聊天框顶部。
   - `open ipad-app/GNTutor.xcodeproj` → 在 *Signing & Capabilities* 里给 **GNTutor 和 GNTutorBroadcast 两个 target** 都选上你的 Apple ID 作为 Team。如果提示 Bundle ID 被占用，就把 `com.cradle.gntutor` 改成别的，扩展的 ID 要同步改成「新 ID + `.broadcast`」。
   - 第一次打开 App 时，iPad 会询问是否允许访问「本地网络」，选允许（无线模式要用）。
   - 用 USB 插上 iPad，在 Xcode 顶部把运行目标选成你的 iPad → ▶︎。
   - 第一次装需要在 iPad 上做两件事：打开 *设置 → 隐私与安全性 → 开发者模式*（会重启）；在 *设置 → 通用 → VPN 与设备管理* 里信任你的开发者证书。
   - 用免费 Apple ID 签名的 App 7 天后会过期，到时插上 iPad 在 Xcode 里再按一次 ▶︎ 即可。

3. **第一次 `./run.sh` 时 macOS 会弹两个权限请求，都选允许**
   - 终端想使用**摄像头**：抓 iPad 画面走的是视频采集接口。
   - 终端想访问**其他 App 的数据**：要读 Mac 版 GoodNotes 里的原始 PDF。

## 每次使用

> 不需要每次打开 Xcode：App 已经装在 iPad 上了。免费 Apple ID 签名的 App **7 天后会过期**，到时打不开，插上 iPad、在 Xcode 里按一次 ▶︎ 重新装就行。
> Mac 端可以双击项目文件夹里的 **`讲解助手.command`** 启动，不用再敲命令（第一次如果提示无法打开，右键 → 打开）。

1. iPad 用 USB 连上 Mac（或者两台设备连同一个热点），打开「讲解助手」App → **开启字幕条** → 切回 GoodNotes，把小窗拖到屏幕下方（双指捏合可以调大小）。
   - 不插 USB 时，还要在 App 里点 ⏺ → 选「讲解助手」→ 开始直播，这样 Mac 才能截到 iPad 画面。
2. Mac 上运行 `./run.sh`。
3. 轻点小窗 → **▶︎ 讲解当前页**；讲解中按 **⏸** 暂停，思考阶段按 ⏸ 则直接停止。
4. **重播**：同一页、画面没变时再按 ▶︎，会直接重播上次的语音，不再调用 Claude，也不消耗 token。聊天框里每条回答下面也有「▶ 重播」；想换个角度讲，点「再讲深一点」。
5. **追问**：在 Mac 右侧弹出的聊天框里打字，按 Enter 发送，会自动附上 iPad 当前页。
6. **侧边提问**：选中回答里的一段文字 →「↗ 侧边提问」，或者点顶部的「↗ 侧边提问」。右边会展开一个侧栏：它从当前讲解**分叉**出一个独立会话，知道前面讲了什么，但问答内容不会写回主线，不会让主线上下文变长。关掉侧栏，这个分叉会话就结束。点聊天框的关闭按钮只是隐藏，下次讲解时会再弹出来；彻底退出点「退出」，或在终端按 Ctrl+C。

## 语音用的是什么

默认是**微软 Edge 的云端神经网络语音**（`edge-tts`，免费，音质好，需要联网；讲解文字会发到微软的语音服务）。没网或失败时，自动改用 **macOS 自带的离线语音**（`say`）。想一直用离线语音，就在 `config.toml` 里设 `[speech] engine = "say"`。

## 每次用多少 token

每条回答下面都会显示本轮的「新输入 / 缓存读 / 输出（其中思考）」，聊天框顶部显示今天的累计，每一轮的明细也记在 `workspace/usage.jsonl`。用的是订阅额度，后面的 $ 只是按 API 价格折算的参考值，不会另外扣费。

## 会话怎么分（省 token 的设计）

- **不放在一条无限长的对话里。** 每次讲解都要带一张截图（约 1.5–2k tokens）。对话越长，每一轮都要把前面所有内容重新发送一遍：虽然有缓存会便宜一些，但仍然算用量，回复也会变慢。
- **一份课件对应一个会话**，所有会话都在同一个工作区里（`workspace/claude/`，在 Claude Code 里属于同一个 project）。会话 id 记在 `workspace/sessions.json`，重启程序后用 `--resume` 接着聊。
- **每轮只发新信息**：当前截图，加上本会话里还没发过的前后页原文。同一页再按一次 ▶︎ 时不再重复发截图，而是让 Claude 换个角度讲得更深一些。
- **到阈值自动换新会话**：上下文超过 80k tokens 或满 16 轮，就开新会话，并把已讲过各页的「要点」（`workspace/notes/`）带过去，相当于手动做了一次 compact。聊天框里的「新会话」按钮可以随时手动换。
- 用 `--system-prompt` 替换掉 Claude Code 默认的编程助手提示词，并用 `--tools ""` 关掉所有工具，每轮少发上万 tokens。
- 聊天框里每条回答下面都有本轮的输入、缓存读、缓存写、输出 token 数，顶部显示当前会话上下文用了多少。

## 常见问题

| 现象 | 处理 |
|---|---|
| 按下后要等一会儿才开口 | xhigh 档会先思考。想快一点就在 `config.toml` 里把 `effort` 改成 `high` |
| 页码没对上 / 没匹配到 PDF | 看聊天框顶部「已索引 N 份 PDF」。macOS 通常不让别的程序读 GoodNotes 的数据，所以程序默认扫描「下载」「文稿」「桌面」里的 PDF；课件放在别处的话，把那个文件夹写进 `config.toml` 的 `pdf.extra_roots` |
| 小窗里没有 ▶︎ | 轻点一下小窗，控制键才会显示 |
| 聊天框显示「App 没打开」 | 打开 iPad 上的「讲解助手」并开启字幕条，再切走（App 没开字幕条就切到后台会被系统挂起） |
| 「没抓到 iPad 画面」 | USB：iPad 要解锁并信任这台 Mac，换一根支持数据传输的线，关掉正在用 iPad 画面的 QuickTime。无线：确认 iPad 上的屏幕广播在运行（状态栏有红色标记），并且两台设备在同一个热点 |
| 无线连不上 | 换成手机热点（校园网常隔离设备）；确认 iPad 上「设置 → 隐私与安全性 → 本地网络」里讲解助手是打开的 |
| 想改用 API 按量计费 | `config.toml` 里设置 `[claude] use_subscription = false`，并导出 `ANTHROPIC_API_KEY` |

日志在 `workspace/tutor.log`。不需要设备的自测：`.venv/bin/python tests/test_core_parts.py`。
