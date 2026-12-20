# JARVIS

SUMITUP's voice assistant for Windows. Say "hey jarvis" and talk to it like a
person. It answers out loud and runs your PC. It keeps listening for your next
question, and it stops as soon as you talk over it.

![The JARVIS dashboard: voice panel, telemetry and command console](docs/img/hud.png)

## Start it

```powershell
.\run
```

That's the only command. The first run installs what it needs and opens
JARVIS. Big downloads, like the image model and a local AI model, carry on in
the background while you use it.

You need:
- Windows 10 or 11 and a microphone;
- [Python 3.10+](https://www.python.org/downloads/);
- [Ollama](https://ollama.com), for the free local brain.

## Talk to it

Say **"hey jarvis"**, clap twice, or press **Ctrl+Alt+J**. Then just talk.

![JARVIS hears you, thinks and answers; you talk over it and it stops to listen](docs/img/conversation.gif)

- **It keeps listening.** After it answers, just say the next thing. You don't
  need the wake word again until you've been quiet for 10 seconds or said
  "that's all".
- **Interrupt it any time.** Start talking while it speaks and it stops to
  listen. Say "stop" and it goes quiet.
- **It knows its own voice.** It ignores itself coming out of your speakers,
  and the dashboard shows who it's hearing:

![The voice panel: waiting for the wake word, hearing you, JARVIS speaking, you talking over JARVIS](docs/img/voice-states.png)

It calls you SUMITUP, sir or master.

## Things to say

| Say | What happens |
| --- | --- |
| "Open YouTube and search for lo-fi beats" | Drives a browser for you |
| "Open Spotify" · "Volume 40 percent" · "Next track" | Controls apps, volume and music |
| "Take over and turn on dark mode in Settings" | Uses your mouse and keyboard ([screen control](docs/GUIDE.md#screen-control)) |
| "Remind me in 20 minutes to stretch" | Sets timers, alarms and reminders |
| "Draw a fox in the snow" | Makes a picture on your own GPU |
| "Remember that my server IP is 10.0.0.5" | Remembers facts, even after a restart |
| "Give me my briefing" · "How's my system doing?" | Reports the weather, your reminders and your PC's health |
| "Change your code so that …" | Edits its own code with Claude Code ([how](docs/GUIDE.md#changing-jarviss-own-code)) |
| "Go to sleep" | Stops listening until you say "hey jarvis" |

## Watch your PC

The dashboard opens when JARVIS starts; **Ctrl+Alt+D** brings it back. It
shows CPU, memory, GPU and disks live, and which apps are using the memory. The
orange mark on the GPU bar is the 6 GB limit for the local AI model. Whatever
doesn't fit under it runs from system RAM.

<img src="docs/img/telemetry.png" alt="Telemetry: CPU, system RAM by app, GPU memory with the 6 GB model limit, disk space" width="440">

## Pick a brain

By default it runs a local model through Ollama: free, private and on your
GPU. Every model you've downloaded shows up as a button on the dashboard. To
use Gemini, Claude or OpenAI instead, add an API key to `.env`.

## Settings

It all works without any changes. To change something, edit `.env`; the first
run creates it. [.env.example](.env.example) explains every option. The ones
you're most likely to want:

| Setting | Default | What it does |
| --- | --- | --- |
| `JARVIS_USER_TITLES` | `sir,master` | What it calls you, besides SUMITUP |
| `JARVIS_CONVERSATION_TIMEOUT` | `10` | Seconds of silence before it stops listening |
| `JARVIS_BARGE_IN` | `true` | Lets you talk over it to interrupt |
| `JARVIS_OPEN_MIC` | `false` | Answers anything you say, with no wake word |
| `JARVIS_OLLAMA_MAX_VRAM_GB` | `6` | GPU memory the local AI model may use |
| `JARVIS_EDGE_TTS_VOICE` | Ava | Its voice |

## If something's wrong

- **It doesn't hear you:** check the microphone in Windows sound settings,
  then lower `JARVIS_VOSK_VOICE_THRESHOLD` in `.env`.
- **It mishears you while it's talking, or stops on its own:** your speakers
  are drowning you out. Use headphones or a microphone with echo
  cancellation, or set `JARVIS_BARGE_IN=false`.
- **"Local models unreachable":** start the Ollama app.
- The [guide](docs/GUIDE.md#troubleshooting) has more.

## More

- [Guide](docs/GUIDE.md): every feature, manual setup, screen control,
  self-editing and how the project is laid out.
- [Release notes](docs/RELEASE_NOTES.md) · [Benchmarks](docs/BENCHMARKS.md) ·
  [GPU and RAM review](docs/GPU_RAM_REVIEW.md) · [Code review](docs/CODE_REVIEW.md)
