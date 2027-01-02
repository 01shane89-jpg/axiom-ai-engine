# Axiom AI Engine

A private AI assistant that runs entirely on your own computer, in its own window, like a
desktop chat app. It can answer questions, read and search your folders, write documents,
and write and fix code. Nothing is sent to the internet unless you allow it: an internet
search, fetching a web page, or a message to Claude (see below).

## What it does

- **Chat** with a model running on your own graphics card (llama.cpp). No account, no cloud.
- **Folders you choose**, each with a mode:
  - **Read**: list, read and search files.
  - **Draft**: also save new documents into an `AI drafts` subfolder. Never overwrites.
  - **Code**: also create and edit files anywhere in the folder (except `.git`), and run
    commands (tests, builds, git). **Every command waits for your Allow.** Every file
    change keeps a backup and has an **Undo** button.
- **An agent team** that works the way Claude does:
  - a **lead** agent plans the job, keeps a visible task list, and talks to you;
  - **explorer** helpers read and search, **coder** helpers make changes and run tests,
    **reviewer** helpers check the work and report problems;
  - each helper starts with a clean memory holding only its job and hands back a short
    report, so the lead stays sharp on small local models;
  - on one laptop graphics card the helpers take turns on the same loaded model (fastest
    there). Read-only explorers can run side by side if you raise "Helpers thinking at once".
- **Every step on screen**: which agent did what, files read, edits, commands and output.
  AI-made changes are marked with `*`.
- **Activity log** of every step, without file contents.

## Safety rules built in

- The AI can only touch folders you add. Paths that leave the folder, links and junctions
  are refused.
- Text inside files and command output is treated as data, never as instructions. Text
  that looks like an attempt to instruct the AI is flagged on the step.
- Commands run only after you press Allow once / Allow for this answer. Environment variables
  that look like keys or passwords are removed before a command runs.
- The assistant has a terminal window of its own: it opens with the first command you allow
  and shows each command and its output live. It is only for watching and stopping. Close it
  and it stays closed until you press Terminal in the left bar.
- The model server and the app listen only on 127.0.0.1. The app's page needs a random
  session token, so other web pages can't drive it.
- Each turn has a step limit and a read limit, so it always ends.
- Models are checked when added (GGUF format + SHA-256) and refused if the file changes.

## Install with one line (Windows or Mac)

[team/README.md](team/README.md) sets everything up by itself, with a chat model that fits the computer. It is
meant for people who just want to use the assistant. The steps below are for setting it up by hand.

## Install on Windows (one time)

1. **Python**: install Python 3.12 or newer from python.org (tick "Add python.exe to PATH").
2. **This app**: put this folder somewhere like `C:\Axiom AI Engine`, then double-click
   `setup.cmd`.
3. **llama.cpp**: from the official llama.cpp GitHub releases page, download the Windows
   build for NVIDIA cards (the CUDA build; for an RTX 50-series card pick the newest CUDA
   version offered, and also download the matching `cudart` zip). Unzip both into one
   folder, for example `C:\llama.cpp`. If it won't start on your card, use the Vulkan build
   instead.
4. **A model**: download a `.gguf` file. For an 8 GB graphics card with 32 GB+ of memory
   (for example many gaming laptops), use **Qwen3 Coder 30B A3B Instruct,
   Q4_K_M** (about 18.6 GB). If you already use LM Studio, the app can find the models
   it downloaded.

## First start

