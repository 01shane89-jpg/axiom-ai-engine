"""Record and read network traffic with Wireshark (https://www.wireshark.org), if the person
has installed it. The app never installs it.

Two of Wireshark's own command-line programs do the work:
- dumpcap records packets to a file. It does nothing else, so nothing in a packet is
  interpreted while recording. The person allows every recording, seeing the exact command.
- tshark reads a finished file. It never gets a network card, only a file.

Fixed here, not left to the model:
- Every recording is limited in time, size and packets, and always runs without
  promiscuous mode (-p): this computer's own traffic, plus what the network sends to everyone.
- Only network cards. USB and Bluetooth recording is refused: it can hold keystrokes.
- Names are never looked up online (-n), so reading a file sends nothing out.
- The model picks filters, views and field names. It never writes options, so it can't reach
  the ones that write files or load scripts (-w, -X, -o, -z ...).
- The summary is counted here, not by the model.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .commands import Finished, run_process
from .network import find_active_interface
from .nmap import clean

GET_WIRESHARK = (
    "Wireshark is not installed on this computer. The person can get it from https://www.wireshark.org/download.html "
    "(it is free; keep TShark ticked in the installer) and then ask again. Do not install it yourself."
)
DEFAULT_SECONDS = 30
MAX_SECONDS = 600
MAX_PACKETS = 200_000
MAX_FILE_KB = 100 * 1024
MAX_SAVED_BYTES = 2 * 1024 ** 3
READ_TIMEOUT = 120
MAX_TABLE_BYTES = 64 * 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024
MAX_ROWS = 200
SUFFIXES = (".pcapng", ".pcap", ".cap", ".pcapng.gz", ".pcap.gz")
VIEWS = ("summary", "packets", "conversations", "stream", "problems", "fields", "list")
STREAM_KINDS = ("tcp", "udp", "tls", "http")
_NOT_A_NETWORK = re.compile(r"usb|bluetooth|dbus|nflog|nfqueue", re.I)


class WiresharkError(ValueError):
    pass


def find_program(name: str) -> str | None:
    """Wireshark's usual Windows folder first, then the PATH."""
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(variable)
        if base:
            candidate = Path(base) / "Wireshark" / f"{name}.exe"
            if candidate.is_file():
                return str(candidate)
    return shutil.which(name)


# ---- recording ---------------------------------------------------------------------------
@dataclass
class Card:
    device: str       # what dumpcap calls it, e.g. \Device\NPF_{...}
    name: str         # what the person calls it, e.g. Wi-Fi


def list_cards(dumpcap: str) -> list[Card]:
    done = run_process([dumpcap, "-D"], timeout=30)
    cards = []
    for line in done.output.splitlines():
        match = re.fullmatch(r"\d+\. (\S+)(?: \((.*)\))?\s*", line)
        if match and not _NOT_A_NETWORK.search(line):
            cards.append(Card(match[1], clean(match[2] or match[1])))
    if not cards:
        raise WiresharkError("Wireshark found no network card it may record from. Its capture driver (Npcap) may be missing, or limited to administrators. Wireshark said: " + clean(done.output, 300))
    return cards


def pick_card(cards: list[Card], wanted: str = "") -> Card:
    names = ", ".join(card.name for card in cards)
    if wanted:
        for card in cards:
            if clean(wanted).lower() in (card.name.lower(), clean(card.device).lower()):
                return card
        raise WiresharkError(f"There is no network card called '{clean(wanted)}'. Pick one of: {names}.")
    try:
        active = find_active_interface()
    except OSError:  # not Windows
        active = None
    if active is not None:
        for card in cards:
            if card.name.lower() == active.name.lower():
                return card
    if active is None and os.name != "nt":
        return cards[0]
    raise WiresharkError(f"I couldn't tell which network card is in use. Pick one of: {names}.")


def whole_number(value: Any, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(int(value if value not in (None, "") else default), high))
    except (TypeError, ValueError):
        return default


