"""Read-only supervisor inbox. Only the two explicitly bound interfaces serve it."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import fcntl
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address, ip_network
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time

import mgr_directives as directives
import mgr_hc as hc
import mgr_terminals as terminals
from mgr_portfolio import STATE, Portfolio, load, require, state_lock, write

TOOLS = Path(__file__).resolve().parent
PUBLIC = TOOLS / "web"
STOP = STATE / "web.stopped"
READY = STATE / "web.json"
RETRY = STATE / "web.retry"
LOCK = STATE / "web.lock"
PYTHON = "/usr/bin/python3"
TAILNET = ip_network("100.64.0.0/10")


def tailscale(*args):
    proc = subprocess.run(["tailscale", *args], capture_output=True, timeout=3, check=True)
    return json.loads(proc.stdout)


def phone():
    try:
        status = tailscale("status", "--json")
        me = status["Self"]
        address = next(ip for ip in me["TailscaleIPs"] if ip_address(ip) in TAILNET)
        name = me["DNSName"].rstrip(".").lower()
        owners = {peer["UserID"] for peer in [me, *status["Peer"].values()] if not peer.get("Tags")}
        if len(owners) == 1 and name and status["BackendState"] == "Running":
            owner = owners.pop()
            if owner and status["User"][str(owner)]["LoginName"]:
                return address, name, owner
    except (*hc.ERRORS, StopIteration, subprocess.SubprocessError):
        pass
    return None


def allowed(server, source, hosts, origins):
    if hosts != [server.host] or origins not in (None, ["http://" + server.host]):
        return False
    if server.owner is None:
        return source == "127.0.0.1"
    if source == server.server_address[0] or ip_address(source) not in TAILNET:
        return False
    try:
        peer = tailscale("whois", "--json", source)
        return (not peer["Node"].get("Tags") and peer["Node"]["User"] == server.owner
                and peer["UserProfile"]["ID"] == server.owner and bool(peer["UserProfile"]["LoginName"]))
    except (*hc.ERRORS, subprocess.SubprocessError):
        return False


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, *args):
        pass

    def reply(self, status, body=b"", mime="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; script-src 'self'; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.reply(403)

    def do_GET(self):
        if not allowed(self.server, self.client_address[0], self.headers.get_all("Host"),
                       self.headers.get_all("Origin")):
            return self.reply(403)
        if self.path in ("/style.css", "/copy.js"):
            mime = "text/css" if self.path.endswith(".css") else "text/javascript"
            return self.reply(200, (PUBLIC / self.path[1:]).read_bytes(), mime)
        match = re.fullmatch(r"/(?:i/([1-9][0-9]*))?", self.path)
        if not match:
            return self.reply(404)
        try:
            with state_lock():
                inbox = directives.Inbox(directives.include_closing(Portfolio()), read_only=True)
                questions = inbox.user_questions()
            try:
                stopped = terminals.PAUSE.exists() or not terminals.supervisor()
            except hc.ERRORS:
                # Failure to query hc is not evidence that the supervisor stopped.
                stopped = False
            status, page = render(questions, match[1], stopped)
        except hc.ERRORS:
            return self.reply(503, "読み込めませんでした。".encode())
        self.reply(status, page.encode(), "text/html")


def version():
    files = [TOOLS / "mgr-sup", *TOOLS.glob("mgr_*.py"), *PUBLIC.iterdir()]
    return {p: p.stat().st_mtime_ns for p in files}


def listen(stack, selector, address, name, port, owner=None):
    require(0 < port <= 65535 and port not in (47350, 47351))
    server = stack.enter_context(ThreadingHTTPServer((address, port), Handler))
    server.timeout = 0
    server.host = f"{name}:{port}"
    server.owner = owner
    selector.register(server, selectors.EVENT_READ)
    return "http://" + server.host + "/"


def acquire(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def listen_phone(stack, selector):
    peer = phone()
    if peer:
        address, name, owner = peer
        try:
            return listen(stack, selector, address, name, int(os.getenv("MGR_WEB_PHONE_PORT", "47362")), owner)
        except OSError:
            pass
    return None


def serve():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with LOCK.open("a") as lock, ExitStack() as stack, selectors.DefaultSelector() as selector:
        require(acquire(lock), "already_running")
        require(not STOP.exists(), "stopped")
        initial = version()
        local = listen(stack, selector, "127.0.0.1", "localhost", int(os.getenv("MGR_WEB_PORT", "47361")))
        mobile = None
        retry_at = 0
        try:
            while not STOP.exists() and version() == initial:
                requested = RETRY.exists()
                if not mobile and (requested or time.monotonic() >= retry_at):
                    mobile = listen_phone(stack, selector)
                    if mobile or not retry_at:
                        write(READY, dict(local=local, phone=mobile))
                    retry_at = time.monotonic() + 20
                if requested:
                    RETRY.unlink(missing_ok=True)
                for key, _ in selector.select(.5):
                    key.fileobj.handle_request()
        finally:
            READY.unlink(missing_ok=True)
            RETRY.unlink(missing_ok=True)


def command(action):
    if action == "serve":
        os.execv(PYTHON, [PYTHON, "-B", __file__])
    with hc.file_lock(STATE / "web-control.lock"), LOCK.open("a") as lock:
        if action == "stop":
            STOP.touch()
            fcntl.flock(lock, fcntl.LOCK_EX)
            return dict(stopped=True)
        if action == "start":
            STOP.unlink(missing_ok=True)
        elif STOP.exists():
            return
        if not acquire(lock):
            if action == "start" and not load(READY, {}).get("phone"):
                RETRY.touch()
                for _ in range(80):
                    if not RETRY.exists():
                        break
                    time.sleep(.05)
            return load(READY, {})
        READY.unlink(missing_ok=True)
        fcntl.flock(lock, fcntl.LOCK_UN)
        proc = subprocess.Popen([PYTHON, "-B", TOOLS / "mgr-sup", "web", "serve"], start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            if READY.exists():
                return load(READY)
            require(proc.poll() is None, "web_start_failed")
            time.sleep(.05)
        require(False, "web_start_timeout")


def ensure_running():
    try:
        if not STOP.exists():
            command("auto")
    except hc.ERRORS:
        # A missing interpreter or occupied port must not interrupt supervision.
        pass


INLINE = re.compile(r"`([^`]+)`|\[([^\]]+)\]\((https?://[^\s)]+)\)|(https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+)")


def bare_url(value):
    extra = value.count(")") - value.count("(")
    end = len(value)
    while end:
        if value[end - 1] == ")" and extra > 0:
            extra -= 1
        elif value[end - 1] not in ".,":
            break
        end -= 1
    return value[:end]


def inline(line):
    parts = []
    pos = 0
    for m in INLINE.finditer(line):
        parts.append(escape(line[pos:m.start()]))
        pos = m.end()
        if m[1]:
            parts.append(f"<code>{escape(m[1])}</code>")
        else:
            raw = m[3] or bare_url(m[4])
            if m[4]:
                pos = m.start() + len(raw)
            url = escape(raw)
            parts.append(f'<a href="{url}">{escape(m[2]) if m[2] else url}</a>')
    return "".join(parts) + escape(line[pos:])


def markup(body):
    blocks = []
    lines = iter(body.splitlines())
    listing = None
    for line in lines:
        bullet = re.match(r"^\s*(?:[-*+]|([0-9]+)[.)])\s+(.+)", line)
        kind = ("ol" if bullet[1] else "ul") if bullet else None
        if listing != kind:
            if listing:
                blocks.append(f"</{listing}>")
            if kind:
                blocks.append(f"<{kind}>")
            listing = kind
        if bullet:
            value = f' value="{bullet[1]}"' if bullet[1] else ""
            blocks.append(f"<li{value}>{inline(bullet[2])}</li>")
        elif fence := re.match(r"^([ \t]*)```", line):
            code = []
            for row in lines:
                if row.strip() == "```":
                    break
                code.append(row.removeprefix(fence[1]))
            content = escape("\n".join(code))
            blocks.append(f'<pre><code>{content}</code></pre><button type="button">コピー</button>')
        elif heading := re.match(r"^#{1,6}\s+(.+)", line):
            blocks.append(f"<h2>{inline(heading[1])}</h2>")
        elif line.strip():
            blocks.append(f"<p>{inline(line)}</p>")
    if listing:
        blocks.append(f"</{listing}>")
    return "".join(blocks)


def deadline(value):
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if at.tzinfo:
            return at.astimezone(timezone(timedelta(hours=9))).strftime("%Y年%m月%d日 %H:%M:%S（日本時間）")
    except (ValueError, OverflowError):
        pass
    return value


def detail(q):
    body = markup(q["body"])
    if q.get("web_note"):
        body = markup(q["web_note"]) + f"<details><summary>元の質問</summary>{body}</details>"
    for key, label in (("target", "対象"), ("due", "期限")):
        if q.get(key):
            value = deadline(q[key]) if key == "due" else q[key]
            body += f'<p class="meta">{label}　{escape(value)}</p>'
    for key, label in q.get("options", {}).items():
        body += f'<div class="choice"><b>{escape(key)}</b><span>{escape(label)}</span></div>'
    where = "統括役のタブで答える"
    if q["scene"] == "cli_prompt":
        where = "確認画面のある端末で操作する"
    elif q.get("github_only"):
        where = "GitHub で操作する"
    return f'<div class="point">{body}</div><p class="block">{where}</p>'


def render(questions, number, stopped):
    groups = {"答える": [], "作業する": []}
    selected = ""
    for n, project, q in questions:
        title = escape(q.get("title") or " ".join(q["body"].splitlines())[:40])
        meta = f'<span class="meta">{n}　{escape(project)}</span>'
        current = ""
        if str(n) == number:
            current = ' aria-current="page"'
            selected = f"{meta}<h1>{title}</h1>" + detail(q)
        rows = groups["答える" if q.get("options") else "作業する"]
        rows.append(f'<li><a href="/i/{n}"{current}>{meta}<strong>{title}</strong></a></li>')
    nav = '<p class="warn">統括役が止まっています。</p>' if stopped else ""
    nav += f"<h1>あなたの番 {len(questions)}件</h1>" if questions else "<h1>すべて済みました</h1>"
    for label, rows in groups.items():
        nav += f'<section class="group"><h2>{label}<span>{len(rows)}件</span></h2>'
        nav += '<ul class="rows">' + "".join(rows) + "</ul></section>"
    status = 200
    if number and not selected:
        status = 404
        selected = "<h1>この件は見つかりません</h1>"
    view = "item" if number else "list"
    return status, f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>あなたの番</title><link rel="stylesheet" href="/style.css">
<script src="/copy.js" defer></script></head>
<body data-view="{view}"><div id="app"><nav id="list" aria-label="一覧">{nav}</nav>
<main id="item"><a class="back" href="/">‹ 一覧</a>{selected}</main></div></body></html>"""


if __name__ == "__main__":
    os.umask(0o077)
    serve()
