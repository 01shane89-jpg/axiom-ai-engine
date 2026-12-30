# Get Sam on your own computer

Sam is a private AI assistant. Her chat model runs on your computer, so your chats and files stay with you.
You don't need an account, and nobody else can see your chats.

## What you need

- **Windows** 10 or 11 (Intel or AMD), or a **Mac with an Apple chip** (M1 or newer).
- At least 8 GB of memory; 16 GB is better.
- About 12 GB of free disk space.
- Internet for the setup. The downloads are 4 to 7 GB, so use a connection without a data limit.

The setup looks at your computer and picks the model. With 8 GB of graphics memory, or a Mac with 16 GB, you get the
better one (9B). Otherwise you get a smaller one (4B), which knows less and makes more mistakes. On a Windows computer
without a graphics card the answers also come slowly.

## Windows

1. Click Start, type `PowerShell`, and open **Windows PowerShell**.
2. Paste this line and press Enter:

   ```powershell
   irm https://raw.githubusercontent.com/01shane89-jpg/axiom-ai-engine/main/team/install-windows.ps1 | iex
   ```

3. Wait until it says **Done**. Then double-click **Sam** on your desktop.

## Mac

1. Press Command + Space, type `Terminal`, and open it.
2. Paste this line and press Enter:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/01shane89-jpg/axiom-ai-engine/main/team/install-mac.sh | bash
   ```

3. Wait until it says **Done**. Then press Command + Space, type `Sam`, and open her.

On a Mac you type to Sam, or use the Mac's own dictation. Her **Talk** button doesn't work there yet. She can read her
answers out loud on both.

## First steps

- Just ask something. The first answer takes longer, because the model is still loading.
- To let her read your files, press **Folders** on the left, then **+ Add**. She sees only the folders you add.
- She asks before she runs a command or looks something up online.
- She can be wrong. Check facts, names and numbers before you use them.

## Update, or fix something

Close Sam and paste the same line again. Your chats and settings stay. If a download breaks off, the same line goes on
where it stopped.

If it stops with a message, send that message to the person who gave you this page.

## Remove Sam

Close Sam and delete these. The second folder holds your chats and settings.

| | Windows | Mac |
|---|---|---|
| Program and models | `%LOCALAPPDATA%\Programs\Sam` | `~/Library/Application Support/Sam` |
| Your chats and settings | `%LOCALAPPDATA%\AxiomAIEngine` | `~/.axiom-ai-engine` |
| Shortcuts | **Sam** on the desktop and in the Start menu | `~/Applications/Sam.app` |

## What gets downloaded, and from where

Each file comes from the project that publishes it and is checked against its published fingerprint (SHA-256).

| Part | From | License |
|---|---|---|
| Chat model Qwen3.5 (9B or 4B) | Hugging Face, `lmstudio-community` | Apache-2.0 |
| Engine llama.cpp | GitHub, `ggml-org/llama.cpp` | MIT |
| Voice Kokoro | Hugging Face, `fastrtc/kokoro-onnx` | model Apache-2.0, program MIT |
| Hearing Whisper (Windows only) | Hugging Face and GitHub, `ggerganov` / `ggml-org` | MIT |
| Python and its packages | python-build-standalone and PyPI, through `uv` | each their own open license |