def check_filter(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) > 1000 or re.search(r"[\x00-\x1f\x7f]", text):
        raise WiresharkError("That filter is too long or has characters a filter can't have.")
    if text.lower().startswith("predef:"):
        raise WiresharkError("Write the capture filter out in full, so the person sees what it does.")
    return text


@dataclass
class CapturePlan:
    card: Card
    seconds: int
    options: list[str]
    file: Path

    def command(self) -> str:
        """What the card shows: exactly what runs."""
        return "dumpcap " + " ".join(shlex.quote(part) for part in self.options)


def captures_in(folder: Path) -> list[Path]:
    """Newest first."""
    return sorted(folder.glob("capture-*.pcapng"), reverse=True) if folder.is_dir() else []


def plan_capture(dumpcap: str, folder: Path, *, seconds: Any = None, capture_filter: Any = "", card: Any = "") -> CapturePlan:
    used = sum(path.stat().st_size for path in captures_in(folder))
    if used > MAX_SAVED_BYTES:
        raise WiresharkError(f"The saved recordings already take {used // 1024 ** 2} MB. The person can delete old ones in {folder} first.")
    chosen = pick_card(list_cards(dumpcap), str(card or "").strip())
    length = whole_number(seconds, DEFAULT_SECONDS, 1, MAX_SECONDS)
    only = check_filter(capture_filter)
    file = folder / f"capture-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.pcapng"
    options = ["-i", chosen.device, "-p", "-q", "-a", f"duration:{length}", "-a", f"filesize:{MAX_FILE_KB}", "-c", str(MAX_PACKETS)]
    if only:
        options += ["-f", only]
    return CapturePlan(chosen, length, [*options, "-w", str(file)], file)


def run_capture(dumpcap: str, plan: CapturePlan, *, stop_flag: threading.Event | None) -> Finished:
    plan.file.parent.mkdir(parents=True, exist_ok=True)
    done = run_process([dumpcap, *plan.options], timeout=plan.seconds + 30, stop_flag=stop_flag)
    if not plan.file.is_file() or (done.exit_code and not (done.stopped or done.timed_out)):
        plan.file.unlink(missing_ok=True)
        raise WiresharkError("The recording did not work. Wireshark said: " + clean(done.output, 400))
    return done


# ---- reading -----------------------------------------------------------------------------
def saved_capture(folder: Path, name: str) -> Path:
    """One of the app's own recordings, by name; the newest when no name is given."""
    saved = captures_in(folder)
    if not saved:
        raise WiresharkError("There is no recording yet. Make one with wireshark_capture, or give the folder_id and path of a capture file.")
    if name in ("", ".", "latest"):
        return saved[0]
    for path in saved:
        if path.name == name:
            return path
    raise WiresharkError("There is no recording with that name. Saved: " + ", ".join(path.name for path in saved[:10]))


def check_suffix(path: Path) -> Path:
    if not path.is_file() or not path.name.lower().endswith(SUFFIXES):
        raise WiresharkError("That is not a capture file (" + ", ".join(SUFFIXES) + ").")
    return path


_SECRET = re.compile(
    r"((?:proxy-)?authorization\s*:\s*|(?:set-)?cookie\s*:\s*|\bPASS\s+|\bAUTH\s+(?:PLAIN|LOGIN)\s+|\bLOGIN\s+\S+\s+"
    r"|[\w-]*(?:password|passwd|passcode|pwd|secret|token|api_?key)[\w-]*[\"']?\s*[=:]\s*[\"']?)([^\r\n&\"']+)", re.I)
_SECRET_FIELD = re.compile(r"auth|cookie|passw|passwd|credential|secret|token|ntlm|kerberos|file_data|\.data$|^data|payload|segment_data|text$|request\.arg|parameter|form", re.I)


def hide_secrets(text: str) -> str:
    """Passwords, cookies and keys that travelled in the open don't need to be repeated."""
    return _SECRET.sub(lambda match: match[1] + "[hidden]", text)


