"""Supervisor inbox. Only the two explicitly bound interfaces serve it."""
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
import mgr_web_messages as messages
import mgr_hc as hc
import mgr_terminals as terminals
from mgr_portfolio import STATE, FIXED, load, parse, require, state_lock, write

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
        self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; style-src 'self'; script-src 'self'; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        origins = self.headers.get_all("Origin")
        if not origins or not allowed(
                self.server, self.client_address[0], self.headers.get_all("Host"), origins):
            return self.reply(403)
        match = re.fullmatch(r"/i/([1-9][0-9]{0,14})", self.path)
        if not match or self.headers.get_content_type() != "application/json":
            return self.reply(400)
        try:
            size = int(self.headers.get("Content-Length", 0))
            require(0 < size <= 1048576)
            data = parse(self.rfile.read(size).decode("utf-8"))
            require(isinstance(data, dict))
            with state_lock():
                messages.submit(int(match[1]), data)
        except hc.Failure as exc:
            return self.reply(409, exc.data.get("cause", "invalid").encode())
        except (*hc.ERRORS, RecursionError):
            return self.reply(400)
        self.reply(200, b"saved")

    def do_GET(self):
        if not allowed(self.server, self.client_address[0], self.headers.get_all("Host"),
                       self.headers.get_all("Origin")):
            return self.reply(403)
        if self.path in ("/style.css", "/copy.js", "/send.js"):
            mime = "text/css" if self.path.endswith(".css") else "text/javascript"
            return self.reply(200, (PUBLIC / self.path[1:]).read_bytes(), mime)
        match = re.fullmatch(r"/(?:i/([1-9][0-9]*))?", self.path)
        if not match:
            return self.reply(404)
        try:
            with state_lock():
                questions = listing(messages.inbox(), match[1])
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
        messages.resume()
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


def listing(inbox, number):
    active = {n for n, _, _ in inbox.user_questions()}
    threads = {}
    current, done = [], []
    for r in messages.records():
        if "daily" not in r:
            threads[r["question"]] = r
            continue
        report = r["daily"]
        checked = r.get("checked")
        row = (r["number"], "", dict(report, thread=r, revision=messages.revision({}, report), done=bool(checked)))
        if not checked or r.get("unread") or r.get("waiting"):
            current.append(row)
        else:
            done.append((checked, row))
    for d in inbox.items:
        for q in d["questions"]:
            n = q.get("number")
            r = threads.get(q.get("id"), {})
            answer = q.get("answer") or {}
            if not n or (n not in active and not r and not (answer.get("by") == "user" and q.get("title"))):
                continue
            row = (n, d["project"], dict(q, thread=r, revision=messages.revision(d, q),
                                        receiver=d.get("receiver_ref", ""), done=n not in active))
            if n in active or r.get("unread") or r.get("pending") or r.get("waiting"):
                current.append(row)
            else:
                done.append((answer.get("at") or q.get("at", ""), row))
    recent = sorted(done, reverse=True)
    return sorted(current) + [row for i, (_, row) in enumerate(recent) if i < 20 or str(row[0]) == number]


def controls(q):
    r = q.get("thread", {})
    pending = r.get("pending")
    restored = r.get("restored", {})
    state = dict(revision=q["revision"], pending=pending, restored=restored, unread=r.get("unread"),
                 delivered=(q.get("answer") or {}).get("web_id"), options=q.get("options", {}),
                 checkId=r.get("check_id"), label=r.get("label"),
                 receipts=list(r.get("receipts", {})), fixed=q["scene"] in FIXED,
                 merge=q["scene"] == "merge_approval")
    html = f'<section id="send" data-state="{escape(json.dumps(state))}">'
    if q["scene"] == "daily":
        if q["done"]:
            html += '<p>確認済</p><button id="reopen" disabled>一覧に戻す</button>'
        else:
            html += '<button id="check" disabled>確認済</button>'
    elif pending:
        choice = pending["choice"]
        label = "自分の言葉で答える" if choice == "other" else r.get("label")
        if pending["revision"] == q["revision"]:
            label = q.get("options", {}).get(choice, label if choice else "確認済")
        value = "\n".join(filter(None, (label, pending["text"], pending.get("comment"))))
        html += f'<div class="message">{escape(value)}</div>'
        html += '<p>送信保留中</p><button id="undo" disabled>取り消す</button>'
    elif not q["done"]:
        if q.get("options"):
            html += '<label class="choice"><input type="radio" name="choice" value="other">自分の言葉で答える</label>'
            html += '<textarea id="words" placeholder="回答に添える文" aria-label="回答に添える文"></textarea>'
        html += '<button id="answer">' + ("この答えを送る" if q.get("options") else "確認済") + '</button>'
    heading = "感想・次にしてほしいこと" if q["scene"] == "daily" else "質問・コメント"
    html += f'<p id="error" role="alert"></p><p id="draft"></p><h2>{heading}</h2>'
    for m in r.get("messages", []):
        who = "あなた" if m["by"] == "user" else "統括役"
        html += f'<p class="meta">{who}</p><div class="message">{escape(m["text"])}</div>'
    if r.get("waiting"):
        html += '<p class="meta">返事を待っています</p>'
    return html + f'<textarea id="talk" aria-label="{heading}"></textarea><button id="comment">送る</button></section>'


