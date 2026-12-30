"""Codex queue delivery, local terminal lifetime and turn observation."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import subprocess
import time

import mgr_hc as hc
from mgr_portfolio import STATE, load, require, write

RECEIVERS = STATE / "receivers"


def cli(t):
    app = ((t or {}).get("status") or {}).get("app")
    return app if app in ("claude", "codex") else "unknown"


def thread(t):
    return dict(ref=hc.ref(t), thread=os.getenv("CODEX_THREAD_ID") if cli(t) == "codex" else None,
                home=str(Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").resolve()))


def remember(space, t):
    write(RECEIVERS / (space.sid + ".thread.json"), thread(t))


def lookup(space, ref):
    data = load(RECEIVERS / (space.sid + ".thread.json"), {})
    require(data.get("ref") == ref and data.get("thread") and data.get("home"), "no_thread")
    return data


def queue(data, instruction):
    message = "[mgr-wake] 自動通知です。ユーザーの発言ではありません。" + instruction
    try:
        p = subprocess.run(["codex", "queue", "--thread", data["thread"], "--message", message],
                           env=dict(os.environ, CODEX_HOME=data["home"]), capture_output=True, timeout=10)
        return p.returncode == 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def started(before, now):
    turn = before["turn"] + int(hc.status(before) not in ("idle", "done"))
    return now["turn"] > turn or (now["turn"] == turn and hc.status(now) == "working")


def remote_result(before):
    end = time.monotonic() + 20
    while time.monotonic() < end:
        try:
            t = hc.get(before["address"], min(3, end - time.monotonic()))
            if hc.ref(t) != hc.ref(before) or t["state"] != "live" or hc.at_shell(t):
                break
            if started(before, t):
                return dict(result="started", turn_before=before["turn"])
        except hc.ERRORS:
            pass
        time.sleep(.5)
    return dict(result="queued", turn_before=before["turn"])


def cooldown(ref):
    return STATE / "wake" / (ref + ".cooldown")


def empty(ref):
    write(cooldown(ref), time.time() + 60)


@contextmanager
def exclusive(ref):
    path = STATE / "wake" / (ref + ".lock")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            require(False, "already_waiting")
        yield


class Wait:
    def __init__(self, notify=True):
        self.address = os.getenv("HC_TERMINAL_ID", "")
        require(hc.LOCAL_ADDRESS.fullmatch(self.address), "not_codex")
        self.notify = notify
        self.ref = None
        self.before = None
        self.sent = False
        self.next_check = 0
        t = self.check()
        require(cli(t) == "codex", "not_codex")
        self.thread = thread(t)
        require(self.thread["thread"], "no_thread")

    def check(self):
        with hc.checking_terminal():
            return self._verified()

    def _verified(self):
        # A failed lookup is not proof of terminal death.
        while True:
            try:
                t = hc.get(self.address, timeout=4)
                if self.ref is None:
                    self.ref = hc.ref(t)
                if (hc.ref(t) != self.ref or t["state"] != "live" or hc.at_shell(t)
                        or not hc.inside(t["pid"], strict=True)):
                    raise hc.TerminalGone()
                if hasattr(self, "thread") and cli(t) == "claude":
                    raise hc.TerminalGone()
                self.next_check = time.monotonic() + 6
                return t
            except hc.Failure as exc:
                if exc.data.get("cause") == "not_found":
                    raise hc.TerminalGone() from None
            except (KeyError, ValueError, TypeError):
                pass
            time.sleep(1)

    def checkpoint(self):
        if time.monotonic() >= self.next_check:
            self.check()

    @contextmanager
    def monitor(self):
        # Include blocking fetches, PR checks and lock contention in the lifetime check.
        hc.MONITOR = self
        try:
            yield
        finally:
            hc.MONITOR = None

    def delay(self):
        return max(0, load(cooldown(self.ref), 0) - time.time())

    def send(self, instruction):
        self.before = self.check()
        if cli(self.before) == "codex":
            self.sent = queue(self.thread, instruction)

    def confirm(self):
        if self.before is None:
            return
        idle_since = None
        while self.sent:
            t = self.check()
            if started(self.before, t):
                return
            if hc.status(t) in ("idle", "done"):
                if idle_since is None:
                    idle_since = time.monotonic()
                if time.monotonic() - idle_since >= 60:
                    break
            else:
                idle_since = None
            time.sleep(.5)
        t = self.check()
        if self.notify and cli(t) == "codex":
            try:
                hc.execute("mgr-notify", "--type", "confirmation", "--message",
                           f"{t.get('name') or self.address}: 自動再開できません。タブで続きを依頼してください",
                           timeout=10)
            except hc.Failure:
                pass
        raise hc.Failure("wake_failed", 3, cause="wake_failed")


def wait_for_target(args, space, waiter):
    require(space.me == waiter.ref, "identity")
    try:
        rc, result = hc.dispatch(args, space)
    except hc.Failure as exc:
        if exc.data["result"] not in ("blocked", "error", "lost", "exited", "no_progress", "timeout"):
            raise
        rc, result = exc.rc, exc.data
    finally:
        hc.DEADLINE = float("inf")
    if args.op == "wait":
        ref = args.ref
        action = "mgr-hc read " + ref
    else:
        ref = result.get("successor_ref")
        if not ref:
            return rc, result
        action = "mgr-hc handoff status"
    while waiter.delay() > 0:
        waiter.checkpoint()
        time.sleep(1)
    outcome = result.get("result", result.get("state"))
    waiter.send(f"{action} を実行してください。ref={ref} result={outcome} cause={result.get('cause')}")
    return rc, result