def _tshark(tshark: str, file: Path, options: list[str], stop_flag: Any, max_bytes: int = MAX_TEXT_BYTES) -> Finished:
    done = run_process([tshark, "-n", "-r", str(file), *options], timeout=READ_TIMEOUT, stop_flag=stop_flag, max_bytes=max_bytes, errors_to_output=False)
    if done.stopped:
        raise WiresharkError("Stopped by the person.")
    if done.exit_code and not done.output.strip() and not done.timed_out:
        # Run again only to hear what is wrong: tshark's complaints are kept out of its answers.
        said = run_process([tshark, "-n", "-r", str(file), *options], timeout=READ_TIMEOUT, stop_flag=stop_flag, max_bytes=4096)
        raise WiresharkError("Wireshark could not do that: " + clean(said.output.replace("Running as user \"root\" and group \"root\". This could be dangerous.", ""), 400))
    return done


_COLUMNS = ("frame.time_epoch", "frame.len", "frame.protocols", "ip.src", "ip.dst", "ipv6.src", "ipv6.dst", "tcp.dstport", "udp.dstport",
            "dns.qry.name", "tls.handshake.extensions_server_name", "http.host", "tcp.analysis.retransmission", "tcp.flags.reset")
# Old ways of talking that anyone on the way can read.
OPEN_PROTOCOLS = {"http": "web pages (HTTP)", "ftp": "file transfer (FTP)", "telnet": "remote control (Telnet)", "smtp": "sending mail (SMTP)",
                  "pop": "reading mail (POP)", "imap": "reading mail (IMAP)", "vnc": "screen sharing (VNC)", "tftp": "file transfer (TFTP)"}


def _top(counter: Counter, count: int = 15) -> list[dict[str, Any]]:
    return [{"name": clean(name, 120), "packets": number} for name, number in counter.most_common(count)]


