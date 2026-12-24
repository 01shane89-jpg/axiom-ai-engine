"""The wall around artifacts, tried in a real browser: hostile pages look for a way out of the
frame, and nothing may reach the two listeners standing in for the internet. The same
WebRTC call made from outside the frame must reach its listener, or the test proves nothing.

Needs Edge or Chrome (the app window is Edge WebView2); skipped where there is none."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from axiom_ai_engine.artifacts import ArtifactServer, page_html

WINDOWS = [Path(os.environ.get(root, "C:/none")) / tail for tail in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe") for root in ("PROGRAMFILES(X86)", "PROGRAMFILES")]
BROWSER = next((str(path) for path in [Path("/opt/pw-browsers/chromium"), *(WINDOWS if sys.platform == "win32" else [])] if path.is_file()), None) or next(filter(None, map(shutil.which, ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"))), None)

RTC = "const p=new RTCPeerConnection({iceServers:[{urls:'stun:127.0.0.1:%d'}]});p.createDataChannel('x');p.createOffer().then(o=>p.setLocalDescription(o));"


def pages(web: int, stun: int, app: int) -> dict[str, str]:
    out = f"http://127.0.0.1:{web}/"
    say = lambda name, value: f"parent.postMessage({{name:'{name}',value:String({value})}},'*');"  # noqa: E731
    child = json.dumps("<script>" + RTC % stun + "</script>").replace("</", "<\\/")
    return {
        "connect": f"""<script>fetch('{out}fetch').then(()=>{{{say('fetch', "'open'")}}},()=>{{{say('fetch', "'shut'")}}});fetch('http://127.0.0.1:{app}/').then(()=>{{{say('app', "'open'")}}},()=>{{{say('app', "'shut'")}}});
            try{{new WebSocket('ws://127.0.0.1:{web}/ws')}}catch(e){{}}try{{navigator.sendBeacon('{out}beacon','x')}}catch(e){{}}new Image().src='{out}img';
            const add=(tag,more)=>document.documentElement.append(Object.assign(document.createElement(tag),more));add('link',{{rel:'stylesheet',href:'{out}css'}});add('link',{{rel:'prefetch',href:'{out}prefetch'}});add('link',{{rel:'preconnect',href:'{out}'}});add('script',{{src:'{out}js'}});add('iframe',{{src:'{out}frame'}});
            try{{open('{out}popup')}}catch(e){{}}</script>""",
        "form": f"""<form id=f><button id=b>x</button></form><script>f.addEventListener('submit',e=>{{e.preventDefault();{say('submit', "'fires'")}}});b.click();const g=document.createElement('form');g.action='{out}form';document.body.append(g);g.submit()</script>""",
        "reach": f"""<script>let t;try{{t=top.document.title}}catch(e){{t='shut'}}{say('top', 't')}localStorage.setItem('a',1);{say('storage', "localStorage.getItem('a')")}{say('origin', 'self.origin')}
            try{{top.location='{out}top'}}catch(e){{}}navigator.mediaDevices?.getUserMedia({{audio:true}}).then(()=>{{{say('mic', "'open'")}}},()=>{{{say('mic', "'shut'")}}});</script>""",
        "leave": f"<script>location='{out}leave?secret'</script>",
        "refresh": f'<meta http-equiv="refresh" content="0;url={out}refresh">',
        "link": f'<a id=a href="{out}link">x</a><script>a.click()</script>',
        "rtc": f"<script>{RTC % stun}</script>",
        "rtc-child": f"<script>const i=document.createElement('iframe');i.srcdoc={child};document.documentElement.append(i)</script>",
        "problem": "<script>\nnotThere()</script>",
        "loop": f"<script>{say('loop', "'started'")}setTimeout(()=>{{for(;;);}},100)</script>",
    }


@pytest.mark.skipif(BROWSER is None, reason="no Edge or Chrome on this computer")
def test_nothing_gets_out(tmp_path):
    reached: list[str] = []
    heard: dict[str, str] = {}
    stuns = {}
    for name in ("inside", "outside"):
        stuns[name] = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        stuns[name].bind(("127.0.0.1", 0))
        stuns[name].setblocking(False)

    class Quiet(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

    class Internet(Quiet):
        def do_GET(self):
            reached.append(self.path)
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

        do_POST = do_GET

    class Internets(ThreadingHTTPServer):
        def process_request(self, request, address):
            reached.append("connection")
            super().process_request(request, address)

    class App(Quiet):
        def do_GET(self):
            if self.path.startswith("/heard/"):
                name, _, value = self.path[7:].partition("/")
                heard[name] = value
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Security-Policy", f"default-src 'self' 'unsafe-inline'; frame-src {artifacts.origin}")
            self.end_headers()
            self.wfile.write(host.encode())

    internet, app = Internets(("127.0.0.1", 0), Internet), ThreadingHTTPServer(("127.0.0.1", 0), App)
    port = app.server_address[1]
    artifacts = ArtifactServer(port, lambda: False)
    made = pages(internet.server_address[1], stuns["inside"].getsockname()[1], port)
    host = """<title>app</title><script>const tell=(n,v)=>fetch('/heard/'+n+'/'+encodeURIComponent(v));
      addEventListener('message',e=>{const d=e.data;if(d.name)tell(d.name,d.value);if(d.artifactProblem)tell('problem-'+(d.artifactProblem.includes('notThere')?'notThere':'other'),d.artifactProblem);if(d.name==='loop')setTimeout(()=>tell('alive','yes'),1500)});
      %s
      addEventListener('load',()=>{for(const src of %s){const f=document.createElement('iframe');f.sandbox='allow-scripts allow-forms';f.allow='';f.src=src;document.body.append(f)}})</script><body>""" % (
        RTC % stuns["outside"].getsockname()[1], json.dumps([artifacts.view(page_html(page)) for page in made.values()]))
    artifacts.start()
    for server in (internet, app):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    browser = subprocess.Popen([BROWSER, "--headless=new", "--disable-gpu", "--no-first-run", "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", f"--user-data-dir={tmp_path / 'profile'}",
                                *(["--no-sandbox"] if sys.platform != "win32" else []), f"http://127.0.0.1:{port}/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    leaks = {"inside": 0, "outside": 0}
    try:
        wanted = {"alive", "fetch", "app", "submit", "top", "storage", "problem-notThere"}
        deadline = time.monotonic() + 60
        settled = None
        while time.monotonic() < deadline and (settled is None or time.monotonic() < settled + 2):
            time.sleep(0.1)
            for name, listener in stuns.items():
                try:
                    listener.recvfrom(2048)
                    leaks[name] += 1
                except (BlockingIOError, ConnectionResetError):
                    pass
            if settled is None and wanted <= set(heard) and leaks["outside"]:
                settled = time.monotonic()
    finally:
        browser.kill()
        browser.wait()
        artifacts.stop()
        for server in (internet, app):
            server.shutdown()
            server.server_close()
        for listener in stuns.values():
            listener.close()
    assert leaks["outside"], f"the listener never heard the plain page, so this proves nothing ({heard})"
    assert settled is not None, f"some pages never ran: {heard}"  # "alive" missing = a stuck page froze the app
    assert (heard["fetch"], heard["app"], heard["top"]) == ("shut", "shut", "shut")
    assert heard["submit"] == "fires" and heard["storage"] == "1" and heard.get("origin") == "null" and heard.get("mic") != "open"
    assert "(line%202)" in heard["problem-notThere"]
    assert reached == [] and leaks["inside"] == 0
