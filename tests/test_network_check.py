"""The safety check: picking the right network card (not the VPN), and the fixed verdict
rules. PowerShell and nmap are stubbed; nothing on a real network is touched."""
from __future__ import annotations

import pytest

from axiom_ai_engine import network
from axiom_ai_engine.network import (
    Connection, Finding, SafetyReport, find_active_interface, judge_connection,
    judge_own_ports, read_connection,
)
from axiom_ai_engine.nmap import Host, Port


# The shapes PowerShell returns, as JSON text, keyed by a word in the command.
def fake_ps(adapters, routes, profiles="[]", firewall="[]", ipaddr="[]", wlan="", vpn=""):
    def run(script, *, timeout=30):
        if "Get-NetAdapter" in script and "WireGuard|OpenVPN" in script:
            return vpn
        if "Get-NetAdapter" in script:
            return adapters
        if "Get-NetRoute" in script:
            return routes
        if "Get-NetIPAddress" in script:
            return ipaddr
        if "Get-NetConnectionProfile" in script:
            return profiles
        if "Get-NetFirewallProfile" in script:
            return firewall
        if "netsh wlan" in script:
            return wlan
        return ""
    return run


def test_active_interface_skips_vpn_and_virtual(monkeypatch):
    # The VPN has the first default route (next hop 0.0.0.0); the real Wi-Fi is index 19.
    adapters = """[
      {"Name":"ProtonVPN","InterfaceDescription":"WireGuard Tunnel","InterfaceIndex":48,"HardwareInterface":false,"Virtual":true},
      {"Name":"Wi-Fi","InterfaceDescription":"MediaTek Wi-Fi 6E","InterfaceIndex":19,"HardwareInterface":true,"Virtual":false},
      {"Name":"Ethernet","InterfaceDescription":"Realtek","InterfaceIndex":18,"HardwareInterface":true,"Virtual":false},
      {"Name":"vEthernet","InterfaceDescription":"Hyper-V","InterfaceIndex":54,"HardwareInterface":false,"Virtual":true}
    ]"""
    routes = """[
      {"ifIndex":48,"NextHop":"0.0.0.0","RouteMetric":0,"InterfaceMetric":null},
      {"ifIndex":19,"NextHop":"192.168.0.1","RouteMetric":0,"InterfaceMetric":35}
    ]"""
    ipaddr = '[{"IPAddress":"192.168.0.25","PrefixLength":24}]'
    monkeypatch.setattr(network, "_run_ps", fake_ps(adapters, routes, ipaddr=ipaddr))
    interface = find_active_interface()
    assert interface is not None
    assert interface.index == 19            # the real Wi-Fi, not the VPN (48)
    assert interface.gateway == "192.168.0.1"
    assert interface.ipv4 == "192.168.0.25" and interface.prefix == 24


def test_active_interface_skips_wired_with_no_gateway(monkeypatch):
    # Ethernet is up and hardware but has no default route; Wi-Fi does.
    adapters = """[
      {"Name":"Ethernet","InterfaceDescription":"Realtek","InterfaceIndex":18,"HardwareInterface":true,"Virtual":false},
      {"Name":"Wi-Fi","InterfaceDescription":"MediaTek","InterfaceIndex":19,"HardwareInterface":true,"Virtual":false}
    ]"""
    routes = '[{"ifIndex":19,"NextHop":"192.168.0.1","RouteMetric":0,"InterfaceMetric":35}]'
    monkeypatch.setattr(network, "_run_ps", fake_ps(adapters, routes, ipaddr='[{"IPAddress":"192.168.0.25","PrefixLength":24}]'))
    assert find_active_interface().index == 19


def test_no_default_route_means_no_interface(monkeypatch):
    monkeypatch.setattr(network, "_run_ps", fake_ps("[]", "[]"))
    assert find_active_interface() is None


def test_read_connection_firewall_and_category(monkeypatch):
    adapters = '[{"Name":"Wi-Fi","InterfaceDescription":"MediaTek","InterfaceIndex":19,"HardwareInterface":true,"Virtual":false}]'
    routes = '[{"ifIndex":19,"NextHop":"192.168.0.1","RouteMetric":0,"InterfaceMetric":35}]'
    profiles = '[{"InterfaceIndex":19,"NetworkCategory":0}]'
    firewall = '[{"Name":"Domain","Enabled":1},{"Name":"Private","Enabled":1},{"Name":"Public","Enabled":1}]'
    wlan = "    State : connected\n    SSID : HomeWifi\n    Authentication : WPA2-Personal\n    Cipher : CCMP\n"
    monkeypatch.setattr(network, "_run_ps", fake_ps(adapters, routes, profiles=profiles, firewall=firewall,
                                                    ipaddr='[{"IPAddress":"192.168.0.25","PrefixLength":24}]', wlan=wlan, vpn=""))
    connection = read_connection()
    assert connection.firewall_on is True
    assert connection.category == "Public"
    assert connection.wifi_ssid == "HomeWifi" and "WPA2" in connection.wifi_auth
    assert connection.vpn_on is False


# ---- verdict rules (built in code) ---------------------------------------------------
def test_firewall_off_is_flagged():
    report = SafetyReport()
    judge_connection(Connection(firewall_on=False, category="Public"), report)
    assert any(finding.level == "watch" and "firewall is off" in finding.text for finding in report.findings)


def test_open_wifi_is_flagged():
    report = SafetyReport()
    judge_connection(Connection(firewall_on=True, category="Public", wifi_ssid="CoffeeShop", wifi_auth="Open"), report)
    assert any(finding.level == "watch" and "open" in finding.text.lower() for finding in report.findings)


def test_private_network_away_from_home_is_a_note():
    report = SafetyReport()
    judge_connection(Connection(firewall_on=True, category="Private"), report)
    assert any(finding.level == "note" for finding in report.findings)


def test_notable_open_port_is_flagged():
    report = SafetyReport()
    host = Host(ip="192.168.0.25", ports=[Port(number=3389, service="ms-wbt-server")])
    judge_own_ports(host, report)
    assert any(finding.level == "watch" and "Remote Desktop" in finding.text for finding in report.findings)
    assert report.own_open_ports and report.own_open_ports[0]["port"] == 3389


def test_no_open_ports_is_reassuring():
    report = SafetyReport()
    judge_own_ports(Host(ip="192.168.0.25", ports=[]), report)
    assert any(finding.level == "ok" for finding in report.findings)


def test_report_never_says_simply_safe():
    report = SafetyReport()
    judge_connection(Connection(firewall_on=True, category="Public"), report)
    blob = network.json = __import__("json").dumps(report.as_dict())
    assert "not prove a network is safe" in blob
    assert report.as_dict()["verdict_from"].startswith("fixed rules")
