"""A sealed browser machine for high-risk websites, on the VirtualBox already installed.

A small Debian machine that belongs to this app alone:
- nothing is shared with Windows: no clipboard, drag and drop, folders, USB, sound or camera;
- its network card reaches only this computer, never the internet or the home network. Web
  pages go through the app's own proxy (sealed_net.py), only while the VPN is on, over an
  encrypted link that this app opens to the machine. The machine never connects to Windows;
- it starts from the same clean snapshot every time, and what a visit changed is thrown away;
- downloads, printing, passwords, camera and microphone are off in its browser.

The app works only on the machine it made itself (by its id). Others are never touched.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import sealed_page
from .fileio import atomic_write_bytes, atomic_write_json
from .sealed_net import NetError, SealedProxy, Vpn

IMAGE_URL = "https://cloud.debian.org/images/cloud/trixie/latest/"
IMAGE_NAME = "debian-13-generic-amd64.tar.xz"
PACKAGE_HOSTS = {"deb.debian.org", "security.debian.org"}
NAME = "Sam sealed browser"
SNAPSHOT = "clean"
MAC = "0800275A6D01"
GUEST_HOST_NUMBER = 5  # x.x.x.5: below the addresses VirtualBox and other tools hand out
FREE_GB = 20
UPDATE_DAYS = 7
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
SEED_NAMES = ("user-data", "meta-data", "network-config")  # the first-start disc
SETUP = Path(__file__).with_name("sealed_setup.sh")
PAGE = Path(sealed_page.__file__)
PAGE_BYTES = 400_000  # the most one page step may send back


class SealedError(RuntimeError):
    """Something the person can read and act on."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(args: list[str], *, text: str | None = None, timeout: float = 60) -> str:
    try:
        # Bytes, not text: Windows' text mode would end every line sent with \r\n, which bash inside the machine can't read.
        done = subprocess.run(args, input=None if text is None else text.encode(), capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise SealedError(f"{Path(args[0]).stem} took too long.") from None
    except OSError as error:
        raise SealedError(f"{Path(args[0]).stem} could not start ({error.__class__.__name__}).") from None
    out, err = (part.decode("utf-8", "replace").replace("\r\n", "\n") for part in (done.stdout, done.stderr))
    if done.returncode:
        lines = [line for line in (err or out).splitlines() if line.strip()]
        raise SealedError((lines[0] if lines else f"{Path(args[0]).stem} failed.")[:300])
    return out


def find_virtualbox() -> str | None:
    folder = os.environ.get("VBOX_MSI_INSTALL_PATH") or os.environ.get("VBOX_INSTALL_PATH") or r"C:\Program Files\Oracle\VirtualBox"
    path = Path(folder) / "VBoxManage.exe"
    return str(path) if path.is_file() else shutil.which("VBoxManage")


def find_ssh(name: str = "ssh") -> str | None:
    path = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / f"{name}.exe"
    return str(path) if path.is_file() else shutil.which(name)


class VirtualBox:
    """The few VirtualBox steps needed, always on one machine id."""

    def __init__(self, program: str) -> None:
        self.program = program

    def _do(self, *args: str, timeout: float = 120) -> str:
        return run([self.program, *args], timeout=timeout)

    def host_only(self) -> tuple[str, str]:
        """(adapter name, this computer's address on it) of the first host-only network."""
        for block in re.split(r"\r?\n\r?\n", self._do("list", "hostonlyifs")):
            fields = dict(re.findall(r"^(\w+):\s*(.*?)\s*$", block, re.M))
            if fields.get("Name") and fields.get("NetworkMask") == "255.255.255.0":
                return fields["Name"], fields["IPAddress"]
        raise SealedError("VirtualBox has no host-only network. Open VirtualBox > Tools > Network and create one.")

    def names(self) -> dict[str, str]:
        return {vm_id: name for name, vm_id in re.findall(r'^"(.*)" \{([0-9a-f-]{36})\}', self._do("list", "vms"), re.M)}

    def running(self, vm_id: str) -> bool:
        return vm_id in self._do("list", "runningvms")

    def create(self, folder: Path, raw: Path, seed: Path, adapter: str) -> str:
        disk = folder / "disk.vdi"
        self._do("convertfromraw", str(raw), str(disk), "--format", "VDI", timeout=900)
        self._do("modifymedium", "disk", str(disk), "--resize", "10240", timeout=300)
        made = self._do("createvm", "--name", NAME, "--ostype", "Debian_64", "--basefolder", str(folder), "--register")
        vm_id = re.search(r"UUID:\s*([0-9a-f-]{36})", made)
        if not vm_id:
            raise SealedError("VirtualBox didn't say which machine it made.")
        self._do("modifyvm", vm_id[1], "--memory", "4096", "--cpus", "2", "--vram", "64", "--graphicscontroller", "vmsvga", "--rtcuseutc", "on",
                 "--clipboard-mode", "disabled", "--drag-and-drop", "disabled", "--audio-enabled", "off", "--usb-ohci", "off", "--usb-ehci", "off", "--usb-xhci", "off",
                 "--nic1", "hostonly", "--hostonlyadapter1", adapter, "--mac-address1", MAC, "--nic-promisc1", "deny",
                 "--nic2", "none", "--nic3", "none", "--nic4", "none", "--boot1", "disk", "--boot2", "none")
        self._do("storagectl", vm_id[1], "--name", "SATA", "--add", "sata", "--portcount", "2")
        self._do("storageattach", vm_id[1], "--storagectl", "SATA", "--port", "0", "--device", "0", "--type", "hdd", "--medium", str(disk))
        self._do("storageattach", vm_id[1], "--storagectl", "SATA", "--port", "1", "--device", "0", "--type", "dvddrive", "--medium", str(seed))
        return vm_id[1]

    def detach_seed(self, vm_id: str) -> None:
        self._do("storageattach", vm_id, "--storagectl", "SATA", "--port", "1", "--device", "0", "--type", "dvddrive", "--medium", "emptydrive")

    def start(self, vm_id: str, *, window: bool) -> None:
        self._do("startvm", vm_id, "--type", "gui" if window else "headless", timeout=180)

    def stop(self, vm_id: str) -> None:
        """Pull the plug. Fine here: a visit is thrown away anyway."""
        if self.running(vm_id):
            try:
                self._do("controlvm", vm_id, "poweroff")
            except SealedError:
                if self.running(vm_id):
                    raise
            self.wait_off(vm_id, 30)

    def wait_off(self, vm_id: str, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not self.running(vm_id):
                time.sleep(2)  # VirtualBox lets go of the machine a moment later
                return True
            time.sleep(1)
        return False

    def snapshot(self, vm_id: str) -> None:
        self._do("snapshot", vm_id, "take", SNAPSHOT, timeout=300)

    def drop_snapshot(self, vm_id: str) -> None:
        self._do("snapshot", vm_id, "delete", SNAPSHOT, timeout=900)

    def restore(self, vm_id: str) -> None:
        self._do("snapshot", vm_id, "restore", SNAPSHOT, timeout=300)

    def delete(self, vm_id: str) -> None:
        self.stop(vm_id)
        self._do("unregistervm", vm_id, "--delete", timeout=300)


class Link:
    """The encrypted link into the machine: commands go in, and its web traffic comes out to
    the app's proxy. The machine's identity is made here, so nothing else can answer for it."""

    def __init__(self, folder: Path, address: str, port: int = 22) -> None:
        self.folder, self.address, self.port = folder, address, port
        self.tunnel: subprocess.Popen[bytes] | None = None

    def make_keys(self) -> None:
        program = find_ssh("ssh-keygen")
        if not program:
            raise SealedError("Windows' OpenSSH client is missing. Add it in Settings > Optional features.")
        for name in ("key", "machine"):
            for path in (self.folder / name, self.folder / f"{name}.pub"):
                path.unlink(missing_ok=True)
            run([program, "-q", "-t", "ed25519", "-N", "", "-C", "sealed-browser", "-f", str(self.folder / name)])
        known = self.address if self.port == 22 else f"[{self.address}]:{self.port}"
        machine = " ".join((self.folder / "machine.pub").read_text().split()[:2])
        atomic_write_bytes(self.folder / "known_hosts", f"{known} {machine}\n".encode())

    def _args(self) -> list[str]:
        program = find_ssh()
        if not program:
            raise SealedError("Windows' OpenSSH client is missing. Add it in Settings > Optional features.")
        known = (self.folder / "known_hosts").as_posix()
        return [program, "-F", "none", "-i", str(self.folder / "key"), "-p", str(self.port), "-l", "keeper",
                *(part for option in ("IdentitiesOnly=yes", f'UserKnownHostsFile="{known}"', "GlobalKnownHostsFile=none", "StrictHostKeyChecking=yes", "BatchMode=yes", "ForwardAgent=no",
                                      "ConnectTimeout=5", "ServerAliveInterval=15", "ServerAliveCountMax=3", "ExitOnForwardFailure=yes") for part in ("-o", option))]

    def do(self, command: str, text: str = "", timeout: float = 60) -> str:
        return run([*self._args(), self.address, command], text=text, timeout=timeout)

    def wait(self, seconds: float, stopped: Callable[[], bool]) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if stopped():
                raise SealedError("Stopped.")
            try:
                self.do("true", timeout=15)
                return
            except SealedError:
                time.sleep(2)
        raise SealedError("The sealed browser didn't start in time.")

    def open_tunnel(self, proxy_port: int) -> None:
        self.close_tunnel()
        self.tunnel = subprocess.Popen([*self._args(), "-N", "-R", f"127.0.0.1:3128:127.0.0.1:{proxy_port}", self.address],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        for _ in range(40):
            if self.tunnel.poll() is not None:
                break
            try:
                self.do("ss -Hltn sport = :3128 | grep -q 3128", timeout=15)
                return
            except SealedError:
                time.sleep(0.5)
        self.close_tunnel()
        raise SealedError("The link to the sealed browser failed.")

    def tunnel_up(self) -> bool:
        return self.tunnel is not None and self.tunnel.poll() is None

    def close_tunnel(self) -> None:
        tunnel, self.tunnel = self.tunnel, None
        if tunnel and tunnel.poll() is None:
            tunnel.kill()
            tunnel.wait(10)


def seed_files(public_key: str, machine_key: str, machine_public: str, address: str) -> dict[str, str]:
    """First-start instructions (cloud-init). JSON is valid YAML, so nothing needs quoting."""
    mac = ":".join(re.findall("..", MAC)).lower()
    user = {
        "ssh_pwauth": False, "disable_root": True, "ssh_deletekeys": True, "package_update": False,
        "ssh_keys": {"ed25519_private": machine_key, "ed25519_public": machine_public},
        "users": [{"name": "keeper", "shell": "/bin/bash", "lock_passwd": True, "sudo": "ALL=(ALL) NOPASSWD:ALL", "ssh_authorized_keys": [public_key]}],
    }
    return {
        "user-data": "#cloud-config\n" + json.dumps(user),
        "meta-data": json.dumps({"instance-id": "sealed-browser", "local-hostname": "sealed"}),
        # No gateway and no name server: this network card reaches only this computer.
        "network-config": json.dumps({"version": 2, "ethernets": {"lan": {"match": {"macaddress": mac}, "addresses": [f"{address}/24"], "link-local": []}}}),
    }


def viso(files: dict[str, Path]) -> str:
    """VirtualBox builds the small first-start disc itself from this list."""
    lines = ["--iprt-iso-maker-file-marker-bourne-sh 5a6d0100-5ea1-4ed0-b405-0800275a6d01", "--volume-id=cidata"]
    for name, path in files.items():
        place = path.as_posix()
        if "'" in place:
            raise SealedError("The app's data folder has a ' in its path, which VirtualBox can't use here.")
        lines.append(f"'/{name}={place}'")
    return "\n".join(lines) + "\n"


def download_image(folder: Path, say: Callable[[str], None], stopped: Callable[[], bool]) -> Path:
    """Debian's own cloud image, checked against Debian's published checksum."""
    def fetch(name: str) -> Any:
        return urllib.request.urlopen(urllib.request.Request(IMAGE_URL + name, headers={"User-Agent": "Mozilla/5.0"}), timeout=30)

    try:
        with fetch("SHA512SUMS") as answer:
            sums = answer.read(1_000_000).decode("ascii", "replace")
        wanted = re.search(rf"^([0-9a-f]{{128}})\s+{re.escape(IMAGE_NAME)}$", sums, re.M)
        if not wanted:
            raise SealedError("Debian's checksum list doesn't name the image. Try again later.")
        digest, done, path = hashlib.sha512(), 0, folder / IMAGE_NAME
        with fetch(IMAGE_NAME) as answer, path.open("wb") as stream:
            total = int(answer.headers.get("Content-Length") or 0)
            while block := answer.read(1024 * 1024):
                if stopped():
                    raise SealedError("Stopped.")
                stream.write(block)
                digest.update(block)
                done += len(block)
                say(f"Downloading Debian ({done // 2**20} of {total // 2**20} MB)")
    except OSError:
        raise SealedError("The Debian download failed. Check the internet connection and try again.") from None
    if digest.hexdigest() != wanted[1]:
        path.unlink(missing_ok=True)
        raise SealedError("The Debian download didn't match its checksum, so it was thrown away.")
    return path


def unpack_image(archive: Path, folder: Path) -> Path:
    raw = folder / "disk.raw"
    with tarfile.open(archive, "r:xz") as bundle:
        member = next((item for item in bundle if item.isfile() and item.name.endswith(".raw")), None)
        source = bundle.extractfile(member) if member else None
        if source is None:
            raise SealedError("The Debian image looks different than expected.")
        with raw.open("wb") as target:
            shutil.copyfileobj(source, target, 4 * 1024 * 1024)
    return raw


class SealedBrowser:
    """The machine from the app's point of view: set up once, then open, close, update, remove."""

    def __init__(self, home: Path, settings: Callable[[], dict[str, Any]], locked: Callable[[], bool], record: Callable[..., None],
                 *, machine: Any = None, vpn: Callable[[], str] | None = None, link: Callable[[Path, str], Any] = Link) -> None:
        self.folder = home / "sealed-browser"
        self._settings, self._locked, self._record = settings, locked, record
        self._machine = machine
        self._link_maker = link
        self._link: Any = None
        self.vpn = vpn or Vpn(lambda: str(settings().get("sealed_vpn") or "")).address
        self.proxy = SealedProxy(self._way_out)
        self._work = threading.Lock()  # one change at a time
        self._stop = threading.Event()
        self._now = {"doing": "", "step": "", "error": ""}

    # ---- what it is ------------------------------------------------------------------
    def _state(self) -> dict[str, Any]:
        try:
            data = json.loads((self.folder / "state.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, **changes: Any) -> None:
        atomic_write_json(self.folder / "state.json", {**self._state(), **changes})

    def ready(self) -> bool:
        return bool(self._state().get("ready"))

    def is_open(self) -> bool:
        return self._link is not None and self._link.tunnel_up()

    def problem(self) -> str:
        if self._machine is None and not find_virtualbox():
            return "VirtualBox isn't installed on this computer."
        if self._link_maker is Link and not find_ssh():
            return "Windows' OpenSSH client is missing. Add it in Settings > Optional features."
        return ""

    def status(self) -> dict[str, Any]:
        state = self._state()
        return {"ready": self.ready(), "open": self.is_open(), "updated_at": state.get("updated_at", ""), "problem": self.problem(), "vpn": str(self._settings().get("sealed_vpn") or ""), **self._now}

    def machine(self) -> Any:
        if self._machine is None:
            program = find_virtualbox()
            if not program:
                raise SealedError("VirtualBox isn't installed on this computer.")
            self._machine = VirtualBox(program)
        return self._machine

    def _vm_id(self) -> str:
        """Our machine's id, only if VirtualBox still knows it by our name."""
        vm_id = str(self._state().get("vm_id") or "")
        if not vm_id or self.machine().names().get(vm_id) != NAME:
            raise SealedError("The sealed browser isn't set up.")
        return vm_id

    def _way_out(self) -> str:
        if self._locked():
            raise NetError("The app is locked, so the sealed browser has no internet.")
        return self.vpn()

    def _check(self) -> None:
        if self._locked():
            raise SealedError("The app is locked.")
        if self._stop.is_set():
            raise SealedError("Stopped.")

    def _say(self, step: str) -> None:
        self._now["step"] = step

    # ---- long steps, in the background -----------------------------------------------
    def begin(self, doing: str) -> None:
        """Start "setup", "update" or "remove". status() says how it goes."""
        steps = {"setup": self._set_up, "update": self._update, "remove": self._remove}
        if self._locked():
            raise SealedError("The app is locked.")
        if not self._work.acquire(blocking=False):
            raise SealedError("The sealed browser is busy. Wait for the current step to finish.")
        self._stop.clear()
        self._now = {"doing": doing, "step": "Starting", "error": ""}

        def work() -> None:
            error = ""
            try:
                steps[doing]()
            except (SealedError, NetError) as problem:
                error = str(problem)
            except Exception as problem:  # noqa: BLE001  - a background step must always end cleanly
                error = f"Something went wrong ({problem.__class__.__name__})."
            finally:
                self._now = {"doing": "", "step": "", "error": error}
                self._work.release()
                self._record("sealed_browser", action=doing, ok=not error)

        threading.Thread(target=work, name="sealed-browser", daemon=True).start()

    def cancel(self) -> None:
        self._stop.set()

    def _set_up(self) -> None:
        if self.ready():
            raise SealedError("It is already set up. Use Update, or remove it first.")
        machine = self.machine()
        self.vpn()  # needed for the packages; better said now than after the download
        adapter, host = machine.host_only()
        address = str(ipaddress.ip_network(f"{host}/24", strict=False)[GUEST_HOST_NUMBER])
        if self._half_made(machine, address):
            # Debian is already in place: only the part inside is left, so nothing is downloaded
            # twice. One try; if that fails too, the next set-up starts from nothing.
            self._save(resumed=True)
            self._finish_set_up(machine, str(self._state()["vm_id"]), self._link_maker(self.folder, address))
            return
        self._clear_leftovers(machine)
        self.folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.folder).free < FREE_GB * 2**30:
            raise SealedError(f"This needs {FREE_GB} GB of free disk space.")
        link = self._link_maker(self.folder, address)
        link.make_keys()
        files = {}
        for name, text in seed_files((self.folder / "key.pub").read_text().strip(), (self.folder / "machine").read_text(), (self.folder / "machine.pub").read_text().strip(), address).items():
            files[name] = self.folder / name
            atomic_write_bytes(files[name], text.encode())
        seed = self.folder / "seed.viso"
        atomic_write_bytes(seed, viso(files).encode())
        archive = download_image(self.folder, self._say, self._stop.is_set)
        self._say("Unpacking Debian")
        raw = unpack_image(archive, self.folder)
        archive.unlink()
        self._check()
        self._say("Making the machine")
        vm_id = machine.create(self.folder, raw, seed, adapter)
        self._save(vm_id=vm_id, address=address, ready=False)
        raw.unlink()
        self._finish_set_up(machine, vm_id, link)

    def _half_made(self, machine: Any, address: str) -> bool:
        """Did an earlier set-up get as far as our own machine and stop inside it?"""
        state = self._state()
        return (not state.get("resumed") and state.get("address") == address and machine.names().get(str(state.get("vm_id") or "")) == NAME
                and all((self.folder / name).is_file() for name in ("key", "known_hosts", *SEED_NAMES, "seed.viso")))

    def _finish_set_up(self, machine: Any, vm_id: str, link: Any) -> None:
        self._inside(machine, vm_id, link, SETUP.read_text(encoding="utf-8").replace("\r\n", "\n"), first=True)
        machine.detach_seed(vm_id)
        for name in (*SEED_NAMES, "seed.viso", "machine", "setup.log"):
            (self.folder / name).unlink(missing_ok=True)
        machine.snapshot(vm_id)
        self._save(ready=True, updated_at=_now())

    def _update(self) -> None:
        """Newer browser and system, on the clean machine only: never one that has been browsing."""
        machine, vm_id = self.machine(), self._vm_id()
        self._shut(machine, vm_id)
        self.vpn()
        script = "set -e\nexport DEBIAN_FRONTEND=noninteractive\necho 'step: packages'\napt-get -q update\napt-get -q -y -o Dpkg::Options::=--force-confold full-upgrade\napt-get -q -y autoremove\napt-get -q clean\nsync\necho 'step: done'\n"
        self._inside(machine, vm_id, self._link_maker(self.folder, str(self._state()["address"])), script)
        machine.drop_snapshot(vm_id)
        machine.snapshot(vm_id)
        self._save(updated_at=_now())

    def _inside(self, machine: Any, vm_id: str, link: Any, script: str, first: bool = False) -> None:
        """Start without a window, run a script as root with only Debian's package servers
        reachable, and shut down properly."""
        self.proxy.only = PACKAGE_HOSTS
        try:
            machine.start(vm_id, window=False)
            self._say("Starting the machine")
            link.wait(600, self._stop.is_set)
            if first:
                link.do("cloud-init status --wait >/dev/null || true", timeout=600)
            link.do(f"sudo date -u -s @{int(time.time())} >/dev/null")
            link.open_tunnel(self.proxy.start())
            self._say("Installing the browser and updates (this takes a while)")
            told = link.do("sudo sh -c 'cat > /root/step.sh && bash /root/step.sh </dev/null 2>&1; rm -f /root/step.sh'", text=script, timeout=3 * 3600)
            if not told.rstrip().endswith("step: done"):
                atomic_write_bytes(self.folder / "setup.log", told[-200_000:].encode())
                raise SealedError("Installing inside the machine failed. Details are in setup.log in the sealed-browser folder.")
            self._check()
            self._say("Finishing")
            try:
                link.do("sudo systemctl poweroff", timeout=30)
            except SealedError:
                pass  # the link drops as it shuts down
            if not machine.wait_off(vm_id, 180):
                raise SealedError("The machine didn't shut down.")
        finally:
            link.close_tunnel()
            self.proxy.stop()
            self.proxy.only = None
            machine.stop(vm_id)

    def _clear_leftovers(self, machine: Any) -> None:
        """A set-up that failed halfway: remove our own machine and files, nothing else."""
        vm_id = str(self._state().get("vm_id") or "")
        if vm_id and machine.names().get(vm_id) == NAME:
            machine.delete(vm_id)
        if self.folder.is_dir():
            shutil.rmtree(self.folder)

    def _remove(self) -> None:
        self._end_link()
        self._clear_leftovers(self.machine())

    # ---- browsing ----------------------------------------------------------------------
    def open(self, url: str) -> None:
        """Show this web address in the sealed browser, starting it clean if it is closed."""
        if not re.fullmatch(r"https?://[!-~]{1,2000}", url):
            raise SealedError("That isn't a web address the sealed browser can open.")
        if not self._work.acquire(blocking=False):
            raise SealedError("The sealed browser is busy. Wait for the current step to finish.")
        try:
            self._stop.clear()
            self._check()
            machine, vm_id = self.machine(), self._vm_id()
            if not self.ready():
                raise SealedError("The sealed browser isn't set up.")
            self.vpn()
            if not (self.is_open() and machine.running(vm_id)):
                self._start(machine, vm_id)
            self._check()
            self._page_step({"do": "open", "url": url})
        finally:
            self._now = {**self._now, "doing": "", "step": ""}
            self._work.release()

    def page(self, job: dict[str, Any]) -> dict[str, Any]:
        """One step on the page that shows (see sealed_page.py): read, press, type, keys,
        scroll or tab. The answer is what a website says: untrusted."""
        if not self.is_open():
            raise SealedError("The sealed browser isn't open.")
        if not self._work.acquire(blocking=False):
            raise SealedError("The sealed browser is busy. Wait for the current step to finish.")
        try:
            self._check()
            return self._page_step(job)
        finally:
            self._work.release()

    def _page_step(self, job: dict[str, Any]) -> dict[str, Any]:
        code = PAGE.read_text(encoding="utf-8").replace("\r\n", "\n") + f"\nprint(json.dumps(step(json.loads({json.dumps(job)!r}))))\n"
        told = self._link.do(f"sudo -u web timeout 90 python3 -I - | head -c {PAGE_BYTES}", text=code, timeout=100)
        try:
            answer = json.loads(told)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            answer = {"error": "silent"}
        if "error" in answer:
            raise SealedError(sealed_page.PROBLEMS.get(str(answer["error"]), sealed_page.PROBLEMS["silent"]))
        return answer

    def _start(self, machine: Any, vm_id: str) -> None:
        self._now = {"doing": "open", "step": "Starting the sealed browser", "error": ""}
        self._shut(machine, vm_id)
        link = self._link_maker(self.folder, str(self._state()["address"]))
        machine.start(vm_id, window=True)
        try:
            link.wait(300, self._stop.is_set)
            link.do(f"sudo date -u -s @{int(time.time())} >/dev/null")
            link.open_tunnel(self.proxy.start())
        except Exception:
            link.close_tunnel()
            self.proxy.stop()
            machine.stop(vm_id)
            raise
        self._link = link

    def _end_link(self) -> None:
        link, self._link = self._link, None
        if link:
            link.close_tunnel()
        self.proxy.stop()

    def _shut(self, machine: Any, vm_id: str) -> None:
        self._end_link()
        machine.stop(vm_id)
        machine.restore(vm_id)

    def close(self) -> None:
        """Turn it off and go back to clean."""
        self._stop.set()
        if not self._work.acquire(timeout=60):
            raise SealedError("The sealed browser is busy. Wait for the current step to finish.")
        try:
            self._shut(self.machine(), self._vm_id())
        finally:
            self._work.release()

    def app_closing(self) -> None:
        """No link means no internet for it, so the machine is turned off with the app."""
        self._stop.set()
        was_open = self._link is not None
        self._end_link()
        if was_open:
            try:
                self.machine().stop(self._vm_id())
            except SealedError:
                pass

    def old(self) -> bool:
        try:
            return datetime.now(timezone.utc) - datetime.fromisoformat(self._state()["updated_at"]) > timedelta(days=UPDATE_DAYS)
        except (KeyError, ValueError, TypeError):
            return True
