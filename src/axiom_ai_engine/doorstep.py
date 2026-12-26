"""Who is at the door: the checks the phone page (door.py) and the starter (starter.py) share.

Kept small and free of the rest of the app, because the starter runs from sign-in to sign-out.
"""

from __future__ import annotations

import http.client
import sys
from email.message import Message
from http.cookies import CookieError, SimpleCookie
from http.server import ThreadingHTTPServer
from typing import Any

from .people import People

DOOR_PORT = 8791
COOKIE = "__Host-sam"
REEL_COOKIE = "__Host-sam-reel"  # opens the reel page's frame (reel.py) and nothing else
LET_GO = "/starter/let-go"
STARTER = "SamStarter"
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class DoorError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class DoorServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows "reuse" would let another program take over the same port.
    allow_reuse_address = sys.platform != "win32"
    # Tailscale passes on all of a page's requests together. Python's own waiting line is 5, and Windows turns the rest away.
    request_queue_size = 64


def one(headers: Message, name: str) -> str:
    """A header that is there exactly once, else ''."""
    values = headers.get_all(name) or []
    return values[0].strip() if len(values) == 1 else ""


def caller(people: People, headers: Message) -> dict[str, Any]:
    """The person on the list whom Tailscale names, on this computer's own Tailscale address."""
    address = people.address()
    if not people.on() or not address or one(headers, "Host").lower() not in (address, address if ":" in address else f"{address}:443") or headers.get("Tailscale-Funnel-Request"):
        raise DoorError(403, "This only opens over your own Tailscale network.")
    person = people.by_login(one(headers, "Tailscale-User-Login"))
    if person is None:
        raise DoorError(403, "You're not on the list. Ask the owner to add you.")
    return person


def own_page(people: People, headers: Message, kind: str = "application/json") -> None:
    """Anything that changes something must come from the page itself."""
    if one(headers, "Origin") != f"https://{people.address()}" or not one(headers, "Content-Type").startswith(kind):
        raise DoorError(403, "Wrong page.")


def session_token(headers: Message, cookie: str = COOKIE) -> str:
    try:
        found = SimpleCookie(one(headers, "Cookie")).get(cookie)
    except CookieError:
        return ""
    return found.value if found else ""


def let_go(port: int = DOOR_PORT) -> bool:
    """Ask the starter, if that is who holds the port, to hand it to the app."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        connection.request("POST", LET_GO, headers={"X-Sam": "let-go"})
        response = connection.getresponse()
        return response.status == 200 and response.getheader("Server", "").strip() == STARTER
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()
