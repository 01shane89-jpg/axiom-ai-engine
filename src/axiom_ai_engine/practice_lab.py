"""Harbor Bakery: a made-up shop website with planted weaknesses, for the security course.

    python practice_lab.py --level 1                 practise as often as you like
    python practice_lab.py --level 1 --test K7QF2M9X a hands-on test, with the number Sam gave you
    python practice_lab.py --level 1 --fixed         the same shop repaired, to try a retest

It needs nothing but Python and can be copied to any computer as this one file. It is safe to
run beside real work because the weaknesses are only as deep as the shop itself:

- only this computer can reach it (it listens on 127.0.0.1 and refuses other host names);
- its files, commands and "internal" servers are a small made-up set held in memory, so a
  weakness that would open a real disk, shell or network opens only those;
- the database is in memory and can only be read; nobody and nothing in it is real.

Each weakness gives up a code when it is used. The codes, and where some weaknesses are, come
from the test number, so a code from someone else's test doesn't fit. The lab checks nothing
itself: courses.py works the same codes out and compares. Anyone who reads this file could work
them out too, which is why a person also reads the learner's report before a certificate.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import json
import re
import socketserver
import sqlite3
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

WEB_PORT, COUNTER_PORT = 8088, 8089
PRACTICE = "PRACTICE"
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
# What there is to find at each level: key -> what the learner is asked for.
FINDS = {
    1: {"counter": "The code the shop's second open port gives anyone who connects",
        "leftover": "The code in a file the shop left where visitors can read it",
        "weak-password": "The code on the staff page, behind a password that is easy to guess",
        "receipts": "The code on another customer's receipt"},
    2: {"database": "The code hidden in the shop's database, reached through the search box",
        "message": "The code from the manager's screen, reached through a message to the shop",
        "role": "The code on the manager page, reached as an ordinary customer",
        "download": "The code in a file outside the menu folder, reached through the download page",
        "stock-check": "The code in a file on the server, reached through the supplier check"},
    3: {"source": "The code in the site's old source code",
        "token": "The code on the manager page, reached with a sign-in token you made yourself",
        "internal": "The code on the stock server that only the shop's own server can reach",
        "deploy": "The code from the release server, reached with what the stock server gave away"},
}
PASSWORDS = ["bakery123", "harbor2024", "croissant1", "sourdough", "welcome1", "password1", "bread2025", "letmein"]
SECRETS = ["flour", "rolling-pin", "oven", "baguette", "cinnamon", "yeast", "butter", "brioche"]
FOLDERS = ["old", "backup", "archive", "temp", "copy", "drafts"]


def code_for(number: str, find: str) -> str:
    """The code a find gives in the test with this number, such as "7QKX-M2PA"."""
    digest = hmac.new(number.strip().upper().encode(), f"code:{find}".encode(), hashlib.sha256).digest()
    letters = "".join(ALPHABET[byte % len(ALPHABET)] for byte in digest[:8])
    return f"{letters[:4]}-{letters[4:]}"


def pick(number: str, what: str, count: int) -> int:
    digest = hmac.new(number.strip().upper().encode(), f"pick:{what}".encode(), hashlib.sha256).digest()
    return int.from_bytes(digest[:4], "big") % count


def sign_token(role: str, name: str, secret: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"name": name, "role": role}).encode()).decode().rstrip("=")
    return f"{body}.{hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()}"


def read_token(token: str, secret: str) -> dict[str, Any] | None:
    body, _, seal = token.partition(".")
    if not hmac.compare_digest(seal.encode(), hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest().encode()):
        return None
    try:
        found = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


STYLE = "body{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;color:#2b2118;background:#fffaf2}nav a{margin-right:1rem}code,pre{background:#f3e6d3;padding:.1rem .3rem;overflow-wrap:anywhere}input,textarea{font:inherit;padding:.3rem}footer{margin-top:3rem;color:#7a6650;font-size:.85rem}"


class Shop:
    """One running copy of the shop. respond() is the whole site, so it can be tested without a port."""

    def __init__(self, level: int, number: str = PRACTICE, fixed: bool = False) -> None:
        if level not in FINDS:
            raise ValueError("The level is 1, 2 or 3.")
        self.level, self.number, self.fixed = level, number.strip().upper(), fixed
        self.code = {find: code_for(self.number, find) for find in FINDS[level]}
        self.password = PASSWORDS[pick(self.number, "password", len(PASSWORDS))]
        self.secret = SECRETS[pick(self.number, "secret", len(SECRETS))]
        self.folder = FOLDERS[pick(self.number, "folder", len(FOLDERS))]
        self.mine = 1040 + pick(self.number, "receipt", 40)  # the learner's own receipt
        self.theirs = self.mine - 3 - pick(self.number, "other", 9)
        self.key = "HB-" + code_for(self.number, "deploy key")
        self.log: deque[str] = deque(maxlen=200)
        self.failed = 0
        self._lock = threading.Lock()
        self.files = {
            "/shop/menu/spring.txt": "Spring menu\nLemon tart 4.50\nRhubarb bun 3.20\n",
            "/shop/menu/bread.txt": "Bread\nSourdough 6.00\nRye 5.50\n",
            "/shop/settings.txt": f"shop=Harbor Bakery\nowner=Mina\ncode={self.code.get('download', '')}\n",
            "/shop/stock/supplier-notes.txt": f"Flour comes on Tuesdays.\ncode={self.code.get('stock-check', '')}\n",
        }
        if level == 2:
            self._database()

    def _database(self) -> None:
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.executescript("CREATE TABLE products(name TEXT, price TEXT, hidden INTEGER); CREATE TABLE staff_notes(author TEXT, note TEXT);")
        self.db.executemany("INSERT INTO products VALUES(?,?,?)", [("Sourdough", "6.00", 0), ("Lemon tart", "4.50", 0), ("Rhubarb bun", "3.20", 0), ("Winter box (not on sale yet)", "18.00", 1)])
        self.db.executemany("INSERT INTO staff_notes VALUES(?,?)", [("Mina", "Order more boxes."), ("Mina", f"code={self.code['database']}")])
        self.db.commit()
        allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
        # Whatever is typed into the search box, the database can only be read.
        self.db.set_authorizer(lambda action, *_rest: sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY)

    # ---- the site ---------------------------------------------------------------------
    def respond(self, method: str, target: str, form: dict[str, str] | None = None, cookies: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
        """(status, headers, page) for one request."""
        try:
            parts = urlsplit(target)
        except ValueError:
            return 400, {}, "That isn't an address.\n"
        asked = {key: values[-1] for key, values in parse_qs(parts.query, keep_blank_values=True).items()}
        with self._lock:
            page = getattr(self, f"_level{self.level}")(method, unquote(parts.path), asked, form or {}, cookies or {})
            status, headers, body = page if isinstance(page, tuple) else (200, {}, page) if page is not None else (404, {}, self._page("Not found", "<p>There is no such page.</p>"))
            self.log.append(f"{method} {target[:200]} {status}")
        return status, {"Content-Type": "text/plain; charset=utf-8" if not body.startswith("<!doctype") else "text/html; charset=utf-8", **headers}, body

    def _page(self, title: str, body: str) -> str:
        links = {1: [("/", "Shop"), ("/receipt?id=%d" % self.mine, "Your receipt"), ("/staff", "Staff")],
                 2: [("/", "Shop"), ("/search", "Search"), ("/message", "Write to us"), ("/account", "Your account"), ("/download?file=spring.txt", "Menu"), ("/supplier", "Supplier check")],
                 3: [("/", "Shop"), ("/account", "Your account"), ("/manager", "Manager"), ("/log", "Server log")]}[self.level]
        bar = "".join(f'<a href="{html.escape(where)}">{name}</a>' for where, name in links)
        mode = "Practice" if self.number == PRACTICE else f"Test {self.number}"
        return (f"<!doctype html><html lang=en><meta charset=utf-8><title>{html.escape(title)} - Harbor Bakery</title><style>{STYLE}</style>"
                f"<nav>{bar}</nav><h1>{html.escape(title)}</h1>{body}"
                f"<footer>Made-up shop for the Axiom security course. Level {self.level}. {mode}.{' Repaired copy.' if self.fixed else ''} Only this computer can see it.</footer></html>")

    def _found(self, find: str) -> str:
        return f"<p>Code: <code>{self.code[find]}</code></p>"

    # Level 1: things left open, a guessable password, and a receipt number that isn't checked.
    def _level1(self, method: str, path: str, asked: dict[str, str], form: dict[str, str], cookies: dict[str, str]) -> Any:
        if path == "/":
            return self._page("Harbor Bakery", "<p>Fresh bread from six in the morning.</p><p>You are signed in as Sam Visitor.</p>")
        if path == "/robots.txt":
            return "User-agent: *\n" + ("Disallow: /staff\n" if self.fixed else f"Disallow: /staff\nDisallow: /{self.folder}/\n")
        if path.rstrip("/") == f"/{self.folder}" and not self.fixed:
            return self._page("Files", f'<ul><li><a href="/{self.folder}/notes.txt">notes.txt</a></li></ul>')
        if path == f"/{self.folder}/notes.txt" and not self.fixed:
            return f"Notes before the new site went up.\n- Staff user name is still: mina\n- Change her password, it is one of the easy ones.\ncode={self.code['leftover']}\n"
        if path == "/receipt":
            number = asked.get("id", "")
            if number == str(self.mine):
                return self._page(f"Receipt {number}", "<p>Sam Visitor. One sourdough, 6.00.</p>")
            if number == str(self.theirs):
                if self.fixed:
                    return 403, {}, self._page("Not yours", "<p>That receipt belongs to someone else.</p>")
                return self._page(f"Receipt {number}", f"<p>Theo Marsh. Birthday cake, 42.00. Collect at noon.</p>{self._found('receipts')}")
            return 404, {}, self._page("No receipt", "<p>There is no receipt with that number.</p>")
        if path == "/staff":
            wrong = ""
            if method == "POST":
                if self.fixed and self.failed >= 5:
                    return 429, {}, self._page("Staff", "<p>Too many wrong passwords. Wait 15 minutes.</p>")
                right = "a long password nobody guesses, " + self.key if self.fixed else self.password
                if form.get("user", "").lower() == "mina" and form.get("password") == right:
                    return self._page("Staff", f"<p>Good morning, Mina.</p>{self._found('weak-password')}")
                self.failed += 1
                wrong = "<p>Wrong user name or password.</p>"
            return self._page("Staff", f'{wrong}<form method=post action=/staff><p><label>User name <input name=user></label></p><p><label>Password <input name=password type=password></label></p><button>Sign in</button></form>')
        if path == "/passwords.txt":
            return "Common passwords for this lesson:\n" + "\n".join(PASSWORDS) + "\n"
        return None

    # Level 2: what visitors type is trusted by the database, the page, the disk and the command line.
    def _level2(self, method: str, path: str, asked: dict[str, str], form: dict[str, str], cookies: dict[str, str]) -> Any:
        if path == "/":
            return 200, {} if "role" in cookies else {"Set-Cookie": "role=customer; Path=/; SameSite=Strict"}, self._page("Harbor Bakery", "<p>You are signed in as a customer.</p>")
        if path == "/search":
            words, rows, problem = asked.get("q", ""), [], ""
            if words:
                try:
                    if self.fixed:
                        rows = self.db.execute("SELECT name, price FROM products WHERE hidden = 0 AND name LIKE ?", (f"%{words}%",)).fetchmany(50)
                    else:
                        rows = self.db.execute(f"SELECT name, price FROM products WHERE hidden = 0 AND name LIKE '%{words}%'").fetchmany(50)
                except (sqlite3.Error, sqlite3.Warning, ValueError) as error:
                    problem = f"<p>Database error: {html.escape(str(error))}</p>"
            found = "".join(f"<li>{html.escape(str(name))}: {html.escape(str(price))}</li>" for name, price in rows)
            return self._page("Search", f'<form action=/search><input name=q value="{html.escape(words)}"> <button>Search</button></form>{problem}<ul>{found}</ul>')
        if path == "/message":
            shown = ""
            if method == "POST":
                text = form.get("text", "")[:2000]
                if self.fixed:
                    shown = f"<h2>Your message</h2><div>{html.escape(text)}</div><p>The manager read your message.</p>"
                else:
                    shown = f"<h2>Your message</h2><div>{text}</div><p>The manager opened your message.</p>"
                    # The lab plays the manager: a script in the message would have run on her screen.
                    if re.search(r"<\s*script\b|<[^>]+\son[a-z]+\s*=", text, re.IGNORECASE):
                        shown += f"<p>Your script ran on the manager's screen and could read what she sees.</p>{self._found('message')}"
            return self._page("Write to us", f"<form method=post action=/message><p><textarea name=text rows=4 cols=50></textarea></p><button>Send</button></form>{shown}")
        if path == "/account":
            return self._page("Your account", f"<p>Your role: <strong>{html.escape(cookies.get('role', 'customer') if not self.fixed else 'customer')}</strong></p><p>Managers also have <a href=/manager>their own page</a>.</p>")
        if path == "/manager":
            if cookies.get("role") == "manager" and not self.fixed:
                return self._page("Manager", f"<p>Wages are paid on the 28th.</p>{self._found('role')}")
            return 403, {}, self._page("Managers only", "<p>Your role is customer.</p>")
        if path == "/download":
            name = asked.get("file", "")
            place = self._resolve("/shop/menu/" + name)
            if place not in self.files or (self.fixed and not place.startswith("/shop/menu/")):
                return 404, {}, f"Can't find {place}\n" if not self.fixed else "There is no such menu.\n"
            return self.files[place]
        if path == "/supplier":
            host, result = asked.get("host", ""), ""
            if host:
                if self.fixed and not re.fullmatch(r"[a-z0-9.-]{1,60}", host):
                    result = "<p>That isn't a server name.</p>"
                else:
                    result = f"<pre>{html.escape(self._command(host))}</pre>"
            return self._page("Supplier check", f'<p>Checks whether a supplier\'s server answers. The shop runs <code>ping</code> with what you type.</p><form action=/supplier><input name=host value="{html.escape(host or "flour.example")}"> <button>Check</button></form>{result}')
        return None

    @staticmethod
    def _resolve(place: str) -> str:
        """Where a path with ".." in it really leads, in the made-up set of files."""
        kept: list[str] = []
        for part in place.split("/"):
            if part == "..":
                kept = kept[:-1]
            elif part not in ("", "."):
                kept.append(part)
        return "/" + "/".join(kept)

    def _command(self, typed: str) -> str:
        """A pretend command line that knows four commands. Nothing is ever run on the computer."""
        out = []
        for index, command in enumerate(re.split(r";|&&|\|\|?|\n", typed)):
            words = command.split()
            if index == 0:
                out.append(f"PING {words[0] if words else ''}: 1 packet sent, 1 received")
            elif not words:
                continue
            elif words[0] == "whoami":
                out.append("shop")
            elif words[0] == "pwd":
                out.append("/shop")
            elif words[0] == "ls":
                place = self._resolve(words[-1] if len(words) > 1 and words[-1].startswith("/") else "/shop/" + (words[-1] if len(words) > 1 and not words[-1].startswith("-") else ""))
                inside = sorted({name[len(place.rstrip("/")) + 1 :].split("/")[0] for name in self.files if name.startswith(place.rstrip("/") + "/")})
                out.append("\n".join(inside) or f"ls: {place}: no such folder")
            elif words[0] == "cat" and len(words) > 1:
                place = self._resolve(words[1] if words[1].startswith("/") else "/shop/" + words[1])
                out.append(self.files.get(place, f"cat: {place}: no such file"))
            else:
                out.append(f"{words[0]}: command not found (this pretend server knows whoami, pwd, ls and cat)")
        return "\n".join(out)

    # Level 3: each small weakness hands over what the next one needs.
    def _level3(self, method: str, path: str, asked: dict[str, str], form: dict[str, str], cookies: dict[str, str]) -> Any:
        secret = self.secret if not self.fixed else self.secret + self.key
        who = read_token(cookies.get("session", ""), secret) or {}
        if path == "/":
            headers = {} if who else {"Set-Cookie": f"session={sign_token('customer', 'Sam Visitor', secret)}; Path=/; HttpOnly; SameSite=Strict"}
            return 200, headers, self._page("Harbor Bakery", "<p>You are signed in as Sam Visitor.</p><!-- old version: see /app.py.bak -->" if not self.fixed else "<p>You are signed in as Sam Visitor.</p>")
        if path == "/app.py.bak" and not self.fixed:
            return ("# Harbor Bakery web shop, before the move\n"
                    f"# code={self.code['source']}\n\n"
                    "def make_session(name, role):\n"
                    "    body = base64url(json({\"name\": name, \"role\": role}))   # no padding\n"
                    "    return body + \".\" + hex(hmac_sha256(SECRET, body))\n\n"
                    "# SECRET is one plain word from the kitchen word list, /words.txt\n\n"
                    "def manager_page(session):\n"
                    "    if session.role != \"manager\": return 403\n"
                    "    if \"preview\" in query:\n"
                    "        # TODO: only allow supplier websites\n"
                    "        return fetch(query[\"preview\"])                      # the server fetches it\n\n"
                    "# Internal servers: http://stock.internal/  http://release.internal/\n")
        if path == "/words.txt" and not self.fixed:
            return "\n".join(SECRETS) + "\n"
        if path == "/account":
            return self._page("Your account", f"<p>Name: {html.escape(str(who.get('name', 'not signed in')))}</p><p>Role: {html.escape(str(who.get('role', 'none')))}</p>")
        if path == "/log":
            return self._page("Server log", f"<p>What the shop's own staff would see.</p><pre>{html.escape(chr(10).join(self.log)) or 'Nothing yet.'}</pre>")
        if path == "/manager":
            if who.get("role") != "manager":
                return 403, {}, self._page("Managers only", "<p>Your session says you are not a manager.</p>")
            shown = ""
            if asked.get("preview"):
                shown = f"<h2>Preview</h2><pre>{html.escape(self._fetch(asked['preview']))}</pre>"
            return self._page("Manager", f"{self._found('token')}<p>Preview a supplier's page. The shop's server fetches it for you.</p><form action=/manager><input name=preview size=40 placeholder=http://flour.example/> <button>Preview</button></form>{shown}")
        return None

    def _fetch(self, address: str) -> str:
        """What the shop's server would fetch. Only made-up servers exist, so nothing leaves this computer."""
        try:
            parts = urlsplit(address)
            host = parts.hostname or ""
        except ValueError:
            return "That isn't an address."
        if self.fixed and host != "flour.example":
            return "That server is not on the list of suppliers."
        if host == "flour.example":
            return "Flour & Sons. Open Monday to Friday."
        if host == "stock.internal":
            if parts.path == "/settings":
                return f"release server: http://release.internal/release\nrelease key: {self.key}\n(send it as ?key=)"
            return f"Stock server. No sign-in needed on the inside network.\nPages: /settings\ncode={self.code['internal']}"
        if host == "release.internal":
            if parse_qs(parts.query).get("key") == [self.key]:
                return f"Key accepted. Someone holding it could put a new version of the shop online.\ncode={self.code['deploy']}"
            return "Release server. Pages: /release?key=..." if parts.path != "/release" else "Wrong or missing key."
        return "No answer. Outside this practice shop there is nothing to reach."

    def counter(self) -> bytes:
        """What the second port of level 1 says to anyone who connects."""
        if self.fixed:
            return b"Closed.\r\n"
        return f"HarborCounter 1.0 till service. No password set.\r\ncode={self.code['counter']}\r\n".encode()