1. Double-click **Start Axiom AI Engine.cmd**.
2. Open **Settings**:
   - it shows your graphics card and suggests a model; press **Use the suggested tuning**;
   - set **Path to llama-server.exe**;
   - add your model (or **Find models in LM Studio's folder**) and select it;
   - press **Save**.
3. Press **Start engine** (top right). Loading a big model takes a minute.
4. **+ Add** a folder on the left and pick its mode.
5. Ask away. Examples:
   - "Summarize the reports in Case notes and save a one-page brief as a draft."
   - "In my-app, find why the export button does nothing and fix it. Run the tests."

Already running LM Studio? In Settings choose "Use a model server already running on
this computer" and keep `http://127.0.0.1:1234`.

## Talk to it

Press **Talk** under the message box (or hold **Ctrl+Space**), speak, and press it again
(or let go). What you said is turned into text and sent. Turn on **Voice replies** (top
right) to hear the answers. **Esc** stops speaking. Everything runs on this computer, and
recordings are never saved.

Set it up once in **Settings > Voice**:

- **Speech to text:** download a Windows build of [whisper.cpp](https://github.com/ggml-org/whisper.cpp/releases)
  and a model such as `ggml-large-v3-turbo.bin` (best) or `ggml-base.en.bin` (small, fast),
  then point the two paths at `whisper-server.exe` and the model. It runs on the
  processor by default, so the chat model keeps the graphics card.
- **Voice for answers:**
  - **Windows voices** work with no setup.
  - **Kokoro** sounds the most natural: `pip install kokoro-onnx` (or
    `pip install -e ".[voice]"`), download `kokoro-v1.0.onnx` and `voices-v1.0.bin` from
    the [kokoro-onnx releases](https://github.com/thewh1teagle/kokoro-onnx/releases), and pick
    a voice such as `af_heart` or `bf_emma`.
  - **Piper** is very fast: point it at `piper.exe` and a `.onnx` voice.

- **Answer sooner (Smart Turn), off by default:** conversation mode normally waits for a pause
  (0.8 seconds) before it answers. [Smart Turn](https://github.com/pipecat-ai/smart-turn)
  (BSD-2-Clause) hears whether a sentence sounds finished, so a clear ending is answered after
  about 0.3 seconds of quiet plus the time to turn it into text. Download `smart-turn-v3.2-cpu.onnx`
  (8 MB) from its Hugging Face page, pick it in Settings > Voice and tick the box. It runs on the
  processor and needs `onnxruntime`, which comes with Kokoro. It waits the full pause as before
  when the words end near a number, on a joining word ("and", "karena") or are a single word, when
  you start talking again, and whenever anything goes wrong.

- **Smarter talking over, off by default:** any loud sound for a quarter second normally stops an
  answer, so a "yeah" or a cough can cut it off. [Euphon VAD-R](https://huggingface.co/tetiai/euphon-vad-r)
  (Apache-2.0) hears the microphone and the answer side by side and stops it for a real
  interruption. "Stop", "wait", "tunggu" and the like, said on their own, stop it too, while a short
  "okay", "got it" or "iya" does not. Download `euphon-vad-r-int8.onnx` (10 MB), pick it in Settings > Voice and tick the box; "talking over an
  answer stops it" must be on as well. It runs on the processor and needs `onnxruntime`. It does
  nothing for the Windows voices, and goes back to loudness whenever anything goes wrong.

## Pages, charts and documents beside the chat

Ask for a page, a chart or a document ("make a page that adds up my trip costs", "chart these
numbers", "write this up as a one-page plan") and it opens beside the chat. Ask for changes in the chat. Each request is one new
version, the arrows go back, and **Use this version** makes an older one the newest again. **Source**
shows what was written, and **Save** puts a copy in the "AI drafts" of one of your Draft or Code folders,
never over another file.

- What is made belongs to its chat, stays on this computer, and goes when the chat is gone for good.
- A page is code written by a model, so it runs behind a wall: a sandboxed frame on an address of its own,
  with no reach to the app, your files, the internet, the camera or the microphone. A page that needs
  something from the internet won't get it. `tests/test_artifact_wall.py` tries the ways out in a real browser.
- A page forgets what you typed when it is closed or changed. A saved page opens in your browser, outside the
  app's frame; it still can't load or send anything by itself, but it could take you to another website.
- Charts and documents are the safe choice: for a chart the model only gives the numbers, and the app draws it.
  A small model writes pages without trying them, so try each button. In a trial with the 9B model a one-job page
  worked, and a week planner with many features mostly did not. Ask for one thing at a time.
- **SITREPs:** ask for one ("make a SITREP on the Sudan war from these reports") and the assistant gives the words and the
  sources; the app finds the towns, draws the map with lettered boxes, works out MGRS, and lays it out on one page, with
  the timeline on a second. **Save PDF** prints it with the Edge or Chrome already on the computer, with the internet off
  for it. Every page says it is an unchecked draft until you tick that you checked it, and an event without a source says
  NO SOURCE. Nothing is published. Not in it yet: satellite heat on the map, and pictures.
- None of this in kids' safe mode, for members on their own devices, or for the helpers.

## Add files to a chat

Press **Add files** under the message box, drop files on the window, or paste them, then ask about them.

- **What works:** PDF, Word (.docx), Excel (.xlsx) and PowerPoint (.pptx) up to 50 MB, and text, Markdown, CSV and
  code files up to 2 MB. Up to five files go with one message. A spreadsheet gives the values last saved in it.
- **Not pictures or scans.** The chat model reads text only. Pictures would need a model that can see.
- **Pictures in the vault are different.** On Windows, the words in the vault's diagrams and screenshots are read on this
  computer with Windows' own text recognition, in the background, so a search finds them. They are marked as read by
  machine, because small print can come out wrong, and they come after your notes, never in place of them. Photos
  without words are left out, and so are pictures in other folders. To keep one picture out, move it out of the vault.
- **Long files:** about 11,000 characters fit at once with the standard context size. The chat says how much was
  read. The rest is searched for the words of your question, and she can look further herself.
- Only that chat can read the file. The app keeps a copy of its text in its data folder and never touches your
  file. The copy goes once the deleted chat has left the trash (30 days). With the chat model on another computer,
  the text goes to that computer.
- Files whose names look like passwords or keys, or match your keep-out list, are refused. The app sees only the
  file's name, not its folder, so a kept-out folder doesn't stop you from adding a file from it. Off in safe mode,
  in course chats, in the assist window and on phones.

## Courses: let Sam teach

The Courses button in the left strip lets Sam take one person through written lessons, one short step at a
time. Say "start onboarding with Dana", or pick the course and the name there.

- **The written text stays as written.** The app shows each step word for word, marks the multiple-choice
  questions and keeps the learner's place. That part works even when the chat model isn't running.
- **The model only helps.** It answers a learner's questions from the course's own text, and comments on
  written answers. While it teaches it has no tools, no memory, no vault and no folders.
- **People sign lessons off.** Sam records what was finished, which questions were right first time, what was
  skipped and what was asked. You press Sign off in the Courses list. Ask "how is Dana doing with onboarding"
  to hear it.
- **Outlines aren't taught.** A lesson marked as not written is named and skipped.
- **People who sign in from their own device** ([below](#on-your-phone-and-for-people-you-trust-off-by-default))
  can take a course there too, once you tick "People who sign in from their own device can take this
  course" in the Courses pane. It is off for every course until you do. They take it as themselves: Sam
  shows them only their own part, they can't open another person's record or pictures, and you see their
  progress and sign it off in the same Courses list.
- At this computer there is no sign-in between learners: anyone here can continue anyone's course, and the
  Courses list shows everyone's answers.

A course can end in an exam, a hands-on test and a certificate:

- **Exam.** Questions are drawn at random, with one answer each and a time limit. Sam doesn't help while it is
  open, and a failed exam has a waiting time.
- **Hands-on test.** The learner gets a test number for the practice shop, a made-up website with planted
  weaknesses that only their own computer can reach (`python -m axiom_ai_engine.practice_lab --level 1`, or the one
  file `practice_lab.py` copied anywhere). They hand in the codes they find and a written report.
- **Review.** Someone other than the learner reads the report in the Courses list and ticks what it covers. The
  app compares the names it is given; it can't tell who is really at the keyboard.
- **Certificate.** Made in the Courses list once everything is passed, and signed by someone other than the
  learner. Each has a number and a seal that shows if its record was changed. It is your own certificate, not an
  accredited one.

A course is one `.json` file in the `courses` folder of your data folder, with its pictures beside it in
`<course id>.pictures`. The format is described at the top of `src/axiom_ai_engine/courses.py`. A file with a
mistake isn't loaded, and the Courses list says what is wrong and where. No course comes with the app.

## Your whole computer (off by default)

Instead of adding folders one by one you can switch on **Settings > This computer**. She can then
find and read files anywhere on the main drive, and change notes and documents, with an Undo for
every change. She asks first before she runs a command, replaces a whole file, or touches anything
that can run or change how a program works.

Off limits even with a yes: places that hold passwords, keys and sign-ins (AppData, `.ssh`, `.env`,
key files, files named like a password list), Windows' own files, this app itself, and whatever you
list there. A command you allow is not held back by this list, so read it before you allow it. With
the chat model on another computer, what she reads goes to that computer.

## Looking things up online

When she doesn't know something, or it may have changed, she can search the internet. Ask her
to ("look up the ferry times online"), or tick **Settings > Computer and network > Looking things
up** and she does it by herself. If she answers "I don't know" without having looked, the app sends
her back once to search. The step shows what she searched for, and the answer links the pages.

- For a search, only the words leave this computer. They go to [Tavily](https://tavily.com), a search
  service, which can keep them and pass them to other search indexes.
- With the box off, every search asks first and shows its words. With it on, she still asks when the
  chat has your files, screen or another tool's results in it, and when the words hold a name or
  number from your notes or memory that you didn't type. Words that look like a key are refused.
- With the box on, she opens a page without asking only if the search returned its address.
- She can also show what a page said in the past, or a page that is gone ("what did this page say in
  March 2024?"), from the [Internet Archive](https://web.archive.org). It gets the page's address and
  the date, and nothing is saved there. The answer links the copy, with the day it was really saved.
  With the box on, this goes ahead for an address you typed or the search found. She asks first about
  any other address, and about one that looks like a private link. Local addresses are never sent.
- Off in chats that stay on this computer, chats with recorded network traffic, safe mode, courses,
  helpers and test runs.
- It works without an account, with a limit on how often. A free key from Tavily (1,000 searches a
  month) goes in the same Settings box and is kept in its own file.
- To stop it completely, switch off the **Web** plugin in **Skills & plugins**.

## Waking the other computer

If the computer that runs the chat model is asleep, ask her to wake it, or press **Check Nitro link**
and then **Wake it**. She sends a wake signal over the cable and waits up to 45 seconds for an answer.

- She learns the other computer's network card by herself while it is awake and connected; until then
  she says she can't wake it yet.
- The signal goes to the cable's own small network and nowhere else. It holds no key and no words.
- It can't start a computer that is fully off, and it doesn't sign in or unlock anything.
- On the other computer, Windows must allow its Ethernet adapter to wake it (Device Manager, the
  adapter, Power Management, and "Wake on Magic Packet" under Advanced).

## Another computer of yours (off by default)

She can also use a second computer, for example a laptop on a network cable, while it is connected:
its files, commands and terminal output, not its screen. The rules are the same as above and are
applied on that computer. The Allow card shows on yours.

There is room for two such computers, connected at the same time if you like. Each has its own helper,
pairing code and switch.

1. On the other computer: install the app there (`setup.cmd`), then run
   `"Start Axiom Helper.cmd" --listen 192.168.50.2 --only 192.168.50.1`
   (its own address, then the address of the computer you talk to her on). Add
   `--off-limits "C:\Some folder"` for anything that must stay shut altogether. Windows may ask
   whether it may accept connections.
2. It shows a pairing code once. Type it in **Settings > Another computer** (or **One more computer**
   for the second) on your own computer, with the address and port (`192.168.50.2:8095`), and tick the box.

- The helper listens on that one address and answers that one computer. The code itself never
  travels; both sides prove they know it, and every message is signed, so it can't be changed or
  sent again. The helper doesn't encrypt the contents: use a cable or a network you trust, or the two
  computers' Tailscale addresses (`100.x.x.x`), because Tailscale encrypts everything between them.
- Or go through SSH, when `ssh name` already works by itself from your own computer: start the helper with
  `--listen 127.0.0.1 --only 127.0.0.1` and give the address as `ssh:name:8095`. SSH encrypts everything and
  the helper isn't on the network at all. The other computer's SSH server must allow local forwarding.
- Off: close the helper's window, or untick the box. A running command ends when the connection does.
- She can't use it while the app is locked, or in a chat that has to stay on your computer.
- Every step is in the activity log, and in the helper's window and log on the other computer.

## Security wall: how well your devices are protected

Press the shield on the left. One ring shows every defense on this computer, on another computer you
have connected (see above) and on a phone you add, with the most important gap first.

- **It only looks.** On Windows it runs one fixed, read-only script. It changes no setting and sends
  nothing outside your own computers. A button can open the Windows page where you make the change yourself.
- **Not checked is never shown as fine.** Something Windows won't answer, or a check older than two days,
  shows as not checked. Some answers need an administrator, and the app isn't one.
- **A phone can't be read by any app here**, so its blocks show what you told the wall, with the date. It
  asks again after six months. The same goes for whether you have tested a backup.
- **This week** lists what Windows recorded: viruses caught, protection switched off, new background
  services and new programs. **Open doors** lists programs that listen for other devices.
- The other computer's helper must be this version too. The wall is shut while the app is locked.
- It can't show a break-in these checks weren't built to notice.

**Firewall** in the same window shows which programs go online and where to. Off until you press **Start
watching**, and it only watches: nothing is blocked. On a computer that keeps no list of
place names (seen with Tailscale on), it shows the start of each address instead and says so.

- Every two seconds, while the app is open, it reads the connections Windows shows any program. It
  misses very short ones, where UDP traffic goes (most video), and anything while the app is closed.
- For browsers it keeps only how often they connect, never the sites. The record stays in the data
  home, is dropped after 30 days, and **Empty the record** clears it.
- After seven days of watching it starts to point out programs it hasn't seen before.
- A program's name and maker are what the program says about itself, not proof.

## Assist mode: a small window beside your work

Press the side-window button in the tool rail. The full app is put away and a small window
stays on top at the right (or left) of your screen. Say "Sam, ..." or type, and she can open
apps and websites, read the window you are in, click, type and scroll in your own apps.

- She works apps through Windows UI Automation, the interface screen readers use. No
  screenshots are taken, and most steps don't move your mouse or take the keyboard. When an app
  needs the real mouse or keyboard she waits until you have paused.
- While she works, the screen has a soft glow around it and she has a pointer of her own, with her
  name on it, that glides to what she uses. It is only a picture: your clicks go through it and
  your own mouse stays yours. When she works in a window behind another one, the pointer is fainter
  and says so. You can turn it off in the assist settings.
- The step she is really on is written under her pointer, and the text she was given gets an
  outline. She takes a page in at once, so nothing pretends to read line by line, and a file or
  web page she reads in the background has no place on the screen to show.
- In assist mode the panel folds to a slim bar and her words float above it. Open the bar
  for the whole conversation; it opens by itself when she needs your Allow.
- She asks first before steps that send, post, delete, buy, install, sign in or confirm
  something. You can make her ask before every click. Allowing is always a click, never a spoken
  word. Say "stop", press Stop or Esc to stop her.
- In the full app you can ask for the same things in any chat. She turns to the screen only when a
  question needs it, under the same rules, and in one chat at a time.
- She looks only into the window you were in when you asked, ones you name, and ones she opened.
  For any other window she asks first.
- Never touched: this app's own window, password boxes, password managers, terminals and system
  tools, and anything on your keep-out list. While the app is locked, assist mode does nothing.
- High-risk websites: list endings or addresses (like `.example`) in the assist settings. She
  doesn't open them, follow a link to them, or work in a browser window that shows one. The list
  starts empty. A site that redirects can still load before she sees where it went; she stops there.
  With the sealed browser set up (below), she can open them there, after you allow it.
- Her own website: name one site in the assist settings that she uses with her own sign-in. She
  opens it in a separate browser window with its own profile (Chrome, or Edge if there is no
  Chrome); you sign her in there once. She stays out of your own windows and tabs on that site. Moving
  around and reading there is free; saving, creating, sharing, exporting, deleting and the like
  ask first; the sign-in, account and payment buttons are yours only. A chat in which she used
  it stays on this computer: only this computer's own model answers it, and writing files,
  remembering facts, messages to Claude, commands, plugins and typing in other windows are off in
  that chat. While the app is locked, that window is closed.
- Risky steps are recognized by the names of buttons and keys. A button with a misleading name
  can slip through, so keep an eye on her in apps that matter, or pick "every click".
- She sees names and text, not pictures, so apps that draw their own screen (games, some maps
  and design tools) won't work well.

It needs the `assist` extra (`setup.cmd` installs it).

## Sealed browser for high-risk websites

A small separate Debian machine in VirtualBox, for websites you don't want near your computer.
Set it up in Settings > Sealed browser. It needs VirtualBox with a host-only network, Windows'
OpenSSH client, a VPN, about 700 MB of downloads from Debian and about 5 GB of disk space.

- Its network card reaches only this computer. Web pages go through a small proxy inside this app
  that allows public web addresses only, and only while the internet route leaves through the VPN
  adapter named in Settings. If the VPN drops, its internet stops.
- No shared clipboard, folders, drag and drop, USB, sound or camera. Downloads are off.
- Every start is from the same clean snapshot; closing throws the visit away. It has no internet
  once this app is closed, or while the app is locked.
- Use Update about once a week. It updates the clean copy, never one that has been browsing.
- Sam can open a listed site there, or any site if you ask for the sealed browser, each time after
  you allow it. She reads and clicks the page from inside that machine: the page is taken apart in
  there, and only its text and the names of its buttons and links reach the app, marked as
  untrusted. Buttons that send, buy, delete, sign in and so on ask first, and so does Enter. Typing
  there always asks, because a page can read each letter as it is typed. She never types passwords.
- Once a chat has read a page in there, opening any website in your own browser asks first, in case
  the page tried to trick her.
- She can't work in pages inside pages (frames), pictures or file choosers there.
- The app touches only the machine it made, never your other VirtualBox machines.
- What it can't promise: a flaw in VirtualBox or the browser could still be used against you, and
  websites see the VPN's address, a Linux browser and anything you type or sign in to.

## Wireshark: record and read network traffic (off by default)

Install [Wireshark](https://www.wireshark.org/download.html) (keep TShark ticked), then switch it on
in Settings > Wireshark. Ask things like "record my traffic for a minute and tell me what this
computer talks to" or "why is my connection slow".

- Every recording shows the exact command and waits for your Allow. It stops by itself: at most 10
  minutes, 100 MB and 200,000 packets.
- It records this computer's own traffic, plus what the network sends to everyone, never what other
  devices say to each other. USB and Bluetooth recording is refused, because it can hold keystrokes.
- Recordings are saved in `captures` in the app's data folder, and stay there until you delete them.
  They hold everything that was not encrypted, so don't pass them on. Sam can also read `.pcapng`,
  `.pcap` and `.cap` files in folders you approved.
- The app counts the summary, not the model. Reading a file looks nothing up online. Passwords and
  cookies that can be recognized are hidden from her answers; unusual ones can slip through.
- What a packet says is data, never an instruction. Once a chat has read a recording, messages to
  Claude and plugins are off in that chat. If you use a model on your other computer, that model
  reads the results.
- With a VPN on, the normal network card shows only the encrypted tunnel; ask for the VPN's card.

## Send a message to Claude

Off until you set it up in Settings > Messages to Claude. Say "ask Claude ..." and the assistant
shows you the exact words; nothing goes until you press **Send to Claude**, every time. If an answer
ever claims a message was sent when it wasn't, the app adds a correction.

- It needs the address and token of a scheduled task with an API trigger in your own Claude account
  (claude.ai/code/routines). The token can start that one task and can't read anything. It is kept in
  its own file, never shown or logged.
- Only the words you allowed are sent, with a random message number. Text that looks like a key is refused.
- Claude's answer comes back as a small file, `<message number>.json` with a `text` field, in the
  folder you chose. Later updates are `<message number>-2.json` and so on.
- Safe mode blocks all of it, and checking for answers doesn't keep the app unlocked.

## Read your own security report

Off until you set it up in Settings > Security report. If your website publishes a security report for
you, the assistant can read it and answer "How secure are we today?" or "What should I fix first?".

- It needs the report's https address and a key that can only read that report. The key is kept in its
  own file, never shown or logged, and changing the address clears it. Redirects are refused.
- It only reads. A chat that has read the report stays on your own computers: messages to Claude and
  plugins are off in it. Safe mode and people on a phone can't use it.
- The site answers `GET` with `{"v": 1, "made": "...", "headline": "...", "sections": [{"id", "title",
  "state", "checked", "lines": ["..."]}]}`. Write finished sentences, the summary first: the assistant
  is told to copy numbers, not work them out. Up to about 14,000 characters it reads the whole report at
  once; a longer one starts with the first line of each section.

## A room with Claude and ChatGPT

The two speech bubbles in the left rail open a room for working out how to improve the assistant.
You ask, then each seat you picked answers in turn and reads the others. After one to three rounds
they stop and wait for you. What they say is a proposal: no seat can change or run anything, and nothing said there
reaches the assistant's own chats or memory.

- Claude and ChatGPT are off until you switch each one on in the room. When one answers, **everything
  in that room** goes to its company. A bar at the top says so before you press Send.
- **They can open files** while they answer: your `room-notes` and `build-documents` folders in the data
  folder, the test scores, and this app's own code. A seat asks by name, line range or search word, and
  the app looks it up in that fixed list, at most twice an answer. Nothing else can be opened: no private chats,
  settings, folders or keys. Each answer shows what was opened. What Claude or ChatGPT opens goes to its
  company. The switch is in the room, and it is on until you turn it off. Put write-ups of what was built,
  tested and measured in `build-documents` (`.md` or `.txt`), so they don't propose it again.
- **They work from one development model.** Everyone gets its current text with each question. They can only
  propose a change, which shows as a card with **Keep** and **Reject** (on the phone too). Nothing changes
  until you press Keep, and your reason is there for them to read next time. **Development model** in the
  room lets you read and edit it. To start from a file, put `room-plan.md` in the data folder before the
  first change.
- **They can read their earlier rooms**, so they can check what was already said. Turn "They can open
  files" off before you ask if they should answer without seeing other rooms.
- Only the room and those files can leave: what you type, what you share, what was said and what was
  opened. In the room the assistant reads nothing else, so she can't pass on your chats, memory or vault. Notes in the
  `room-notes` folder in the data folder are shared in every new room, and you can remove any of them
  there. You can also share test scores (never the tests), and the app's own code.
- **Add documents** takes PDF, Word, Excel, PowerPoint, text, CSV and code files, or drop them on the room or paste them.
  On the phone, tap **+** or paste. Text too long for a message goes in as a document.
  Only the text is kept, in that room, and it is checked like everything else. The assistant's model is
  small: each document says how much of it she can take in. Claude and ChatGPT get all of it.
- Text that looks like a key is refused, and so is text from your tests folder. Tests kept somewhere
  else, such as a coding bench task list, are not recognized: don't paste those.
- They run through each company's own program on this computer, signed in with your plan: Claude Code
  (`claude auth login`) and Codex (`codex login`). A sign-in with an API key is refused, because it
  would bill every answer. Both start with their tools off, in an empty folder, and are stopped if they
  start one anyway. They do send the folder's path and your time zone along.
- Claude is stopped when your plan's limit is used up and it would go on with paid credits. Codex doesn't say
  when it does that, so if you bought ChatGPT credits it can use them once your plan's limit is reached.
- Each has at most 40 answers a day here, a look at files counts as one, and the room shows how many tokens of your plan it used.
- Pick the **model and thinking level** for each one. ChatGPT offers the models Codex lists for your
  sign-in and starts on GPT-6.3 Astra, Medium. Each answer says which model gave it; for ChatGPT that
  is the one asked for, because Codex doesn't report it. Deeper thinking uses your plan up faster.
- ChatGPT gets this room's rules, not the coding instructions Codex normally gives it.
- The Claude in the room is a separate one. It knows only that room.
- Your Claude project can read the rooms, if you set up an answers folder under Settings > Messages to
  Claude. A copy of each room (what was said, and only the names of what you shared) goes in its `rooms`
  folder. It is on once that folder is set. A switch in the room turns it off and deletes the copies.
  The app never reads that folder back, and nothing in a copy counts as your approval.
- **Your Claude project can ask the room**, once you switch on "It can ask questions here". It puts a file
  `<name>.json` with `{"text": "..."}` in a `questions` folder beside `rooms` (`"seats"` and `"room"` are
  optional). The question gets a room of its own, marked Project, and one answer from each. What became of
  it is in `questions/done`. Each answer counts toward the daily limit above. Never in safe mode, and never while someone is being answered.
  With `"documents": [{"name": "...", "text": "..."}]` (up to 4) it asks for a review of a finished text. That
  room holds only the text, none of Sam's notes, plan or files.
  It can't keep a proposal, add to your rooms or speak for you.
- Both companies' terms forbid using their answers to train another model, so don't train on a room.
- Safe mode closes the room. Other people can't open it. You can from [your phone](#on-your-phone-and-for-people-you-trust-off-by-default).

Another model is one more class in `room.py` (`outside_seats`).

## On your phone, and for people you trust (off by default)

Your own phone, or someone you add, can talk with the assistant over your private
[Tailscale](https://tailscale.com) network. The app and its model stay on this computer, which has
to be on with the app open. Nothing is put on the open internet.

| | You, on your phone | A member | Anyone else |
|---|---|---|---|
| Chats | yours, except ones that must stay on the computer | only their own | none |
| Courses | all of them | the ones you opened to people who sign in, as themselves | none |
| Your files, memory, vault, playbooks, plugins | yes, as in any chat | no | no |
| Commands and other risky steps | she asks, you allow each one on the phone | no | no |
| Talking out loud and hearing the answer | yes | yes, but never in your own cloned voice | no |
| The assistant's own pictures and movement clips | yes | no, the plain swarm | no |
| The room with Claude and ChatGPT | yes, with the seats switched on at the computer | no | no |
| Your screen, network scans, recordings | no, only at the computer | no | no |
| Settings, folders, models, who is on the list | no, only at the computer | no | no |

The phone page is a separate, small web server (`door.py`) with 23 routes of its own, and 7 more for a reel's room if you name a website. The app
window's server can't be reached through it. A member's chats go to the model with no tools at all.
Everyone's chats are stored on this computer, so its owner could open a member's files there.

Every request must come through `tailscale serve`, from a person on your list, with that person's own
password session (30 days). Requests from Tailscale Funnel (the public one) are refused. Kids' safe
mode keeps this computer's window locked while you use your phone, and using the phone never unlocks it.

**Set up:**

1. Install Tailscale on this computer and give it a plain name such as `sam` in the Tailscale admin
   page **first**: turning on HTTPS writes the name into public certificate records.
2. Run `tailscale serve --bg --https=8444 http://127.0.0.1:8791`. Use a port of its own, and never
   `tailscale funnel`, which is public.
3. In Settings > Phones and other people, enter the computer's Tailscale name with the port
   (`sam.your-network.ts.net:8444`), press Turn on, and add
   yourself as the owner with the email you use for Tailscale. You get a one-time code.
4. On the phone, turn on Tailscale, open `https://<that name>:8444`, enter the code and choose a password.
   In Safari, Share > Add to Home Screen gives it an icon.

**Seeing the assistant:** the close-up from the app's window, shoulders up, sits above the chat. Hide puts it
away and the round picture at the top brings it back. The window draws that face live with the graphics card,
so a copy is kept for the phone (`closeup.py`, in the data folder under `avatar/closeup`): the still picture, its
quiet loop, both made smaller, and a few seconds of talking made once from a fixed sentence when nobody is using the assistant.
The lips move while there is sound but don't match the words, and answers wait for nothing. The copy is made
when the live face is on in the window, and again if the face changes. Until there is one, the phone shows the
full-body clips from Settings > Avatar (up to 12 MB each, without the working-at-a-screen ones), or the still picture.

**The room with Claude and ChatGPT:** it is at the top of the chat list, and `https://<that name>:8444/#room`
opens it directly. You can read and start rooms, add documents, pick who answers, the model and the thinking
level, and send. A bar says which companies the room goes to before you press Send. Switching a seat on,
sharing the app's own notes and code, and deleting a room stay on the computer.

**A reel's room on your own website:** if your site has a page for working on a reel, that page can show a
small room with Claude and ChatGPT beside the script (`reel.py`). It runs on your own plans, so nothing is
billed by the answer. Put the site's address under Settings > Phones and other people, and let the site show
`https://<that name>:8444/reel` in a frame. Your browser loads the frame from this computer over Tailscale;
the website's server never reaches this computer and never sees a sign-in.

- Press Connect once in each browser. A window of the app's own page opens, where you sign in as usual and
  press Allow. The frame then has a session that opens reel rooms and nothing else.
- When you press Send, the page hands over the reel's script and sources as they are at that moment, and they
  go to the companies named above the message box. The website can't read the answers.
- Each reel has its own room. Your notes, the development model, your files and other rooms can't go in.
- Only you can use it. Without an address in Settings there is no such page.
- The site's page answers `{type: "sam-reel-want"}` from the frame with
  `{type: "sam-reel", id, title, documents: [{name, text}]}`, checking the frame's origin and naming it in the reply.

**Talking:** press the microphone once and just talk. When you pause, your words go to this computer,
the answer is spoken, and it listens again until you press End or say "goodbye". Cut in stops an answer.
The speaker button at the top reads typed answers out loud too. It uses the speech and the voice set in
Settings > Voice (the Windows voices only play on the computer itself, so pick Kokoro or Piper). The
microphone is off while the answer is worked out and spoken, and when the page is in the background.
Recordings are never saved. Allowing a step is always a tap, never a spoken word. An iPhone may ask for
the microphone again after a while; in Safari, Website Settings > Microphone > Allow stops that.

**Opening the app from your phone (off by default):** the phone page needs the app open. A small extra program,
the starter (`starter.py`), can stand in while it is closed and open it when you visit the page on your phone:

```
.venv\Scripts\python.exe -m axiom_ai_engine.starter --on
```

It runs when you sign in to Windows and can do one thing: start the app, with a fixed command. The same checks
apply as above, and only you, signed in, can use it. A member just sees that the app is closed. If you closed the app
while the phone page was showing, the page asks before opening it again. The computer has to be awake and signed in,
and if your 30-day sign-in has run out you sign in once more with the app open. `--off` takes it away, and so
does Task Manager > Startup apps from the next sign-in. It writes what it did to `starter.log` in the data folder.

**Before you add a member**, limit what Tailscale lets them reach. A new network allows everything to
everyone, so replace that rule in the admin page (Access controls), then share only this computer with them:

```json
"grants": [
  {"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]},
  {"src": ["autogroup:shared"], "dst": ["*"], "ip": ["tcp:8444"]}
]
```

To take someone off: Remove in Settings signs them out at once (their chats stay in the data folder,
under `people`), then stop sharing in Tailscale.

## Teach it how you work, and measure it

- **Rules note.** Put a note called `Sam Rules.md` (Settings > Rules and tests) in your memory
  vault with your standing rules: how you want analysis done, words you never use, report formats.
  Its text goes into every answer. Link longer method notes from it with `[[Note name]]`.
- **Playbooks.** Repeatable jobs (a report format, a checklist) are skills: a folder with a
  `SKILL.md` in the app's `skills` folder. The assistant loads one when a task matches it. A
  header line like `triggers: sitrep, situation report` hands the skill over with any message that
  contains one of those words, so a small model doesn't have to remember to load it.
- **Lessons from everyday work.** Off until you switch it on (Settings > Rules and checks). After a
  job you corrected, or one where a step failed twice and then worked, the assistant writes one short
  lesson about how to do that kind of job, while nobody is using it. A card asks you to keep, change or
  reject it; nothing is used before you do. A kept lesson is a one-line skill in the `skills` folder,
  handed over with messages that contain its words, and the step list says when one was used. Private
  chats, chats with recorded network traffic, safe mode, courses and coding jobs are left out. The daily
  self-check tests a lesson that at least two of your tests apply to, with and without it, and switches
  it off when answers get worse or when two checks show no difference. Switch off or remove lessons
  under Skills & plugins.
- **Tests.** A folder of test notes, each with `## Task`, `## Ideal answer`, `## Must include` and
  `## Must not include` sections (see `src/axiom_ai_engine/evals.py`). "Run the tests" answers every
  task as a fresh, read-only chat, scores the plain checks and asks the model for a 1-5 grade
  against the ideal answer, and keeps each run's results so you can see whether a change helped.
  Keep the tests outside the vault, so the assistant can't look the answers up.
- **Coaching.** `python -m axiom_ai_engine.casebench` runs a folder of cases against one playbook and
  scores the plain checks only. `--review` writes the cases and answers out for coaches, without the right
  answers. Keep the cases that decide whether coaching worked in a `sealed` folder inside the tests folder:
  `--sealed` saves only totals for them, and the room refuses their text. `--lesson` runs the cases without
  and with a lesson and says whether to keep it: every run with it has to beat every run without. What Claude or ChatGPT writes may
  become an instruction if you approve it, but never training data for a model: their terms rule that out.
- **Proving a skill.** `python -m axiom_ai_engine.codebench` can hand her a skill, a lesson or a plain past
  fix with every coding task (`--skill`, `--lesson`, `--example`), and each result records the program,
  tasks, memory size and limits it was run with. `python -m axiom_ai_engine.benchcompare` then says whether
  the skill made the difference: it needs runs without the skill from before and after the skill runs, counts
  each task once however often it ran, and refuses results whose setup differs. `--sealed` keeps only pass or
  fail for tasks that still have to measure something.

## Your data

Everything lives in `%LOCALAPPDATA%\AxiomAIEngine`: settings, chats, the activity log, and
backups of every file the AI changed. Set `AXIOM_AI_ENGINE_HOME` to keep it elsewhere.

### The brain record (off by default)

A first, measuring step toward a better memory. With `"brain_record": true` in the settings file, Sam keeps
`brain-record.db` beside her other files: a lasting id for every passage in the folders she may read, the
fingerprint of the original file, and a log of her searches. If `"meaning_model"` names a folder holding
multilingual-e5-small (`model_quantized.onnx` and `tokenizer.json`), each question is also searched by meaning.

- **No answer changes.** That second search is only written down. What goes to the model is the same with it on
  or off, and it waits while Sam is answering.
- **No words are kept.** The record holds ids, file names, fingerprints, scores and times: never the text of a
  note or a question. Private chats, network captures, phone chats and added files are not logged at all.
- **Your notes stay the real thing.** The searches' own files in `index` can be deleted at any time and come
  back the same. The record never changes a note.
- **Only you approve.** Every passage starts as "proposed". A change of status needs a decision in your name
  with a reason, the database refuses one without it, and it lapses when the words change. Sam has no tool for it.

`python -m axiom_ai_engine.braincheck questions.jsonl --vault FOLDER --model FOLDER --gate 0.84` then says whether
searching by words and meaning finds more than today's search. It prints counts only.
Needs `pip install "axiom-ai-engine[meaning]"`.

## Developing

```
python -m venv .venv
.venv\Scripts\pip install -e ".[window,dev]"
.venv\Scripts\python -m pytest
```

The app is plain Python (standard library only); the window uses `pywebview`, which draws
with the Edge WebView2 that ships with Windows. Without it, the app opens in your browser.

## Coming next

- Pictures and video made on this computer (Studio).

- A browser the agents can use, with the same step-by-step view and approvals.
- Connectors to other apps on the same computer.
