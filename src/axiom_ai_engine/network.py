"""The simple network safety check: a plain-language read of the connection you are on and
the devices sharing it, with a verdict that comes from fixed rules in this file, not from
the model. The model only runs it and reads the result back.

What it does, in order:
1. Finds the network card actually carrying your traffic to the internet, ignoring VPN and
   virtual adapters, so the check looks at the real local network and not the VPN tunnel.
2. Notes the connection itself: the firewall, whether Windows treats the network as public
   or private, the Wi-Fi security, and whether a VPN is on.
3. If nmap is installed, looks at who else is on the local network and what services your
   own computer is offering to it.

It never decides a network is "safe". It reports what it checked, what it found, and plainly
what it could not see. The findings list is built here; the model turns it into words.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any

from .commands import run_process
from .nmap import Host, clean, find_nmap, is_private, simple_scan, vendor_names

MAX_HOSTS_SHOWN = 80
# A short, light touch on your own computer and the local network only.
DISCOVERY_TIMEOUT = 120
PORTSCAN_TIMEOUT = 180
# The ports worth noticing on a home network: remote control, file sharing, databases,
# cameras and printers. Open to the whole local network, these are what turns a quiet
# laptop into something others can reach.
NOTABLE = {
    23: "Telnet (old remote control, no encryption)", 21: "FTP (old file transfer)", 3389: "Remote Desktop",
    5900: "VNC screen sharing", 445: "Windows file sharing", 139: "Windows file sharing (old)",
    3306: "MySQL database", 5432: "PostgreSQL database", 27017: "MongoDB database", 6379: "Redis database",
    9200: "Elasticsearch", 1433: "SQL Server", 5000: "a local web service", 8080: "a local web service",
    554: "a camera stream (RTSP)", 8443: "a local web service", 11434: "a local AI model server",
}


class NetworkError(ValueError):
    pass


@dataclass
class Interface:
    index: int
    name: str
    description: str
    gateway: str = ""
    ipv4: str = ""
    prefix: int = 24


@dataclass
class Connection:
    interface: Interface | None = None
    category: str = ""          # Public | Private | DomainAuthenticated
    firewall_on: bool = True
    vpn_on: bool = False
    wifi_ssid: str = ""
    wifi_auth: str = ""
    wifi_cipher: str = ""


@dataclass
class Finding:
    level: str   # "ok" | "note" | "watch"
    text: str


@dataclass
class SafetyReport:
    findings: list[Finding] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    not_seen: list[str] = field(default_factory=list)
    hosts: list[dict[str, Any]] = field(default_factory=list)
    own_open_ports: list[dict[str, Any]] = field(default_factory=list)
    subnet: str = ""
    nmap_found: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict_from": "fixed rules in the app, not the model",
            "findings": [{"level": item.level, "text": item.text} for item in self.findings],
            "what_was_checked": self.checked,
            "what_cannot_be_seen": self.not_seen,
            "devices_on_this_network": self.hosts,
            "this_computer_open_to_the_network": self.own_open_ports,
            "local_network": self.subnet,
            "nmap_installed": self.nmap_found,
            "note": "A clean check does not prove a network is safe; it only means these checks found nothing. Say what was checked and what could not be seen.",
        }


def _run_ps(script: str, *, timeout: int = 30) -> str:
    """Run one PowerShell read-only command and return its text (empty if it fails). Used
    only for reading network settings; it changes nothing."""
    done = run_process(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout, errors_to_output=False,
    )
    return done.output if not (done.timed_out or done.stopped) else ""


def _json(text: str) -> Any:
    import json

    try:
        value = json.loads(text) if text.strip() else None
    except json.JSONDecodeError:
        return []
    return value if isinstance(value, list) else [value] if value is not None else []


def find_active_interface() -> Interface | None:
    """The card carrying traffic to the internet, skipping VPN and virtual adapters.

    A default route alone is not enough (a VPN has one too), nor is "up and hardware"
    (a wired card with no gateway is both). We take real hardware adapters that have a
    default route, and among those the one with the lowest route metric.
    """
    adapters = {
        int(item["InterfaceIndex"]): item
        for item in _json(_run_ps(
            "Get-NetAdapter | Where-Object Status -eq 'Up' | "
            "Select-Object Name,InterfaceDescription,InterfaceIndex,HardwareInterface,Virtual | ConvertTo-Json -Compress"
        ))
        if isinstance(item, dict) and item.get("InterfaceIndex") is not None
    }
    routes = [
        item for item in _json(_run_ps(
            "Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | "
            "Select-Object ifIndex,NextHop,RouteMetric,InterfaceMetric | ConvertTo-Json -Compress"
        ))
        if isinstance(item, dict)
    ]

    def real(index: int) -> bool:
        adapter = adapters.get(index)
        return bool(adapter) and bool(adapter.get("HardwareInterface")) and not adapter.get("Virtual")

    def gateway_of(route: dict) -> str:
        return str(route.get("NextHop") or "")

    candidates = [route for route in routes if real(int(route.get("ifIndex") or 0)) and gateway_of(route) not in ("", "0.0.0.0", "::")]
    if not candidates:
        return None

    def metric(route: dict) -> int:
        total = 0
        for key in ("RouteMetric", "InterfaceMetric"):
            try:
                total += int(route.get(key) or 0)
            except (TypeError, ValueError):
                pass
        return total

    best = min(candidates, key=metric)
    index = int(best["ifIndex"])
    adapter = adapters[index]
    interface = Interface(
        index=index, name=clean(adapter.get("Name"), 60), description=clean(adapter.get("InterfaceDescription"), 80),
        gateway=gateway_of(best),
    )
    for item in _json(_run_ps(
        f"Get-NetIPAddress -InterfaceIndex {index} -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
        "Select-Object IPAddress,PrefixLength | ConvertTo-Json -Compress"
    )):
        if isinstance(item, dict) and item.get("IPAddress"):
            interface.ipv4 = str(item["IPAddress"])
            try:
                interface.prefix = int(item.get("PrefixLength") or 24)
            except (TypeError, ValueError):
                interface.prefix = 24
            break
    return interface


_CATEGORY = {0: "Public", 1: "Private", 2: "DomainAuthenticated"}


def read_connection() -> Connection:
    connection = Connection(interface=find_active_interface())
    index = connection.interface.index if connection.interface else None
    for item in _json(_run_ps("Get-NetConnectionProfile | Select-Object InterfaceIndex,NetworkCategory | ConvertTo-Json -Compress")):
        if isinstance(item, dict) and index is not None and int(item.get("InterfaceIndex") or -1) == index:
            raw = item.get("NetworkCategory")
            connection.category = _CATEGORY.get(raw, str(raw)) if not isinstance(raw, str) else raw
    firewall = _json(_run_ps("Get-NetFirewallProfile | Select-Object Name,Enabled | ConvertTo-Json -Compress"))
    enabled = [bool(item.get("Enabled")) if not isinstance(item.get("Enabled"), str) else item.get("Enabled") == "True" for item in firewall if isinstance(item, dict)]
    connection.firewall_on = all(enabled) if enabled else True
    vpn = _run_ps("Get-NetAdapter | Where-Object {$_.Status -eq 'Up' -and ($_.InterfaceDescription -match 'WireGuard|OpenVPN|Tailscale|TAP|VPN|Wintun')} | Select-Object -First 1 Name | ConvertTo-Json -Compress")
    connection.vpn_on = bool(vpn.strip())
    wifi = _run_ps("netsh wlan show interfaces")
    if wifi:
        def field_value(label: str) -> str:
            match = re.search(rf"^\s*{label}\s*:\s*(.+?)\s*$", wifi, re.MULTILINE | re.IGNORECASE)
            return clean(match.group(1), 60) if match else ""
        if field_value("State").lower() == "connected":
            connection.wifi_ssid = field_value("SSID")
            connection.wifi_auth = field_value("Authentication")
            connection.wifi_cipher = field_value("Cipher")
    return connection


# ---- the fixed verdict rules -------------------------------------------------------------
def judge_connection(connection: Connection, report: SafetyReport) -> None:
    report.checked.append("The firewall, whether Windows treats this network as public or private, any VPN, and the Wi-Fi security.")
    if connection.firewall_on:
        report.findings.append(Finding("ok", "The Windows firewall is on for every profile, so other devices can't start connections to this computer unless an app allowed them."))
    else:
        report.findings.append(Finding("watch", "The Windows firewall is off on at least one profile. Other devices on this network may be able to reach services on this computer. Turning it back on is wise on a network you don't fully trust."))
    if connection.category == "Public":
        report.findings.append(Finding("ok", "Windows has this network set to Public, which hides this computer from others on it. That is the safer setting away from home."))
    elif connection.category in ("Private", "DomainAuthenticated"):
        report.findings.append(Finding("note", f"Windows has this network set to {('your home or work' if connection.category == 'Private' else 'a managed')} network, so this computer is more open to others on it. That is fine at home, but set it to Public on a network you don't control."))
    if connection.vpn_on:
        report.findings.append(Finding("ok", "A VPN is on. Your traffic out to the internet is encrypted through it, though the VPN does not change what the devices beside you on this network can see of your computer."))
        report.not_seen.append("A VPN is on, so this check looked at the real local network card beneath it. What you reach through the VPN is not examined here.")
    if connection.wifi_ssid:
        auth = connection.wifi_auth.upper()
        if any(word in auth for word in ("WPA3", "WPA2")):
            report.findings.append(Finding("ok", f"The Wi-Fi '{connection.wifi_ssid}' uses {connection.wifi_auth}, which is up-to-date encryption for the air between you and the router."))
        elif "OPEN" in auth or not auth:
            report.findings.append(Finding("watch", f"The Wi-Fi '{connection.wifi_ssid}' is open (no password), so anyone nearby can read traffic that isn't itself encrypted. A VPN helps here."))
        else:
            report.findings.append(Finding("watch", f"The Wi-Fi '{connection.wifi_ssid}' uses {connection.wifi_auth}, which is older and weaker. Newer encryption (WPA2 or WPA3) is safer."))
    else:
        report.not_seen.append("The Wi-Fi security could not be read (this may be a wired connection, or Windows withheld it).")


def judge_devices(hosts: list[Host], own_ip: str, report: SafetyReport) -> None:
    report.checked.append("Which other devices answer on this local network.")
    others = [host for host in hosts if host.ip != own_ip]
    report.findings.append(Finding("note", f"{len(others)} other device{'s' if len(others) != 1 else ''} answered on this network" + (" (these are listed; names and makers come from the devices themselves, so treat them as a guide)." if others else ".")))
    for host in hosts[:MAX_HOSTS_SHOWN]:
        report.hosts.append({
            "address": host.ip, "hardware_address": host.mac, "maker": host.vendor,
            "this_computer": host.ip == own_ip,
        })


def judge_own_ports(own: Host | None, report: SafetyReport) -> None:
    report.checked.append("What services this computer itself is offering to the local network.")
    if own is None:
        report.not_seen.append("This computer's own open ports could not be read.")
        return
    for port in own.ports:
        entry = {"port": port.number, "service": port.service or NOTABLE.get(port.number, ""), "program": port.product}
        report.own_open_ports.append(entry)
        if port.number in NOTABLE:
            report.findings.append(Finding("watch", f"This computer has {NOTABLE[port.number]} open to the local network (port {port.number}). On a network you don't fully trust, that is a way in for others; close it or limit it to this computer if you don't need it shared."))
    if not report.own_open_ports:
        report.findings.append(Finding("ok", "This computer is not offering any services to the local network that the scan could see, so there is little for a stranger beside you to connect to."))


def run_safety_check(stop_flag: threading.Event | None = None) -> SafetyReport:
    """The whole simple check. Reads the connection always; scans the local network only
    when nmap is installed."""
    report = SafetyReport()
    connection = read_connection()
    if connection.interface is None:
        raise NetworkError("No active network connection was found to check. Connect to a network and try again.")
    judge_connection(connection, report)
    nmap = find_nmap()
    report.nmap_found = bool(nmap)
    interface = connection.interface
    own_ip = interface.ipv4
    if not nmap:
        report.not_seen.append("nmap is not installed, so the other devices on the network and this computer's own open ports were not checked. Install it from https://nmap.org to include them.")
        return report
    if not own_ip:
        report.not_seen.append("This computer's address on the network could not be read, so the device scan was skipped.")
        return report
    try:
        network = ipaddress.ip_network(f"{own_ip}/{interface.prefix}", strict=False)
    except ValueError:
        report.not_seen.append("The local network range could not be worked out, so the device scan was skipped.")
        return report
    if not is_private(network):
        report.not_seen.append("This computer's address is not a normal home-network address, so the device scan was skipped as a precaution.")
        return report
    if network.num_addresses > 4096:
        network = ipaddress.ip_network(f"{own_ip}/24", strict=False)
    report.subnet = str(network)
    hosts = simple_scan(nmap, ["-sn", "-T4", "--host-timeout", "20s"], [str(network)], timeout=DISCOVERY_TIMEOUT, stop_flag=stop_flag)
    macs = [host.mac for host in hosts if host.mac]
    names = vendor_names(nmap, macs) if macs else {}
    for host in hosts:
        if host.mac and not host.vendor and host.mac in names:
            host.vendor = names[host.mac]
    judge_devices(hosts, own_ip, report)
    own_hosts = simple_scan(nmap, ["-T4", "-F", "--host-timeout", "60s"], [own_ip], timeout=PORTSCAN_TIMEOUT, stop_flag=stop_flag)
    judge_own_ports(own_hosts[0] if own_hosts else None, report)
    return report
