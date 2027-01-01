"""Codex queue delivery, local terminal lifetime and turn observation."""
from contextlib import contextmanager
import fcntl
import os
import re
from pathlib import Path
import subprocess
import time

import mgr_hc as hc
from mgr_portfolio import STATE, load, require, write

RECEIVERS = STATE / "receivers"


def cli(t):
    app = ((t or {}).get("status") or {}).get("app")
    if app in ("claude-code", "claude"):
        return "claude"
    return "codex" if app == "codex" else "unknown"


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
            if hc.ref(t) != hc.ref(before) or t["state"] != "live":
                break
            validate_live(t)
            if hc.at_shell(t):
                break
            if started(before, t):
                return dict(result="started", turn_before=before["turn"])
        except hc.ERRORS:
            pass
        time.sleep(.5)
    return dict(result="queued", turn_before=before["turn"])


def cooldown(ref):
    return STATE / "wake" / (ref + ".cooldown")


def delay(ref):
    return max(0, load(cooldown(ref), 0) - time.time())


@contextmanager
def send_slot(ref):
    # Never wait for another sender or a deadline while holding shared locks.
    path = cooldown(ref).with_suffix(".send.lock")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Retry() from None
        if delay(ref):
            raise Retry()
        yield


def empty(ref):
    # Called outside the state and space locks, after an empty collection.
    with hc.file_lock(cooldown(ref).with_suffix(".send.lock")):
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


class Retry(Exception):
    """Drop shared locks before retrying the observation and ownership checks."""


def validate_live(t):
    # hc.get already checks the address, ref and lifecycle. Malformed live
    # observations must not become a turn baseline or a confirmed CLI change.
    if type(t["pid"]) is not int or type(t["turn"]) is not int or t["turn"] < 0:
        raise ValueError()
    for key, fields in (("status", {"app": str, "state": str}),
                        ("foreground", {"pid": int, "name": str})):
        value = t.get(key)
        if value is not None and (not isinstance(value, dict) or any(
                value.get(k) is not None and type(value[k]) is not kind for k, kind in fields.items())):
            raise ValueError()


class Wait:
    def __init__(self, notify=True, *, defer=False):
        self.address = os.getenv("HC_TERMINAL_ID", "")
        require(hc.LOCAL_ADDRESS.fullmatch(self.address), "not_codex")
        self.notify = notify
        self.ref = None
        self.before = None
        self.sent = False
        self.next_check = 0
        self.unknown_since = None
        self.retryable = False
        if not defer:
            self.start()

    def start(self):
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
                if hc.ref(t) != self.ref or t["state"] != "live":
                    raise hc.TerminalGone()
                validate_live(t)
                if hc.at_shell(t) or not hc.inside(t["pid"], strict=True):
                    raise hc.TerminalGone()
                if hasattr(self, "thread") and cli(t) == "claude":
                    raise hc.TerminalGone()
                if cli(t) == "codex":
                    self.unknown_since = None
                self.next_check = time.monotonic() + 6
                return t
            except hc.Failure as exc:
                if exc.data.get("cause") == "not_found":
                    raise hc.TerminalGone() from None
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                pass
            if self.retryable:
                raise Retry()
            time.sleep(1)

    def checkpoint(self):
        if time.monotonic() >= self.next_check:
            self.check()

    @contextmanager
    def monitor(self):
        # Include blocking fetches, PR checks and lock contention in the lifetime check.
        previous = hc.MONITOR
        hc.MONITOR = self
        try:
            yield
        finally:
            hc.MONITOR = previous

    def delay(self):
        return delay(self.ref)

    def send(self, instruction, *, failed=False):
        t = self.check()
        if cli(t) == "unknown":
            if self.unknown_since is None:
                self.unknown_since = time.monotonic()
            if time.monotonic() - self.unknown_since < 60:
                raise Retry()
        with send_slot(self.ref):
            self.before = t
            if cli(t) == "codex":
                self.sent = queue(self.thread, instruction)
                if failed and self.sent:
                    write(cooldown(self.ref), time.time() + 60)

    def retry(self):
        # A fresh check outside the transaction prevents repeatedly entering it offline.
        time.sleep(.5)
        try:
            self.check()
        except Retry:
            return False
        return True

    def confirm(self):
        with self.monitor():
            self._confirm()

    def _confirm(self):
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
        notify = self.notify() if callable(self.notify) else self.notify
        t = self.check()
        if notify:
            try:
                hc.execute("mgr-notify", "--type", "confirmation", "--message",
                           f"{t.get('name') or self.address}: 自動再開できません。タブで続きを依頼してください",
                           timeout=10)
            except hc.Failure:
                pass
        raise hc.Failure("wake_failed", 3, cause="wake_failed")


def wait_for_target(args, space, waiter):
    require(space.me == waiter.ref, "identity")
    if args.op == "wait":
        require(hc.REF.fullmatch(args.ref) and args.ref != space.me, "identity")
        space.authorize()
    try:
        rc, result = hc.dispatch(args, space)
    except hc.TerminalGone:
        raise
    except Exception as exc:
        error = exc if isinstance(exc, hc.Failure) else hc.Failure(cause="unknown")
        rc, result = error.rc, error.data
    finally:
        hc.DEADLINE = float("inf")
    if args.op == "wait":
        ref = args.ref
        action = "mgr-hc read " + ref
    else:
        ref = result.get("successor_ref")
        action = "mgr-hc handoff status"
        if rc == 1 and result.get("old_ref") != space.me:
            return rc, result
        if not ref and result.get("manager_ref") not in (None, space.me):
            return rc, result
    outcome = result.get("result", result.get("state", "unknown"))
    cause = result.get("cause") or "none"
    if not isinstance(cause, str) or not re.fullmatch("[a-z_]+", cause):
        cause = "unknown"
    message = f"{action} を実行してください。ref={ref} result={outcome} cause={cause}"
    if "cleanup_hint" in result:
        message += " " + result["cleanup_hint"]
    failed = rc == 3 or (args.op == "wait" and outcome in ("rejected", "lost", "no_progress", "timeout"))
    while True:
        while waiter.delay() > 0:
            waiter.checkpoint()
            time.sleep(min(1, waiter.delay()))
        try:
            if args.op == "wait":
                try:
                    space.authorize()
                except hc.Failure as exc:
                    if exc.data["result"] == "bad_record":
                        raise Retry() from None
                    raise
                # Retry through authorize if ownership changes during a failed lookup.
                waiter.retryable = True
            waiter.send(message, failed=failed)
            return rc, result
        except Retry:
            waiter.retry()
        finally:
            waiter.retryable = False
