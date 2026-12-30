"""The security wall: every defense on the person's own devices as one block in a ring.

Three kinds of device, and the wall never mixes up what it knows about them:
- **this computer** and **the other computers** (Settings > Another computer) are read by one
  fixed PowerShell script. No input from the model or a person goes into it, it changes nothing
  and needs no administrator rights;
- **a phone** can't be read by any app. Its blocks are what the person says, with the day they
  said it, and they are drawn differently. After half a year the wall asks again.

A block only counts as up when a check said so. No answer, an old answer or a check that failed
is "not checked", never "up". The verdicts come from the rules here, not from the model.

Results stay in one file in the data folder. They are never sent anywhere.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from .commands import run_process
from .fileio import atomic_write_json

CHECK_TIMEOUT = 90
WEEK = 7
OLD_HOURS = 48       # a computer's results older than this no longer count
ASK_AGAIN_DAYS = 183  # what the person said about a device is asked again after this
MAX_PHONES = 4
MAX_SHOWN = 60

# Fixed and read-only. Each piece stands alone, so one that fails leaves its answer empty and the
# rest still arrive. No user names, addresses, file paths or command lines.
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
function Ask([scriptblock]$piece) { try { & $piece } catch { $null } }
function Reg($path, $name) { Ask { (Get-ItemProperty -LiteralPath $path -Name $name).$name } }
function Day($when) { if ($when) { ([datetime]$when).ToString('yyyy-MM-dd') } }
$since = (Get-Date).Date.AddDays(-6)
function Events($log, [int[]]$ids, [scriptblock]$name) {
  try { $found = @(Get-WinEvent -FilterHashtable @{ LogName = $log; Id = $ids; StartTime = $since } -MaxEvents 200) }
  catch { if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') { return ,@() } else { return $null } }
  ,@($found | ForEach-Object { @{ day = Day $_.TimeCreated; name = [string](Ask { & $name $_ }) } })
}
$mp = Ask { Get-MpComputerStatus }
$defender = Ask { if ($mp) { @{ on = [bool]$mp.AntivirusEnabled; live = [bool]$mp.RealTimeProtectionEnabled; tamper = $mp.IsTamperProtected; age = [int64]$mp.AntivirusSignatureAge; quick = [int64]$mp.QuickScanAge; full = [int64]$mp.FullScanAge } } }
$av = Ask { @(Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntiVirusProduct | ForEach-Object { @{ name = $_.displayName; state = [int64]$_.productState } }) }
$fw = Ask { @(Get-NetFirewallProfile -PolicyStore ActiveStore | ForEach-Object { @{ name = [string]$_.Name; on = ([string]$_.Enabled -eq 'True') } }) }
$guard = Ask { Get-CimInstance -Namespace root/Microsoft/Windows/DeviceGuard -ClassName Win32_DeviceGuard }
$names = @{}; Ask { Get-Process | ForEach-Object { $names[[int]$_.Id] = $_.ProcessName } }
$ports = Ask { @(Get-NetTCPConnection -State Listen | Where-Object { $_.LocalAddress -notlike '127.*' -and $_.LocalAddress -ne '::1' } |
  ForEach-Object { @{ port = [int]$_.LocalPort; app = [string]$names[[int]$_.OwningProcess] } }) }
$old = Ask { @(Get-CimInstance Win32_SystemDriver -Filter "Name='mrxsmb10'").Count }
$programs = Ask { @('HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*', 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' |
  ForEach-Object { Get-ItemProperty $_ -ErrorAction SilentlyContinue } | Where-Object { $_.DisplayName -and -not $_.SystemComponent -and [string]$_.InstallDate -match '^\d{8}$' } |
  ForEach-Object { @{ day = ([string]$_.InstallDate).Insert(6, '-').Insert(4, '-'); name = [string]$_.DisplayName } } | Where-Object { $_.day -ge (Day $since) }) }
@{
  today = Day (Get-Date)
  system = Ask { (Get-CimInstance Win32_OperatingSystem).Caption }
  defender = $defender
  antivirus = $av
  ransomware = Ask { [int](Get-MpPreference).EnableControlledFolderAccess }
  firewall = $fw
  remote_desktop_off = Reg 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server' 'fDenyTSConnections'
  old_sharing = $old
  encryption = Ask { [int](New-Object -ComObject Shell.Application).NameSpace($env:SystemDrive + '\').Self.ExtendedProperty('System.Volume.BitLockerProtection') }
  secure_boot = Reg 'HKLM:\SYSTEM\CurrentControlSet\Control\SecureBoot\State' 'UEFISecureBootEnabled'
  memory_integrity = Ask { if ($guard) { [bool](@($guard.SecurityServicesRunning) -contains 2) } }
  uac = Reg 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' 'EnableLUA'
  uac_prompt = Reg 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' 'ConsentPromptBehaviorAdmin'
  winlogon = Ask { Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon' }
  auto_sign_in = Reg 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon' 'AutoAdminLogon'
  last_update = Ask { Day (Get-HotFix | Where-Object InstalledOn | Sort-Object InstalledOn | Select-Object -Last 1).InstalledOn }
  restart_waiting = Ask { Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired' }
  smart_screen = Reg 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer' 'SmartScreenEnabled'
  ports = $ports
  week = @{
    caught = Events 'Microsoft-Windows-Windows Defender/Operational' @(1116) { param($e) $e.Properties[7].Value }
    shut_off = Events 'Microsoft-Windows-Windows Defender/Operational' @(5001, 5010, 5012) { param($e) 'Virus protection' }
    services = Events 'System' @(7045) { param($e) $e.Properties[0].Value }
    programs = $programs
  }
} | ConvertTo-Json -Depth 5 -Compress
"""