def detail(q):
    body = markup(q["body"])
    if q.get("web_note"):
        body = markup(q["web_note"]) + f"<details><summary>元の質問</summary>{body}</details>"
    if q.get("prompt"):
        body += f'<p>確認画面の文</p><pre>{escape(q["prompt"]["text"])}</pre>'
    for key, label in (("account", "実行するアカウント"), ("target", "対象"), ("due", "期限")):
        if q.get(key):
            value = deadline(q[key]) if key == "due" else q[key]
            body += f'<p class="meta">{label}　{escape(value)}</p>'
    r = q.get("thread", {})
    writable = messages.supported(q)
    editing = writable and not q.get("done") and not r.get("pending")
    for key, label in q.get("options", {}).items():
        if editing:
            body += (f'<label class="choice"><input type="radio" name="choice" value="{escape(key)}">'
                     f'<span><b>{escape(key)}</b>　{escape(label)}</span></label>')
        else:
            body += f'<div class="choice"><b>{escape(key)}</b><span>{escape(label)}</span></div>'
    if r.get("failure"):
        reason = "先に回答が届いたか、質問が閉じました" if r["failure"] == "closed" else "内容か対象が変わったか、依頼に訂正が届きました"
        if q.get("reason") == "sha_changed":
            reason = "PR の版が変わりました"
        body += f'<p class="warn">この回答は使っていません。{reason}。</p>'
    if q.get("done") and q["scene"] != "daily":
        answer = q.get("answer") or {}
        if answer.get("via") == "web":
            try:
                terminal = terminals.live(q["receiver"], reused_is_absent=True, timeout=3)
            except hc.ERRORS:
                terminal = None
            name = (terminal or {}).get("name")
            tab = "担当のタブ　" + escape(name) if name else "担当のタブ名を確認できません。"
            body += f'<p>担当に渡りました。{tab}</p>'
        body += f'<p class="message">{escape(answer.get("text", "終了しました"))}</p>'
    if writable:
        return f'<div class="point">{body}</div>' + controls(q)
    for m in r.get("messages", []):
        who = "あなた" if m["by"] == "user" else "統括役"
        body += f'<p class="message">{who}　{escape(m["text"])}</p>'
    where = "統括役のタブで答える"
    if q["scene"] == "cli_prompt":
        where = directives.prompt_guide(q)
    elif q.get("github_only"):
        where = "GitHub で操作する"
    if q.get("done"):
        where = ""
    return f'<div class="point">{body}</div><p class="block">{where}</p>'


def render(questions, number, stopped):
    groups = {"答える": [], "作業する": [], "日報を読む": [], "済んだもの": []}
    selected = ""
    for n, project, q in questions:
        title = escape(q.get("title") or " ".join(q["body"].splitlines())[:40])
        meta = f'<span class="meta">{n}　{escape(project)}</span>'
        if "rev" in q:
            meta += f'　第{q["rev"]}版'
        thread = q.get("thread", {})
        if thread.get("unread"):
            meta += "　返事あり"
        elif thread.get("pending"):
            meta += "　送信保留中"
        elif thread.get("waiting"):
            meta += "　返事を待っています"
        elif thread.get("failure"):
            meta += "　回答未使用"
        current = ""
        if str(n) == number:
            current = ' aria-current="page"'
            selected = f"{meta}<h1>{title}</h1>" + detail(q)
        group = "答える" if q.get("options") else "作業する"
        if q["scene"] == "daily":
            group = "日報を読む"
        rows = groups["済んだもの" if q.get("done") and not thread.get("unread") else group]
        rows.append(f'<li><a href="/i/{n}"{current}>{meta}<strong>{title}</strong></a></li>')
    nav = '<p class="warn">統括役が止まっています。</p>' if stopped else ""
    count = len(questions) - len(groups["済んだもの"])
    nav += f"<h1>あなたの番 {count}件</h1>" if count else "<h1>すべて済みました</h1>"
    for label, rows in groups.items():
        if not rows and label == "済んだもの":
            continue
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
<script src="/copy.js" defer></script><script src="/send.js" defer></script></head>
<body data-view="{view}"><div id="app"><nav id="list" aria-label="一覧">{nav}</nav>
<main id="item"><a class="back" href="/">‹ 一覧</a>{selected}</main></div></body></html>"""


if __name__ == "__main__":
    os.umask(0o077)
    serve()
