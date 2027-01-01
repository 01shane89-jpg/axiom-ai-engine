"""Where the panel in the OSAP desktop program finds Sam.

Her port is a new one at every start, so the app leaves it in panel.json in its data folder while
it runs. Only the port: never the session token. The OSAP program opens osap.html there as a page
of its own (not a frame, which her headers refuse), and that page gets its token the way the app's
own window does. Chats from the panel are private from the first word (store.create).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .fileio import atomic_write_json, read_text_shared

FILE = "panel.json"


def announce(home: Path, port: int) -> None:
    try:
        atomic_write_json(home / FILE, {"port": port, "pid": os.getpid()})
    except OSError:
        pass  # the panel says she isn't open; the app itself must still start


def withdraw(home: Path, port: int) -> None:
    """Only this app's own note: a second copy may have written its own since."""
    path = home / FILE
    try:
        if json.loads(read_text_shared(path)).get("port") == port:
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass
