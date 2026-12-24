"""Run nmap (https://nmap.org), if the person has installed it. The app never installs it.

Two users:
- network.py, the simple safety check, with commands fixed in code;
- the advanced tool (``nmap_scan``), where the assistant picks the options and the person
  allows the exact command first. ``plan_scan`` checks every option and target before
  that question is even asked.

Nearly everything nmap can do is available. Left out on purpose:
- scripts nmap itself puts in its "dos" category, which can crash the device;
- faking another address, decoys, and bouncing a scan through someone else's device;
- random internet targets and lists of targets read from files (the person could not see
  on the card what would be scanned);
- options that read or write files. The app saves each advanced scan itself, in nmap's
  normal, XML and grepable formats, in <data home>/scans.
Options are an allowlist with exact spellings, because nmap accepts shortened option
names: a list of forbidden words would be easy to slip past.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
import shlex
import shutil
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .commands import Finished, run_process

GET_NMAP = "nmap is not installed on this computer. The person can get it from https://nmap.org/download.html (it is free) and then ask again. Do not install it yourself."
MAX_XML_BYTES = 16 * 1024 * 1024
MAX_PRIVATE_ADDRESSES = 65536
MAX_INTERNET_ADDRESSES = 256
MAX_MINUTES = 240


class NmapError(ValueError):
    pass


def find_nmap() -> str | None:
    """nmap's usual Windows folders first, then the PATH."""
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(variable)
        if base:
            candidate = Path(base) / "Nmap" / "nmap.exe"
            if candidate.is_file():
                return str(candidate)
    return shutil.which("nmap")


def clean(value: Any, limit: int = 60) -> str:
    """Text a device reported about itself, cut down to plain characters. Anyone on the
    network can choose what their device says, so it is never trusted."""
    return " ".join(re.sub(r"[^\w .,:/()+-]", " ", str(value or "")).split())[:limit]


# ---- the options -------------------------------------------------------------------------
_TIME = r"\d+(\.\d+)?(ms|s|m|h)?"
_NUM = r"\d{1,6}"
_PORTS = r"[0-9TUSP:,*\-\[\]]{1,600}|[a-z0-9,\-\[\]*?]{1,200}"
_ADDRESSES = r"[0-9A-Fa-f.:/,\-]{1,400}"

# Options that stand alone.
FLAGS = {
    "-sL", "-sn", "-Pn", "-PE", "-PP", "-PM", "-n", "-R", "--system-dns", "--traceroute", "-F", "-r", "-sV", "--version-light",
    "--version-all", "--version-trace", "-sC", "-O", "--osscan-limit", "--osscan-guess", "--fuzzy", "-A", "-6", "--open", "--reason",
    "--packet-trace", "--script-trace", "--privileged", "--unprivileged", "--send-eth", "--send-ip", "--disable-arp-ping",
    "--defeat-rst-ratelimit", "--defeat-icmp-ratelimit", "--allports", "--resolve-all", "--unique", "-v", "-vv", "-vvv", "-d", "-dd",
}
# Options with the value stuck on: -p80, -T4, -PS22,80, -sSU ...
GLUED = [
    re.compile(r"-s[STUAWMNFXYZO]{1,3}"),
    re.compile(r"-T[0-5]"),
    re.compile(rf"-p({_PORTS})"),
    re.compile(r"-P[SAUYO][0-9,\-]{0,200}"),
    re.compile(r"-[vd][0-9]"),
]
# Options with a value, as "--name value" or "--name=value".
VALUES = {
    "-p": _PORTS, "--exclude-ports": _PORTS, "--top-ports": r"\d{1,5}", "--port-ratio": r"0?\.\d+|0|1", "--exclude": _ADDRESSES,
    "--dns-servers": _ADDRESSES, "--version-intensity": r"[0-9]", "--scanflags": r"[A-Za-z0-9]{1,30}", "-e": r"[A-Za-z0-9_.\-]{1,40}",
    "--min-hostgroup": _NUM, "--max-hostgroup": _NUM, "--min-parallelism": r"\d{1,3}", "--max-parallelism": _NUM,
    "--min-rtt-timeout": _TIME, "--max-rtt-timeout": _TIME, "--initial-rtt-timeout": _TIME, "--max-retries": r"\d{1,2}",
    "--host-timeout": _TIME, "--script-timeout": _TIME, "--scan-delay": _TIME, "--max-scan-delay": _TIME, "--stats-every": _TIME,
    "--min-rate": r"\d{1,4}", "--max-rate": _NUM, "--max-os-tries": r"\d{1,2}",
}
# For testing your own firewall. Only on private addresses, and asked every time.
FIREWALL_FLAGS = {"-f", "--badsum"}
FIREWALL_VALUES = {"--mtu": r"\d{1,4}", "-g": r"\d{1,5}", "--source-port": r"\d{1,5}", "--data-length": r"\d{1,4}", "--ttl": r"\d{1,3}"}
REFUSED = {
    "-iL": "reads targets from a file; put them in targets", "-iR": "scans random computers on the internet", "-D": "makes other people's computers look like the scanner",
    "-S": "fakes the sending address", "--spoof-mac": "fakes this computer's hardware address", "-sI": "bounces the scan through someone else's device",
    "-b": "bounces the scan through someone else's server", "--proxies": "hides where the scan comes from", "--excludefile": "reads a file; use --exclude",
    "--resume": "reads a file", "-oN": "the app already saves every scan", "-oX": "the app already saves every scan", "-oG": "the app already saves every scan",
    "-oA": "the app already saves every scan", "-oS": "the app already saves every scan",
}
CATEGORIES = {"all", "auth", "broadcast", "brute", "default", "discovery", "dos", "exploit", "external", "fuzzer", "intrusive", "malware", "safe", "version", "vuln"}
# Script kinds that pause and explain the risk, then wait for the person every time.
ASK_EVERY_TIME = {"auth", "brute", "dos", "exploit", "fuzzer", "intrusive", "malware", "vuln"}
# The kind that can knock a device offline. Allowed, but only one named script at a time
# against one of the person's own devices, never swept in by a category or a wildcard.
CRASH = "dos"


def script_catalog(nmap: str) -> dict[str, set[str]]:
    """Every installed script and its categories, from nmap's own scripts/script.db."""
    program = Path(nmap)
    folders = [program.parent, Path(os.path.realpath(nmap)).parent, program.parent.parent / "share" / "nmap"]
    for folder in folders:
        try:
            text = (folder / "scripts" / "script.db").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found = re.findall(r'filename\s*=\s*"([\w.-]+?)\.nse"\s*,\s*categories\s*=\s*\{([^}]*)\}', text)
        return {name: set(re.findall(r'"([\w-]+)"', categories)) for name, categories in found}
    return {}


def _check_scripts(value: str, catalog: dict[str, set[str]]) -> tuple[str, set[str]]:
    """Returns the --script value to use and the categories it may run. Groups are always
    narrowed so nothing from the dos category is picked up with them."""
    if not catalog:
        raise NmapError("nmap's script list (scripts/script.db) was not found, so scripts can't be checked. Run the scan without --script.")
    parts: list[str] = []
    categories: set[str] = set()
    for item in [piece.strip().lower() for piece in value.split(",") if piece.strip()]:
        if not re.fullmatch(r"[a-z0-9*?_-]{1,60}", item):
            raise NmapError(f"--script takes script names, categories or wildcards separated by commas, not '{clean(item)}'. File paths and web addresses are not allowed.")
        group = item in CATEGORIES or "*" in item or "?" in item
        if group:
            # A category or wildcard never pulls in crash (dos) scripts: those run only
            # when named one at a time, so a sweep can't take a device offline by accident.
            if item == CRASH:
                raise NmapError("The 'dos' category runs many crash scripts at once. Name a single dos script instead (for example smb-flood), so it hits one device you choose and pauses first.")
            names = [name for name, kinds in catalog.items() if (item == "all" or item in kinds) and CRASH not in kinds] if item in CATEGORIES else [name for name in fnmatch.filter(catalog, item) if CRASH not in catalog[name]]
            if not names and item not in CATEGORIES:
                raise NmapError(f"This nmap has no script called '{item}'.")
            for name in names:
                categories |= catalog[name]
            parts.append(f"({item}) and not dos")
        else:
            names = fnmatch.filter(catalog, item)
            if not names:
                raise NmapError(f"This nmap has no script called '{item}'.")
            for name in names:
                categories |= catalog[name]
            parts.append(item)
    if not parts:
        raise NmapError("--script needs at least one script or category.")
    return ",".join(parts), categories


def _check_script_args(value: str) -> str:
    if len(value) > 500 or re.search(r"[\x00-\x1f\\@]", value):
        raise NmapError("Those script arguments are not allowed (no file paths, backslashes or @).")
    if re.search(r"unsafe|newtargets|destination|outfile|output|(user|pass)db", value, re.I):
        raise NmapError("Script arguments that crash devices, add targets or use files are left out (unsafe, newtargets, destination, output, userdb, passdb).")
    return value


# ---- the targets -------------------------------------------------------------------------
_PRIVATE = [ipaddress.ip_network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16", "fc00::/7", "fe80::/10", "::1/128")]


def is_private(network: Any) -> bool:
    return any(network.version == block.version and network.subnet_of(block) for block in _PRIVATE)


def check_targets(targets: str) -> tuple[list[str], bool]:
    """The targets as nmap arguments, and whether any of them is outside private address
    space. Names count as internet: what a name points at can change."""
    items = [item for item in re.split(r"[\s,]+", str(targets or "").strip()) if item]
    if not items:
        raise NmapError("Say what to scan: an address (192.168.1.20), a range (192.168.1.0/24 or 192.168.1.10-40) or a name.")
    if len(items) > 64:
        raise NmapError("At most 64 targets at a time.")
    result: list[str] = []
    private_count = internet_count = 0
    for item in items:
        span = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){2}\.)(\d{1,3})-(\d{1,3})", item)
        try:
            if span:
                first, last = int(span[2]), int(span[3])
                ipaddress.ip_address(f"{span[1]}{last}")
                network: Any = ipaddress.ip_network(f"{span[1]}{first}")
                if first > last:
                    raise NmapError(f"'{item}' runs backwards.")
                # The whole range shares its first three numbers; check both ends.
                private = is_private(network) and is_private(ipaddress.ip_network(f"{span[1]}{last}"))
                count = last - first + 1
            else:
                network = ipaddress.ip_network(item, strict=False)
                private, count = is_private(network), network.num_addresses
                item = str(network) if "/" in item else str(network.network_address)
        except NmapError:
            raise
        except ValueError:
            if re.fullmatch(r"[\d.*/-]+", item) or not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,62})(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}))*\.?", item):
                raise NmapError(f"'{clean(item)}' is not an address, a range or a name.") from None
            private, count = item.lower() == "localhost", 1
        if private:
            private_count += count
        else:
            internet_count += count
        result.append(item)
    if private_count > MAX_PRIVATE_ADDRESSES:
        raise NmapError(f"That is more than {MAX_PRIVATE_ADDRESSES} addresses. Scan a smaller range.")
    if internet_count > MAX_INTERNET_ADDRESSES:
        raise NmapError(f"At most {MAX_INTERNET_ADDRESSES} internet addresses at a time.")
    return result, internet_count > 0


# ---- the whole command -------------------------------------------------------------------
@dataclass
class ScanPlan:
    options: list[str]
    targets: list[str]
    internet: bool
    ask_every_time: bool
    warnings: list[str] = field(default_factory=list)

    def command(self) -> str:
        """What the card shows: exactly what runs, apart from where the app saves it."""
        return "nmap " + " ".join(shlex.quote(part) for part in [*self.options, *self.targets])


def plan_scan(options: str, targets: str, catalog: dict[str, set[str]]) -> ScanPlan:
    text = str(options or "")
    if len(text) > 2000 or "\x00" in text:
        raise NmapError("Those options are too long.")
    try:
        # posix=False would keep quotes in values; backslashes are never valid here.
        tokens = shlex.split(text)
    except ValueError as error:
        raise NmapError("The options have an unfinished quote.") from error
    if tokens and tokens[0].lower() in ("nmap", "nmap.exe"):
        tokens = tokens[1:]
    checked: list[str] = []
    categories: set[str] = set()
    firewall = False
    index = 0

    def value_for(name: str, inline: str | None) -> str:
        nonlocal index
        if inline is not None:
            return inline
        if index >= len(tokens) or tokens[index].startswith("-"):
            raise NmapError(f"{name} needs a value.")
        index += 1
        return tokens[index - 1]

    while index < len(tokens):
        token = tokens[index]
        index += 1
        name, equals, rest = token.partition("=")
        inline = rest if equals and name.startswith("--") else None
        if not token.startswith("-"):
            raise NmapError(f"'{clean(token)}' is not an option. Put what to scan in targets.")
        if name in REFUSED:
            raise NmapError(f"{name} is left out: it {REFUSED[name]}." if not REFUSED[name].startswith("the app") else f"{name} is not needed: {REFUSED[name]}.")
        if name == "--script":
            value, found = _check_scripts(value_for(name, inline), catalog)
            categories |= found
            checked += ["--script", value]
        elif name == "--script-args":
            checked += ["--script-args", _check_script_args(value_for(name, inline))]
        elif name in VALUES or name in FIREWALL_VALUES:
            value = value_for(name, inline)
            if not re.fullmatch(VALUES.get(name) or FIREWALL_VALUES[name], value):
                raise NmapError(f"'{clean(value)}' is not a value {name} accepts here.")
            firewall = firewall or name in FIREWALL_VALUES
            checked += [name, value]
        elif token in FLAGS or token in FIREWALL_FLAGS or any(pattern.fullmatch(token) for pattern in GLUED):
            firewall = firewall or token in FIREWALL_FLAGS
            checked.append(token)
        else:
            raise NmapError(f"{clean(token)} is not an option this app allows. Use nmap's exact option names.")
    target_list, internet = check_targets(targets)
    if firewall and internet:
        raise NmapError("The firewall-testing options (-f, --mtu, --source-port, --data-length, --ttl, --badsum) only work on private addresses.")
    if CRASH in categories:
        _require_single_private_host(target_list)
    warnings = []
    if internet:
        warnings.append("This reaches computers on the internet. Only allow it if you own them or have written permission to test them.")
    else:
        warnings.append("Only allow this on a network and devices you own or have written permission to test.")
    if CRASH in categories:
        warnings.append("CAN KNOCK THE DEVICE OFFLINE. This includes a crash (dos) script, meant to overwhelm the target so it stops responding. It may freeze or reboot the device, drop everyone else using it, and there is no undo. Only run it on a single device of yours that you can afford to crash.")
    if categories & {"brute", "auth"}:
        warnings.append("It may try to sign in or guess passwords, which can lock accounts out.")
    if categories & {"exploit", "vuln", "intrusive", "fuzzer", "malware"}:
        warnings.append("It includes scripts that probe for weaknesses and can upset fragile devices.")
    if "external" in categories:
        warnings.append("Some of its scripts send the target's address to outside services.")
    if firewall:
        warnings.append("It uses options for testing a firewall.")
    return ScanPlan(checked, target_list, internet, bool(internet or firewall or categories & ASK_EVERY_TIME), warnings)


def _require_single_private_host(target_list: list[str]) -> None:
    """A crash (dos) script may hit only one of the person's own devices at a time: one
    target, a single private address, never a range, a whole subnet or a name."""
    if len(target_list) != 1:
        raise NmapError("A crash (dos) script may be run against only one device at a time. Give a single address, not several.")
    target = target_list[0]
    try:
        network = ipaddress.ip_network(target, strict=False)
    except ValueError:
        raise NmapError("A crash (dos) script needs a single device address (like 192.168.1.20), not a name or range.") from None
    if network.num_addresses != 1 or not is_private(network):
        raise NmapError("A crash (dos) script may be run only against one single device on your own network, not a range, a whole network or an internet address.")


# ---- running and reading -------------------------------------------------------------------
def run_scan(nmap: str, plan: ScanPlan, folder: Path, *, minutes: int, stop_flag: threading.Event | None) -> tuple[Finished, Path]:
    """Run an allowed scan and save it in all of nmap's formats."""
    folder.mkdir(parents=True, exist_ok=True)
    base = folder / f"nmap-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    # nmap expands % codes in output names.
    argv = [nmap, *plan.options, "-oA", str(base).replace("%", "%%"), *plan.targets]
    return run_process(argv, timeout=minutes * 60, stop_flag=stop_flag), base


@dataclass
class Port:
    number: int
    service: str = ""
    product: str = ""
    scripts: dict[str, str] = field(default_factory=dict)


@dataclass
class Host:
    ip: str
    mac: str = ""
    vendor: str = ""
    ports: list[Port] = field(default_factory=list)
    scripts: dict[str, str] = field(default_factory=dict)
    timed_out: bool = False


def parse_xml(text: str) -> list[Host]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise NmapError("nmap stopped before it finished, so its result can't be read.") from error
    hosts = []
    for item in root.findall("host"):
        status = item.find("status")
        if status is not None and status.get("state") != "up":
            continue
        host = Host(ip="", timed_out=item.get("timedout") == "true")
        for address in item.findall("address"):
            if address.get("addrtype") == "mac":
                host.mac = str(address.get("addr") or "").upper()
                host.vendor = clean(address.get("vendor"), 40)
            elif not host.ip:
                host.ip = str(address.get("addr") or "")
        for port in item.findall("ports/port"):
            state = port.find("state")
            if state is None or state.get("state") != "open":
                continue
            service = port.find("service")
            details = service.attrib if service is not None else {}
            host.ports.append(Port(
                number=int(port.get("portid") or 0), service=clean(details.get("name"), 30),
                product=clean(f"{details.get('product', '')} {details.get('version', '')}", 60),
                scripts={str(script.get("id")): str(script.get("output") or "") for script in port.findall("script")},
            ))
        host.scripts = {str(script.get("id")): str(script.get("output") or "") for script in item.findall("hostscript/script")}
        if host.ip:
            hosts.append(host)
    return hosts


def simple_scan(nmap: str, options: list[str], targets: list[str], *, timeout: float, stop_flag: threading.Event | None) -> list[Host]:
    """One of the safety check's own fixed scans."""
    done = run_process([nmap, *options, "-oX", "-", *targets], timeout=timeout, stop_flag=stop_flag, max_bytes=MAX_XML_BYTES, errors_to_output=False)
    if done.stopped:
        raise NmapError("Stopped by the person.")
    if done.timed_out:
        raise NmapError("The scan took too long and was stopped.")
    return parse_xml(done.output)


def vendor_names(nmap: str, macs: list[str]) -> dict[str, str]:
    """Who made each network card, from the list that comes with nmap (nothing is looked up online)."""
    wanted = {mac: re.sub(r"[^0-9A-F]", "", mac.upper()) for mac in macs}
    found: dict[str, tuple[int, str]] = {}
    for folder in (Path(nmap).parent, Path(os.path.realpath(nmap)).parent.parent / "share" / "nmap"):
        try:
            lines = (folder / "nmap-mac-prefixes").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        table = {}
        for line in lines:
            prefix, _space, vendor = line.partition(" ")
            if re.fullmatch(r"[0-9A-F]{6,9}", prefix):
                table[prefix] = vendor
        for mac, digits in wanted.items():
            for size in (9, 7, 6):
                if digits[:size] in table:
                    found[mac] = (size, clean(table[digits[:size]], 40))
                    break
        break
    return {mac: vendor for mac, (_size, vendor) in found.items()}
