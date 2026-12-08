# GoodNotesTutor

English · [中文](README.zh-CN.md)

Claude explains the page you're reading in GoodNotes on an iPad.

A small subtitle window floats over GoodNotes. Tap ▶︎ and the Mac grabs the iPad screen, finds that page in the original lecture PDF, and asks Claude to explain it and how it connects to the pages around it. The Mac reads the explanation aloud, and the iPad shows it sentence by sentence as subtitles. A chat window on the Mac takes follow-up questions, with the current page attached.

I built it for my own revision: I read slides on the iPad, and wanted a tutor that could see the same page without me leaving GoodNotes.

> **Why a picture-in-picture window?** iPadOS doesn't let one app add buttons to another app's screen. Picture-in-picture is the only thing that stays on top of GoodNotes, so the subtitles and the ▶︎ / ⏸ controls live there.

## How it works

```
iPad: GoodNotes + picture-in-picture subtitle window (SwiftUI)
   │  USB · usbmuxd: ▶︎ / ⏸ and subtitles     USB · screen capture (the interface QuickTime uses)
   ▼
Mac: screenshot → Vision OCR → find the page in the original PDF (TF-IDF)
     → claude -p (stream-json) → split into sentences → text-to-speech
     → subtitles pushed back to the iPad; full text and follow-ups in a chat window
```

Without USB it switches to the same Wi-Fi or hotspot: the Mac finds the iPad over Bonjour, and a ReplayKit broadcast extension hands over a single frame whenever the Mac needs a screenshot. Plugging the cable back in switches back to USB. Sidecar and AirPlay mirroring were ruled out because both take over a screen you're using.

| Part | What it does |
|---|---|
| `ipad-app/` | SwiftUI app (iPadOS 17+, generated with XcodeGen). Draws subtitles into an `AVSampleBufferDisplayLayer` and opens it in picture-in-picture; sends ▶︎ / ⏸ to the Mac |
| `ipad-app/Broadcast/` | ReplayKit broadcast extension for wireless mode. Keeps the latest frame and returns it as a JPEG on request |
| `mac-capture/ipadcap.swift` | Turns on the CoreMediaIO screen-capture device, grabs the USB iPad's screen with AVFoundation, and runs Vision OCR |
| `tutor/core.py` | Main state machine: idle → thinking → speaking ⇄ paused |
| `tutor/claude_session.py` | Long-running `claude -p --input-format stream-json` process, one session per PDF, with automatic rotation and `--resume` |
| `tutor/pdf_index.py` | Indexes lecture PDFs and matches the screenshot's OCR text to a page |
| `tutor/speech.py` | Pre-synthesizes sentences with `edge-tts` (falls back to macOS `say`), plays them, and pushes each subtitle as it starts |
| `tutor/ipad_link.py` | Connection to the iPad: usbmux over USB, then Bonjour, then usbmux over Wi-Fi; heartbeat and reconnect |
| `tutor/ui/chat.html` | Chat window (pywebview) |

The Mac and iPad exchange one JSON object per line: `play`, `pause`, `explain` and `stop` from the iPad; `{"t":"state", "state":…, "text":…}` from the Mac.

## Keeping token use down

Every explanation carries a screenshot, so a single endless conversation gets slower and more expensive with each turn. Instead:

- **One session per PDF.** Session ids are saved, so restarting picks up where it left off.
- **Only new information each turn**: the screenshot, plus text from neighbouring pages that this session hasn't seen yet.
- **Replay is free.** Pressing ▶︎ again on an unchanged page replays the last audio without calling Claude.
- **Automatic rotation.** Past 80k tokens of context or 16 turns, it starts a fresh session and carries over short notes on the pages already covered, a manual compact.
- **No coding-assistant overhead.** It replaces Claude Code's default system prompt and turns off all tools, saving over ten thousand tokens per turn.
- **Side questions fork.** Selecting text and asking a side question opens a forked session that knows the context but never writes back into the main one.

Each answer shows its input, cache-read and output tokens, and the chat window shows the day's total.

## Requirements

- A Mac (built and tested on Apple Silicon) with Python 3.11+
- An iPad running iPadOS 17 or later, and a USB cable that carries data
- Full Xcode (not just the command-line tools) and [XcodeGen](https://github.com/yonaskolb/XcodeGen)
- [Claude Code](https://claude.com/claude-code), logged in. By default it uses your Claude subscription: `ANTHROPIC_API_KEY` is removed from the child process so it doesn't bill the API by accident

## Setup

```bash
git clone https://github.com/CradleStrife/GoodNotesTutor.git
cd GoodNotesTutor && ./setup.sh
```

`setup.sh` creates the virtual environment, copies `config.example.toml` to `config.toml`, builds the Mac capture tool and generates the Xcode project.

Then install the iPad app:

1. `open ipad-app/GNTutor.xcodeproj`, and under *Signing & Capabilities* pick your Apple ID as the team for both targets, **GNTutor** and **GNTutorBroadcast**. If the bundle ID is taken, change `com.cradle.gntutor` to something unique; the extension's ID must be that ID plus `.broadcast`.
2. Plug in the iPad, choose it as the run destination and press ▶︎. The first time, turn on *Settings → Privacy & Security → Developer Mode* and trust your certificate under *Settings → General → VPN & Device Management*.
3. Apps signed with a free Apple ID expire after 7 days; press ▶︎ in Xcode again to reinstall.

The first `./run.sh` asks for two permissions: camera access for Terminal (screen capture of the iPad goes through the video-capture interface), and access to other apps' data (to read the original PDFs from GoodNotes for Mac).

## Use

1. Open the app on the iPad, start the subtitle window, switch back to GoodNotes and drag the window to the bottom of the screen.
2. Run `./run.sh` on the Mac, or double-click `讲解助手.command`.
3. Tap the window → ▶︎. Tap ⏸ to pause.
4. Type follow-up questions in the Mac chat window.

Explanations are in Chinese with key terms kept in English, as I use it. Set `language = "en"` under `[ui]` in `config.toml` for English explanations, and pick an English `voice` under `[speech]` (for example `en-US-AriaNeural`). The interface text is in Chinese.

## Tests

```bash
.venv/bin/python tests/test_core_parts.py   # no iPad needed: sentence splitting, PDF matching,
                                            # session rotation with a fake claude, usbmux handshake
./check.sh                                  # full self-check, written to workspace/check.log
```

## Privacy

- Screenshots of the current page, including any handwriting on it, are sent to Anthropic through Claude Code.
- With the default `edge` voice, the explanation text is sent to Microsoft's online speech service. Set `engine = "say"` under `[speech]` to keep speech offline.
- Logs, sessions and token usage stay in `workspace/`, which is not tracked by git.

## Status

A personal project, built around my own setup. Expect rough edges, especially in wireless mode.

GoodNotesTutor is not affiliated with or endorsed by Goodnotes Limited.

## License

[MIT](LICENSE). It depends on [PyMuPDF](https://github.com/pymupdf/PyMuPDF), which is licensed under AGPL-3.0.
