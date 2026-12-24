"""The whole computer as one folder the lead may use (setting whole_computer, off by default).

It goes through the same file tools as a folder the person added, in code mode: every change
keeps a backup, and every command waits for a click. On top of that, here:
- what holds passwords, keys and sign-ins can't be read, listed or searched;
- Windows, installed programs and this app itself can't be changed;
- changing a note or document goes ahead, anything that could run or steer a program asks first,
  and so does replacing a whole file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from .folders import COMPUTER_ID, FolderGrant

# Folder names, anywhere in a path. AppData holds browser sign-ins, mail and this app's own keys.
SECRET_FOLDERS = {
    "appdata", "programdata", "$recycle.bin", "system volume information", "recovery", "config.msi",
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".password-store", ".git-credentials",
    "gcloud", "keychains", "keys", "app-store-keys", "secrets", "credentials", "private-keys",
}
SECRET_ENDINGS = {
    ".pem", ".key", ".pfx", ".p12", ".jks", ".keystore", ".kdbx", ".kdb", ".ppk", ".asc", ".gpg", ".ovpn", ".rdp", ".1pux",
    ".agilekeychain", ".opvault", ".wallet", ".dat",
}
SECRET_FILES = re.compile(r"\.env(\..*)?|.*\.env|id_(rsa|dsa|ecdsa|ed25519).*|\.?netrc|_netrc|\.npmrc|\.pypirc|\.git-credentials|\.pgpass|rclone\.conf|model_key|pagefile\.sys|hiberfil\.sys|swapfile\.sys", re.I)
# A name like this on a document or data file. Program code may well be called tokens.py.
SECRET_WORDS = re.compile(r"passwo?r?d|passwd|passcode|passphrase|secret|credential|recovery.?(code|key|phrase)|seed.?phrase|api.?key|private.?key|access.?key|client.?secret|(?<![a-z])(tokens?|logins?|2fa|pins?)(?![a-z])|パスワード|kata.?sandi", re.I)
CODE_ENDINGS = {".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".rs", ".go", ".java", ".cs", ".c", ".cpp", ".h", ".css", ".html", ".sh", ".ps1", ".sql"}
# At the top of the drive: Windows and installed programs. Readable, never changed.
SYSTEM_FOLDERS = {"windows", "windows.old", "program files", "program files (x86)", "perflogs", "boot", "efi", "inetpub"}
# Plain documents. Anything else might run, or change what a program does.
FREE_ENDINGS = {".md", ".txt", ".csv", ".tsv", ".srt", ".vtt", ".log"}
# But a script or program beside a plain file may read it (a path, a list of packages), and
# coding assistants take these notes as orders.
RUNS = {".cmd", ".bat", ".ps1", ".vbs", ".exe", ".py", ".pyw", ".sh"}
STEERING_NOTES = {"claude.md", "agents.md", "gemini.md", "skill.md", "cmakelists.txt", "requirements.txt"}


def _beside_a_program(path: Path) -> bool:
    # A readme is only read by people, and everything lands on the desktop and in downloads.
    if path.suffix.lower() == ".md" or path.parent.name.lower() in ("desktop", "downloads"):
        return False
    try:
        return any(other.suffix.lower() in RUNS for other in path.parent.iterdir())
    except OSError:
        return False


def _match(words: list[str], text: str) -> bool:
    text = text.lower().replace("\\", "/")
    return any(word.replace("\\", "/").strip("/") in text for word in words)


def _holds_secrets(name: str) -> bool:
    """A lower-case file name that says it holds passwords, keys or sign-ins."""
    ending = Path(name).suffix
    return bool(SECRET_FILES.fullmatch(name) or ending in SECRET_ENDINGS or (SECRET_WORDS.search(name) and ending not in CODE_ENDINGS))


@dataclass
class FileRequest:
    """What the person sees before a file change that asks. The key is unique: one yes, one change."""

    command: str
    folder_label: str
    folder_id: str = COMPUTER_ID
    cwd: str = ""
    timeout: int = 0
    kind: str = "file"
    key: tuple[str, ...] = field(default_factory=lambda: ("file", uuid4().hex))


class Computer:
    def __init__(self, settings: Callable[[], dict], own: list[Path], root: Path | None = None, home: Path | None = None) -> None:
        # own: this app's program and data folders. She may not change her own rules or read her keys.
        self._settings = settings
        self._own = [path.resolve() for path in own]
        self._home = (home or Path.home()).resolve()
        self._root = root or Path(self._home.anchor)

    def grant(self) -> FolderGrant | None:
        if self._settings().get("whole_computer") is not True:
            return None
        return self.anyway()

    def anyway(self) -> FolderGrant:
        """Also while the setting is off: for undoing a change made when it was on."""
        return FolderGrant(id=COMPUTER_ID, path=str(self._root), mode="code", label="This computer", created_at="")

    @property
    def home(self) -> str:
        """The person's own folder, as a path inside the grant."""
        return self._home.relative_to(self._root).as_posix()

    def _words(self) -> list[str]:
        return [word for word in (part.strip().lower() for part in re.split(r"[,\n]", str(self._settings().get("computer_keep_out") or ""))) if word]

    def secret_name(self, name: str) -> str:
        """Why a file with this name is off limits wherever it is, or ''."""
        name = name.lower()
        if _holds_secrets(name):
            return "That can hold passwords, keys or sign-ins, so it is off limits. Only the person opens it."
        if _match(self._words(), name):
            return "That is on the person's keep-out list."
        return ""

    def secret(self, path: Path) -> str:
        """Why this (already resolved) path is off limits altogether, or ''."""
        parts = [part.lower() for part in path.relative_to(self._root).parts]
        if any(part != part.rstrip(". ") for part in parts):
            return "Windows reads that name in more than one way."
        name = parts[-1] if parts else ""
        # Programs keep their sign-ins and history in dot folders and files of the person's own folder.
        person = parts[len(self._home.relative_to(self._root).parts):] if self._home in path.parents else parts[2:] if parts[:1] == ["users"] else []
        if person and (person[0].startswith(".") or person[0].startswith("onedrive") and len(person) > 1 and person[1].startswith(".")) or (".git" in parts and name == "config"):
            return "Programs keep sign-ins there, so it is off limits. Only the person opens it."
        if SECRET_FOLDERS & set(parts) or _holds_secrets(name):
            return "That place can hold passwords, keys or sign-ins, so it is off limits. Only the person opens it."
        if _match(self._words(), "/".join(parts)):
            return "That is on the person's keep-out list."
        if any(path == own or own in path.parents for own in self._own[1:]):
            return "That is this app's own data. It is off limits."
        return ""

    def fixed(self, path: Path) -> str:
        """Why this path may not be changed, or ''."""
        parts = [part.lower() for part in path.relative_to(self._root).parts]
        if len(parts) < 2:
            return "Nothing is saved at the top of the drive."
        if parts[0] in SYSTEM_FOLDERS:
            return "Windows and installed programs are not changed as files."
        if any(path == own or own in path.parents for own in self._own):
            return "That is this app itself. She can't change her own program or rules."
        return ""

    def asks(self, path: Path, replaces: bool) -> str:
        """Why this change needs a yes, or ''."""
        for key, what in (("memory_vault", "your memory vault, which steers every answer"), ("tests_folder", "the tests folder")):
            folder = str(self._settings().get(key) or "").strip()
            if folder and Path(folder).resolve() in path.parents:
                return f"it is in {what}; a backup is kept"
        if replaces:
            return "it replaces a whole file; a backup is kept"
        if path.suffix.lower() not in FREE_ENDINGS or any(part.startswith(".") for part in path.relative_to(self._root).parts):
            return "this kind of file can run or change how a program works; a backup is kept"
        if path.name.lower() in STEERING_NOTES or _beside_a_program(path):
            return "a program or script beside it may read it; a backup is kept"
        return ""