def summary(tshark: str, file: Path, only: str, stop_flag: Any) -> dict[str, Any]:
    options = ["-T", "fields", "-E", "separator=/t", "-E", "occurrence=f"]
    for column in _COLUMNS:
        options += ["-e", column]
    done = _tshark(tshark, file, options + (["-Y", only] if only else []), stop_flag, MAX_TABLE_BYTES)
    packets = size = again = resets = 0
    first = last = None
    kinds: Counter = Counter()
    talk: dict[tuple[str, str], list[int]] = {}
    looked_up: Counter = Counter()
    sites: Counter = Counter()
    in_the_open: Counter = Counter()
    for line in done.output.splitlines():
        cells = line.split("\t")
        if len(cells) != len(_COLUMNS):
            continue
        when, length, layers, src4, dst4, src6, dst6, _tcp, _udp, query, server, host, resent, reset = cells
        packets += 1
        size += int(length) if length.isdigit() else 0
        try:
            moment = float(when)
            first, last = min(first or moment, moment), max(last or moment, moment)
        except ValueError:
            pass
        stack = layers.split(":")
        kinds[next((part for part in reversed(stack) if part not in ("data", "")), "unknown")] += 1
        ends = tuple(sorted((src4 or src6, dst4 or dst6)))
        if all(ends):
            pair = talk.setdefault(ends, [0, 0])
            pair[0] += 1
            pair[1] += int(length) if length.isdigit() else 0
        if query:
            looked_up[query.lower()] += 1
        if server or host:
            sites[(server or host).lower()] += 1
        again += bool(resent)
        resets += reset in ("1", "True")
        if "tls" not in stack:
            for part in OPEN_PROTOCOLS.keys() & set(stack):
                in_the_open[part] += 1
    notes = [f"Not encrypted: {OPEN_PROTOCOLS[name]}, {count} packet{'s' if count != 1 else ''}. Anyone on the way can read it." for name, count in in_the_open.most_common()]
    if again:
        notes.append(f"{again} packet{'s were' if again != 1 else ' was'} sent again ({again * 100 / packets:.1f}%). A few is normal; more than about 2% points to a weak or busy connection.")
    if resets:
        notes.append(f"{resets} connection{'s were' if resets != 1 else ' was'} cut off with a reset. Some programs always close that way.")
    if not packets:
        notes.append("No packets matched." if only else "The recording is empty: nothing passed this network card, or the capture filter let nothing through.")
    result: dict[str, Any] = {
        "counted_by": "the app, not the model", "packets": packets, "bytes": size,
        "started": datetime.fromtimestamp(first, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if first else "",
        "seconds": round(last - first, 1) if first and last else 0,
        "protocols": _top(kinds),
        "busiest_pairs": [{"between": list(ends), "packets": count, "bytes": amount} for ends, (count, amount) in sorted(talk.items(), key=lambda item: -item[1][1])[:15]],
        "names_looked_up": _top(looked_up, 25), "sites_contacted": _top(sites, 25), "notes": notes,
        "note": "Encrypted traffic shows who talked to whom, not what was said. No finding here proves the computer is clean or infected.",
    }
    if done.truncated or done.timed_out:
        result["incomplete"] = "The file is too big to count whole. Use a filter for one part of it."
    return result


def read_capture(tshark: str, file: Path, *, view: str = "summary", display_filter: Any = "", stream: Any = 0, kind: str = "tcp",
                 fields: Any = None, limit: Any = 50, max_chars: int = 12_000, stop_flag: Any = None) -> dict[str, Any]:
    only = check_filter(display_filter)
    view = str(view or "summary").lower()
    rows = whole_number(limit, 50, 1, MAX_ROWS)
    if view == "summary":
        return summary(tshark, file, only, stop_flag)
    if view == "packets":
        options = ["-Y", only] if only else []
    elif view == "conversations":
        options = ["-q"]
        for name in ("tcp", "udp"):
            options += ["-z", f"conv,{name}"]
        if only:
            raise WiresharkError("The conversations view takes no filter. Use the summary or packets view with one.")
    elif view == "problems":
        options = ["-q", "-z", "expert"]
        if only:
            raise WiresharkError("The problems view takes no filter. Use the packets view with one, for example tcp.analysis.flags.")
    elif view == "stream":
        if kind not in STREAM_KINDS:
            raise WiresharkError("stream_kind is one of: " + ", ".join(STREAM_KINDS) + ".")
        options = ["-q", "-z", f"follow,{kind},ascii,{whole_number(stream, 0, 0, 10 ** 7)}"]
    elif view == "fields":
        names = [str(name).strip() for name in (fields if isinstance(fields, list) else str(fields or "").split(",")) if str(name).strip()]
        if not names or len(names) > 12 or not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,79}", name) for name in names):
            raise WiresharkError("Give 1 to 12 Wireshark field names, for example ip.src, dns.qry.name.")
        hidden = [name for name in names if _SECRET_FIELD.search(name)]
        if hidden:
            raise WiresharkError(f"{', '.join(hidden)} can hold passwords or private content, so it is not read as a field. The stream view shows a connection with passwords hidden.")
        options = ["-T", "fields", "-E", "header=y", "-E", "separator=/t"]
        for name in names:
            options += ["-e", name]
        options += ["-Y", only] if only else []
        rows += 1  # the heading
    else:
        raise WiresharkError("view is one of: " + ", ".join(VIEWS) + ".")
    done = _tshark(tshark, file, options, stop_flag)
    lines = hide_secrets(done.output).splitlines()
    more = len(lines) > rows and view in ("packets", "fields")
    text = "\n".join(lines[:rows] if more else lines)
    if len(text) > max_chars:
        text, more = text[:max_chars], True
    result: dict[str, Any] = {"view": view, "text": text}
    if not text.strip():
        result["text"] = "Nothing matched."
    if more or done.truncated or done.timed_out:
        result["more"] = "This is only the first part. Narrow it with a filter (for example frame.number > 500) to see the rest."
    return result