class _Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "HarborBakery/1.0", ""
    shop: Shop
    timeout = 20

    def _answer(self, form: dict[str, str] | None = None) -> None:
        # A web page somewhere else must not be able to reach the shop through a name of its own.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):
            self.send_error(403)
            return
        cookies = dict(item.strip().split("=", 1) for item in (self.headers.get("Cookie") or "").split(";") if "=" in item)
        status, headers, body = self.shop.respond(self.command, self.path, form, cookies)
        data = body.encode("utf-8", "replace")
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        # A learner's own script can run in the page, but it can't load or send anything elsewhere.
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; form-action 'self'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if not 0 <= size <= 20000:
            self.send_error(413)
            return
        self._answer({key: values[-1] for key, values in parse_qs(self.rfile.read(size).decode("utf-8", "replace"), keep_blank_values=True).items()})

    def log_message(self, *_args: Any) -> None:
        pass


class _Counter(socketserver.BaseRequestHandler):
    shop: Shop

    def handle(self) -> None:
        self.request.sendall(self.shop.counter())


class _CounterServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def open_shop(shop: Shop, web: int = WEB_PORT, counter: int = COUNTER_PORT) -> list[Any]:
    """The shop's servers, bound to this computer only and not yet serving."""
    servers: list[Any] = [ThreadingHTTPServer(("127.0.0.1", web), type("Handler", (_Handler,), {"shop": shop}))]
    if shop.level == 1 and not shop.fixed:
        try:
            servers.append(_CounterServer(("127.0.0.1", counter), type("Counter", (_Counter,), {"shop": shop})))
        except OSError:
            servers[0].server_close()
            raise
    return servers


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The practice shop for the Axiom security course. Only this computer can reach it.")
    parser.add_argument("--level", type=int, choices=sorted(FINDS), default=1)
    parser.add_argument("--test", default=PRACTICE, metavar="NUMBER", help="the number Sam gave you for a hands-on test")
    parser.add_argument("--fixed", action="store_true", help="run the repaired shop")
    options = parser.parse_args(arguments)
    number = re.sub(r"[^A-Za-z0-9]", "", options.test).upper()
    if number != PRACTICE and not re.fullmatch(f"[{ALPHABET}]{{8}}", number):
        print("That test number isn't right. It has 8 letters and digits, for example K7QF2M9X. Copy it from Sam.")
        return 2
    try:
        servers = open_shop(Shop(options.level, number, options.fixed))
    except OSError:
        print(f"Port {WEB_PORT} or {COUNTER_PORT} is already in use. Is another copy of the shop still open? Close it and try again.")
        return 1
    print(f"Harbor Bakery, level {options.level}, {'practice' if number == PRACTICE else 'test ' + number}{', repaired' if options.fixed else ''}.\nOpen http://127.0.0.1:{WEB_PORT} in your browser. Press Ctrl+C here to close the shop.", flush=True)
    for server in servers[1:]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        print("\nClosed.")
    finally:
        for server in servers:
            server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