# id: (area, name, risk, why it matters, steps, the Windows page that has it)
CHECKS: dict[str, tuple[str, str, str, str, str, str]] = {
    "antivirus": ("Viruses", "Live virus protection", "high", "Without it, a bad download runs the moment you open it.",
                  "Open Virus & threat protection, choose Manage settings, and turn on Real-time protection.", "windowsdefender://threat"),
    "virus_list": ("Viruses", "Fresh virus list", "medium", "New viruses are missed when the list is old.",
                   "Open Virus & threat protection and press Check for updates under Protection updates.", "windowsdefender://threat"),
    "scan": ("Viruses", "A virus scan this week", "low", "A scan finds what was already here before protection knew about it.",
             "Open Virus & threat protection and press Quick scan. It takes a few minutes.", "windowsdefender://threat"),
    "tamper": ("Viruses", "Tamper protection", "medium", "The first thing much malware does is switch protection off.",
               "Open Virus & threat protection, choose Manage settings, and turn on Tamper Protection.", "windowsdefender://threat"),
    "ransomware": ("Viruses", "Folder lock against ransomware", "low", "It stops an unknown program from scrambling your documents.",
                   "Open Virus & threat protection, choose Manage ransomware protection, and turn on Controlled folder access. It also stops your own tools from saving there until you allow each one.", "windowsdefender://ransomwareprotection"),
    "firewall": ("Network", "Windows firewall", "high", "It is what keeps other devices on the same Wi-Fi out.",
                 "Open Firewall & network protection and turn it on for all three networks.", "windowsdefender://network"),
    "remote_desktop": ("Network", "Remote Desktop kept off", "high", "Left on, anyone who can reach this computer can try your password.",
                       "Open Settings, System, Remote Desktop, and turn it off.", "ms-settings:remotedesktop"),
    "old_sharing": ("Network", "Old file sharing removed", "medium", "The first version of Windows file sharing let the WannaCry worm spread.",
                    "Open Optional features, choose More Windows features, and clear SMB 1.0/CIFS File Sharing Support.", "ms-settings:optionalfeatures"),
    "encryption": ("Lost or stolen", "Drive encryption", "high", "Without it, whoever has the laptop can read every file, with no password.",
                   "Open Device encryption and turn it on. Keep the recovery key somewhere that isn't this computer.", "ms-settings:deviceencryption"),
    "auto_sign_in": ("Lost or stolen", "A sign-in at start-up", "medium", "Otherwise, opening the lid is enough to get in.",
                     "Open Sign-in options and turn on a PIN or fingerprint, then switch automatic sign-in off.", "ms-settings:signinoptions"),
    "backup": ("Lost or stolen", "A backup you have tested", "high", "It is the only way back from ransomware, a theft or a dead drive.",
               "Copy your files to a drive you unplug afterwards, open one file from the copy to be sure, then press the button below.", ""),
    "secure_boot": ("Windows", "Secure Boot", "medium", "It stops something from loading before Windows does.",
                    "It is switched on in the computer's own setup screen (UEFI). Look up the steps for your model before you change it.", "windowsdefender://devicesecurity"),
    "memory_integrity": ("Windows", "Memory integrity", "medium", "It stops a bad driver from taking over the heart of Windows.",
                         "Open Device security, choose Core isolation details, and turn on Memory integrity. Some older drivers and games may stop working.", "windowsdefender://coreisolation"),
    "uac": ("Windows", "A question before big changes", "medium", "Otherwise a program can change anything without you seeing it.",
            "Open Start, type UAC, and move the slider up from Never notify.", ""),
    "updates": ("Windows", "Current Windows updates", "high", "Most break-ins use holes that already have a fix.",
                "Open Windows Update and press Check for updates.", "ms-settings:windowsupdate"),
    "smart_screen": ("Windows", "A warning before unknown programs", "medium", "It warns you before a program nobody has seen before runs.",
                     "Open App & browser control, choose Reputation-based protection, and turn on Check apps and files.", "windowsdefender://smartscreenpua"),
}

# What only the person can say. iPhone names and places as in Apple's own guides (December 2026).
PHONE: dict[str, tuple[str, str, str, str, str]] = {
    "passcode": ("Lost or stolen", "A six-digit passcode", "high", "It is what encrypts the phone.",
                 "Settings, Face ID & Passcode, Change Passcode."),
    "stolen": ("Lost or stolen", "Stolen Device Protection", "high", "A thief who saw your passcode still can't change your Apple Account.",
               "Settings, Face ID & Passcode, Stolen Device Protection. Choose Always."),
    "find_my": ("Lost or stolen", "Find My", "medium", "You can find, lock or erase the phone from anywhere.",
                "Settings, your name, Find My, Find My iPhone."),
    "updates": ("Software", "Automatic updates", "high", "Most attacks on phones use holes that already have a fix.",
                "Settings, General, Software Update, Automatic Updates."),
    "backup": ("Software", "A backup this month", "medium", "A lost phone then costs you the phone, not what is on it.",
               "Settings, your name, iCloud, iCloud Backup. Check the date of the last one."),
    "two_step": ("Accounts", "Two-factor on your Apple Account", "high", "Your password alone then opens nothing.",
                 "Settings, your name, Sign-In & Security, Two-Factor Authentication."),
    "profiles": ("Accounts", "No unknown profiles", "medium", "A profile can route your traffic or manage your phone for someone else.",
                 "Settings, General, VPN & Device Management. Remove what you didn't add."),
    "sharing": ("Accounts", "A check of who can see you", "medium", "It shows every person and app that can see your location, photos and more.",
                "Settings, Privacy & Security, Safety Check, Manage Sharing & Access."),
}

LANES = {"caught": "Viruses caught", "shut_off": "Protection switched off", "services": "New background services", "programs": "New programs"}


def _item(key: str, state: str, seen: str, table: str = "computer", said: str = "") -> dict[str, Any]:
    if table == "phone":
        area, name, risk, why, how = PHONE[key]
        page = ""
    else:
        area, name, risk, why, how, page = CHECKS[key]
    return {"id": key, "area": area, "name": name, "risk": risk, "why": why, "how": how, "state": state, "seen": seen, "said": said, "page": bool(page), "asks": table == "phone" or key == "backup"}


def _number(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _list(value: Any) -> list[dict[str, Any]] | None:
    """PowerShell writes a list of one as the thing itself and an empty list as {}. None means it could not be read."""
    if value is None:
        return None
    if value == {}:
        return []
    return [entry for entry in (value if isinstance(value, list) else [value]) if isinstance(entry, dict)]


def _days(count: int) -> str:
    return "today" if count <= 0 else "yesterday" if count == 1 else f"{count} days ago"


def _date(text: Any) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def judge(raw: dict[str, Any], today: date) -> dict[str, tuple[str, str]]:
    """What the answers mean: id -> (on | partial | off | unknown, what was seen)."""
    none = ("unknown", "Windows gave no answer.")
    out = {key: none for key in CHECKS if key != "backup"}
    defender = raw.get("defender") if isinstance(raw.get("defender"), dict) else None
    # Another virus program registers itself with Windows; Defender then steps back.
    others = [entry for entry in _list(raw.get("antivirus")) or [] if "defender" not in str(entry.get("name")).lower()]
    running = [entry for entry in others if (_number(entry.get("state")) or 0) & 0xF000 == 0x1000]
    if defender and defender.get("on") and defender.get("live"):
        out["antivirus"] = ("on", "Microsoft Defender is watching.")
    elif running:
        out["antivirus"] = ("on", f"{str(running[0]['name'])[:60]} is watching.")
    elif defender:
        out["antivirus"] = ("off", "Nothing is watching right now.")
    if running and not (defender and defender.get("live")):
        fresh = not (_number(running[0].get("state")) or 0) & 0xF0
        out["virus_list"] = ("on", "Its list is current.") if fresh else ("off", "Its list is out of date.")
        for key in ("scan", "tamper", "ransomware"):
            out[key] = ("unknown", f"Look in {str(running[0]['name'])[:60]}. Windows can't see this.")
    elif defender:
        age = _number(defender.get("age"))
        if age is not None:
            state = "on" if age <= 3 else "partial" if age <= 7 else "off"
            out["virus_list"] = (state, f"Updated {_days(age)}." if age < 10000 else "Never updated.")
        scans = [value for value in (_number(defender.get("quick")), _number(defender.get("full"))) if value is not None]
        if scans:
            age = min(scans)
            out["scan"] = ("off", "No scan on record.") if age >= 10000 else ("on" if age <= WEEK else "partial" if age <= 30 else "off", f"Last scan {_days(age)}.")
        if defender.get("tamper") is not None:
            out["tamper"] = ("on", "Tamper Protection is on.") if defender["tamper"] else ("off", "Tamper Protection is off.")
        folders = _number(raw.get("ransomware"))
        if folders is not None:
            out["ransomware"] = ("on", "Controlled folder access is on.") if folders == 1 else ("partial", "It only takes notes, it doesn't block.") if folders in (2, 4) else ("off", "Controlled folder access is off.")
    profiles = _list(raw.get("firewall"))
    if profiles:
        shut = [str(profile.get("name"))[:20] for profile in profiles if profile.get("on") is not True]
        out["firewall"] = ("on", "On for every kind of network.") if not shut else ("off", "Off for every kind of network.") if len(shut) == len(profiles) else ("off", f"Off for: {', '.join(shut)}.")
    value = _number(raw.get("remote_desktop_off"))
    if value is not None:
        out["remote_desktop"] = ("on", "Nobody can sign in from another computer.") if value == 1 else ("off", "Remote Desktop accepts connections.")
    value = _number(raw.get("old_sharing"))
    if value is not None:
        out["old_sharing"] = ("on", "The old version isn't installed.") if value == 0 else ("off", "The old version is still installed.")
    value = _number(raw.get("encryption"))
    if value in (1, 6):
        out["encryption"] = ("on", "The Windows drive is encrypted.")
    elif value == 2:
        out["encryption"] = ("off", "The Windows drive is not encrypted.")
    elif value in (3, 4, 5, 8):
        out["encryption"] = ("partial", {3: "It is being encrypted now.", 4: "Encryption is being removed.", 8: "Encrypted, but the key isn't protected yet. Sign in with a Microsoft account to finish."}.get(value, "Encryption is paused."))
    value = _number(raw.get("secure_boot"))
    if value is not None:
        out["secure_boot"] = ("on", "Secure Boot is on.") if value == 1 else ("off", "Secure Boot is off.")
    if isinstance(raw.get("memory_integrity"), bool):
        out["memory_integrity"] = ("on", "Memory integrity is running.") if raw["memory_integrity"] else ("off", "Memory integrity isn't running.")
    value, prompt = _number(raw.get("uac")), _number(raw.get("uac_prompt"))
    if value is not None:
        out["uac"] = ("off", "Windows never asks.") if value == 0 or prompt == 0 else ("on", "Windows asks first.")
    if raw.get("winlogon") is True:
        out["auto_sign_in"] = ("off", "It signs in by itself.") if str(raw.get("auto_sign_in")) == "1" else ("on", "It waits for you to sign in.")
    last = _date(raw.get("last_update"))
    if last:
        age = (today - last).days
        state, seen = "on" if age <= 40 else "partial" if age <= 70 else "off", f"Last Windows update installed {_days(age)}."
        if raw.get("restart_waiting") is True:
            state, seen = "off" if state == "off" else "partial", seen + " A restart is waiting."
        out["updates"] = (state, seen)
    word = str(raw.get("smart_screen") or "").lower()
    if word:
        out["smart_screen"] = ("off", "Windows doesn't warn you.") if word == "off" else ("on", "Windows warns you first.")
    return out


def week_of(raw: dict[str, Any], today: date) -> dict[str, Any]:
    """What was recorded on each of the last seven days. A log that can't be read is None, not zero."""
    days = [(today - timedelta(days=back)).isoformat() for back in range(WEEK - 1, -1, -1)]
    week = raw.get("week") if isinstance(raw.get("week"), dict) else {}
    lanes = []
    for key, name in LANES.items():
        found = _list(week.get(key))
        if found is None:
            lanes.append({"id": key, "name": name, "days": None, "total": None, "what": []})
            continue
        found = [entry for entry in found if entry.get("day") in days]
        seen: dict[tuple[str, str], int] = {}
        for entry in found:
            line = (str(entry["day"]), re.sub(r"\s+", " ", str(entry.get("name") or "")).strip()[:90] or "No name given")
            seen[line] = seen.get(line, 0) + 1
        lanes.append({"id": key, "name": name, "days": [sum(1 for entry in found if entry["day"] == day) for day in days], "total": len(found),
                      "what": [{"day": day, "name": text, "times": times} for (day, text), times in sorted(seen.items(), reverse=True)][:MAX_SHOWN]})
    return {"days": days, "lanes": lanes}


def open_doors(raw: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Programs that listen for other devices. The firewall may still keep those out."""
    ports = _list(raw.get("ports"))
    if ports is None:
        return None
    apps: dict[str, set[int]] = {}
    for entry in ports:
        number = _number(entry.get("port"))
        if number:
            apps.setdefault(str(entry.get("app") or "")[:60] or "Unknown", set()).add(number)
    windows = {"system", "svchost", "lsass", "wininit", "services", "spoolsv"}
    rows = [{"app": app, "ports": sorted(numbers)[:12], "more": max(0, len(numbers) - 12), "windows": app.lower() in windows} for app, numbers in apps.items()]
    return sorted(rows, key=lambda row: (row["windows"], row["app"].lower()))[:MAX_SHOWN]


def look() -> dict[str, Any]:
    """Ask this computer. Also what the helper on another computer answers with."""
    if sys.platform != "win32":
        return {"error": "The wall can check Windows computers only."}
    done = run_process(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SCRIPT], timeout=CHECK_TIMEOUT, errors_to_output=False)
    if done.timed_out or done.stopped:
        return {"error": "Windows took too long to answer."}
    try:
        raw = json.loads(done.output)
    except ValueError:
        return {"error": "Windows gave no answer that could be read."}
    return raw if isinstance(raw, dict) else {"error": "Windows gave no answer that could be read."}


class SecurityWall:
    def __init__(self, home: Path, *, name: Callable[[], str] = lambda: "This computer", others: tuple[Any, ...] = (),
                 looker: Callable[[], dict[str, Any]] = look, opener: Callable[[str], None] | None = None,
                 locked: Callable[[], bool] = lambda: False, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.path = home / "security-wall.json"
        self._name, self._others, self._looker, self._opener, self._locked, self._clock = name, others, looker, opener, locked, clock
        self._lock = threading.Lock()
        self._checking = False
        self._problem: dict[str, str] = {}

    # ---- the file ------------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        for key, kind in (("results", dict), ("said", dict), ("phones", list)):
            if not isinstance(data.get(key), kind):
                data[key] = kind()
        return data

    # ---- checking ------------------------------------------------------------------------
    def check(self, wait: bool = False) -> None:
        """Look at every computer again, in the background. A second press while it looks does nothing."""
        with self._lock:
            if self._checking:
                return
            self._checking = True
        thread = threading.Thread(target=self._check, name="security-wall", daemon=True)
        thread.start()
        if wait:
            thread.join()

    def _check(self) -> None:
        try:
            self._keep("this", self._looker)
            for other in self._others:
                if other.on() and not self._locked():
                    self._keep(other.id, lambda other=other: other.call("security_wall", {}))
        finally:
            with self._lock:
                self._checking = False

    def _keep(self, device: str, ask: Callable[[], dict[str, Any]]) -> None:
        try:
            raw = ask()
            problem = str(raw.get("error") or "")
        except Exception as error:  # noqa: BLE001  - one computer that can't answer must not stop the others
            raw, problem = {}, str(error)[:200] or type(error).__name__
        with self._lock:
            if problem:
                self._problem[device] = problem
                return  # the last good answer stays, with its own time, until it is too old to count
            self._problem.pop(device, None)
            data = self._load()
            data["results"][device] = {"at": self._clock().isoformat(), "raw": raw}
            atomic_write_json(self.path, data)

    # ---- what the person says ------------------------------------------------------------
    def say(self, device: str, check: str, done: bool) -> None:
        with self._lock:
            data = self._load()
            known = PHONE if any(phone.get("id") == device for phone in data["phones"]) else ("backup",) if device in {"this", *(other.id for other in self._others)} else ()
            if check not in known:
                raise ValueError("That isn't something you can tell the wall.")
            data["said"].setdefault(device, {})[check] = {"done": done, "on": self._today().isoformat()}
            atomic_write_json(self.path, data)

    def add_phone(self, name: str) -> str:
        name = re.sub(r"\s+", " ", str(name or "")).strip()[:30]
        if not name:
            raise ValueError("Give the phone a name.")
        with self._lock:
            data = self._load()
            if len(data["phones"]) >= MAX_PHONES:
                raise ValueError(f"The wall holds {MAX_PHONES} phones.")
            if any(phone.get("name", "").lower() == name.lower() for phone in data["phones"]):
                raise ValueError("There is already a phone with that name.")
            phone = {"id": f"phone-{uuid4().hex[:8]}", "name": name}
            data["phones"].append(phone)
            atomic_write_json(self.path, data)
        return phone["id"]

    def remove_phone(self, device: str) -> None:
        with self._lock:
            data = self._load()
            data["phones"] = [phone for phone in data["phones"] if phone.get("id") != device]
            data["said"].pop(device, None)
            atomic_write_json(self.path, data)

    def open_page(self, check: str) -> None:
        """Open the Windows page for one check, on this computer. Only pages from the list above."""
        page = CHECKS[check][5] if check in CHECKS else ""
        if not page:
            raise ValueError("There is no Windows page for that one.")
        if self._opener:
            self._opener(page)
        elif sys.platform == "win32":
            import os

            os.startfile(page)  # noqa: S606  - a fixed address from CHECKS
        else:
            raise ValueError("That page is part of Windows.")

    # ---- the wall ------------------------------------------------------------------------
    def _today(self) -> date:
        return self._clock().astimezone().date()

    def _said(self, data: dict[str, Any], device: str, key: str, table: str) -> dict[str, Any]:
        word = data["said"].get(device, {}).get(key)
        day = _date(word.get("on")) if isinstance(word, dict) else None
        if day is None:
            return _item(key, "unknown", "Only you can say.", table)
        if (self._today() - day).days > ASK_AGAIN_DAYS:
            return _item(key, "unknown", "You said so more than six months ago. Is it still true?", table)
        return _item(key, "on" if word.get("done") is True else "off", "You said it's done." if word.get("done") is True else "You said it isn't done.", table, said=day.isoformat())

    def _computer(self, data: dict[str, Any], device: str, name: str) -> dict[str, Any]:
        result = data["results"].get(device)
        result = result if isinstance(result, dict) and isinstance(result.get("raw"), dict) else {}
        try:
            at = datetime.fromisoformat(str(result.get("at")))
            old = self._clock() - at > timedelta(hours=OLD_HOURS)
        except (TypeError, ValueError):
            at, old = None, True
        raw = result.get("raw", {})
        day = _date(raw.get("today")) or self._today()
        why = "The last check is too old to count." if at else "Not checked yet."
        judged = judge(raw, day) if not old else {key: ("unknown", why) for key in CHECKS if key != "backup"}
        items = [self._said(data, device, key, "computer") if key == "backup" else _item(key, *judged[key]) for key in CHECKS]
        return {"id": device, "kind": "computer", "name": name, "mine": device == "this", "checked_at": at.isoformat() if at else "", "old": bool(at) and old,
                "problem": self._problem.get(device, ""), "system": str(raw.get("system") or "")[:60], "items": items,
                "week": week_of(raw, day) if at and not old else None, "doors": open_doors(raw) if at and not old else None}

    def view(self) -> dict[str, Any]:
        with self._lock:
            data, checking = self._load(), self._checking
            devices = [self._computer(data, "this", self._name())]
            devices += [self._computer(data, other.id, other.label) for other in self._others if other.on()]
            devices += [{"id": phone["id"], "kind": "phone", "name": str(phone["name"]), "mine": False, "checked_at": "", "old": False, "problem": "", "system": "", "week": None, "doors": None,
                         "items": [self._said(data, phone["id"], key, "phone") for key in PHONE]} for phone in data["phones"] if isinstance(phone, dict) and phone.get("id") and phone.get("name")]
        return {"checking": checking, "devices": devices, "phones_left": MAX_PHONES - len(data["phones"])}
