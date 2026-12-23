"""The nmap command builder and target rules. These decide, in code, what Sam may run,
so a small model can't talk its way past them. No scan is ever run here."""
from __future__ import annotations

import pytest

from axiom_ai_engine.nmap import (
    NmapError, ScanPlan, check_targets, clean, find_nmap, is_private, parse_xml, plan_scan,
)

# A small stand-in for the installed-script list (name -> categories).
CATALOG = {
    "smb-os-discovery": {"default", "discovery", "safe"},
    "http-title": {"default", "discovery", "safe"},
    "ssh-brute": {"brute", "intrusive"},
    "http-vuln-cve2015-1635": {"vuln", "intrusive", "exploit"},
    "smb-flood": {"dos", "intrusive"},
    "http-slowloris": {"dos", "intrusive"},
    "whois-ip": {"discovery", "external", "safe"},
}


def plan(options, targets):
    return plan_scan(options, targets, CATALOG)


# ---- targets -------------------------------------------------------------------------
def test_targets_private_and_internet():
    items, internet = check_targets("192.168.1.0/24")
    assert items == ["192.168.1.0/24"] and not internet
    items, internet = check_targets("8.8.8.8")
    assert internet
    # A name counts as internet: what it points at can change.
    _items, internet = check_targets("example.com")
    assert internet


def test_target_range_and_bad_targets():
    items, internet = check_targets("192.168.1.10-40")
    assert items == ["192.168.1.10-40"] and not internet
    with pytest.raises(NmapError):
        check_targets("192.168.1.40-10")  # backwards
    with pytest.raises(NmapError):
        check_targets("not a target!!")
    with pytest.raises(NmapError):
        check_targets("")


def test_internet_address_cap():
    with pytest.raises(NmapError):
        check_targets("1.2.0.0/16")  # far more than the internet cap


# ---- options allowlist ---------------------------------------------------------------
def test_common_options_pass():
    result = plan("-sV -p 1-1000 -T4 --open -O", "192.168.1.5")
    assert result.targets == ["192.168.1.5"]
    assert "-sV" in result.options and "-O" in result.options and "-p" in result.options
    assert not result.ask_every_time  # a plain service scan on a private host is not risky


def test_output_and_spoofing_options_refused():
    # options, target: each option here is left out (saving to files, reading target lists,
    # decoys and faking the sending address).
    for options in ("-oN out.txt", "-iL list.txt", "-D 10.0.0.1", "--spoof-mac 0", "-S 1.2.3.4", "--proxies http://x"):
        with pytest.raises(NmapError):
            plan(options, "192.168.1.5")


def test_unknown_option_refused():
    with pytest.raises(NmapError):
        plan("--totally-made-up", "192.168.1.5")
    # A shortened option name is not accepted; only exact spellings are allowed.
    with pytest.raises(NmapError):
        plan("--spoof", "192.168.1.5")


def test_target_in_options_is_rejected():
    with pytest.raises(NmapError):
        plan("-sV 192.168.1.5", "192.168.1.5")


# ---- scripts -------------------------------------------------------------------------
def test_named_safe_script_ok():
    result = plan("--script smb-os-discovery", "192.168.1.5")
    assert "--script" in result.options and not result.ask_every_time


def test_brute_script_asks_every_time():
    result = plan("--script ssh-brute", "192.168.1.5")
    assert result.ask_every_time
    assert any("sign in" in warning or "password" in warning for warning in result.warnings)


def test_category_group_strips_dos():
    result = plan("--script intrusive", "192.168.1.5")
    joined = " ".join(result.options)
    assert "(intrusive) and not dos" in joined


def test_dos_category_refused_but_named_dos_allowed_on_one_host():
    # The whole dos category at once is refused.
    with pytest.raises(NmapError):
        plan("--script dos", "192.168.1.5")
    # A single named crash script on one private host is allowed, and warns loudly.
    result = plan("--script smb-flood", "192.168.1.5")
    assert result.ask_every_time
    assert any("KNOCK THE DEVICE OFFLINE" in warning for warning in result.warnings)


def test_dos_script_only_one_private_host():
    with pytest.raises(NmapError):
        plan("--script smb-flood", "192.168.1.0/24")       # whole subnet
    with pytest.raises(NmapError):
        plan("--script smb-flood", "192.168.1.5 192.168.1.6")  # two devices
    with pytest.raises(NmapError):
        plan("--script smb-flood", "8.8.8.8")              # internet
    with pytest.raises(NmapError):
        plan("--script http-slowloris", "example.com")     # a name


def test_script_file_path_refused():
    with pytest.raises(NmapError):
        plan("--script /tmp/evil.nse", "192.168.1.5")
    with pytest.raises(NmapError):
        plan("--script http-title --script-args unsafe=1", "192.168.1.5")


def test_firewall_options_private_only():
    result = plan("-f --mtu 24", "192.168.1.5")
    assert result.ask_every_time is False or result.ask_every_time  # firewall alone -> ask
    assert result.ask_every_time
    with pytest.raises(NmapError):
        plan("-f", "8.8.8.8")


def test_external_script_warns():
    result = plan("--script whois-ip", "192.168.1.5")
    assert any("outside services" in warning for warning in result.warnings)


def test_command_text_quotes_targets():
    result = plan("-sV", "192.168.1.5")
    assert result.command().startswith("nmap -sV 192.168.1.5")


# ---- reading results -----------------------------------------------------------------
def test_parse_xml_reads_open_ports_and_cleans_names():
    xml = """<?xml version="1.0"?><nmaprun><host><status state="up"/>
      <address addr="192.168.1.5" addrtype="ipv4"/>
      <address addr="AA:BB:CC:DD:EE:FF" addrtype="mac" vendor="Nasty &lt;script&gt;Vendor"/>
      <ports><port portid="22"><state state="open"/><service name="ssh" product="OpenSSH" version="9.0"/></port>
      <port portid="80"><state state="closed"/><service name="http"/></port></ports>
      </host><host><status state="down"/><address addr="192.168.1.9" addrtype="ipv4"/></host></nmaprun>"""
    hosts = parse_xml(xml)
    assert len(hosts) == 1
    host = hosts[0]
    assert host.ip == "192.168.1.5" and host.mac == "AA:BB:CC:DD:EE:FF"
    assert "<" not in host.vendor and "script" in host.vendor  # cleaned, not dropped
    assert [port.number for port in host.ports] == [22]  # only the open one
    assert "OpenSSH" in host.ports[0].product


def test_parse_xml_rejects_truncated():
    with pytest.raises(NmapError):
        parse_xml("<nmaprun><host>")


def test_clean_strips_control_and_markup():
    assert clean("hello\x00<b>there</b>\nyou") == "hello b there /b you"


def test_is_private():
    import ipaddress
    assert is_private(ipaddress.ip_network("192.168.1.0/24"))
    assert not is_private(ipaddress.ip_network("8.8.8.0/24"))
