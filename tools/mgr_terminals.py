"""Local hc identities, receiver leases, and supervisor observations."""
from contextlib import nullcontext
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shlex
import subprocess
import tempfile
import time

import mgr_hc as hc
import mgr_llm as llm
import mgr_wake as wake
from mgr_usage import context_percent
from mgr_portfolio import STATE, age, digest, git, load, parse, require, stamp, state_lock, write
from mgr_directives import OPEN, accepting, corrections_waiting, held, idle_candidates, occupying, outstanding, pending

CODE = digest("\0".join(p.read_text() for p in sorted(Path(__file__).parent.glob("mgr_*.py"))))
CURRENT = STATE / "current.json"
HANDOFF = STATE / "handoff.json"
HANDOFF_PERCENT = 70
CLOSE_WAIT = 60
PAUSE = STATE / "paused"
WAKE = ("統括役からの確認です。回答でも承認でもありません。mgr-hc directive list で依頼を確認し、"
        "作者の答えか操作を待っているなら mgr-hc directive ask で登録してください。それ以外は作業か受付を再開してください。")


def live(reference, *, reused_is_absent=False, timeout=40):
    if not reference:
        return None
    require(hc.REF.fullmatch(reference), "identity")
    try:
        t = hc.get(reference.split("@")[0], timeout=timeout)
    except hc.Failure as e:
        if e.data.get("cause") == "not_found":
            return None
        raise
    if reused_is_absent and hc.ref(t) != reference:
        return None
    require(hc.ref(t) == reference, "identity")
    return t if t["state"] == "live" else None


def expired(offer):
    return offer.get("state") == "offered" and time.monotonic() >= offer.get("deadline", float("inf"))


def registry_snapshot(*, locked=False):
    registry = load(CURRENT, {})
    offer = registry.get("handoff") or {}
    if expired(offer):
        offer.update(state="cancelled", reason="timeout")
        if locked:
            write(CURRENT, registry)
    return registry


def current():
    return load(CURRENT, {}).get("ref")


def verified(reference):
    try:
        registry = load(CURRENT)
        refs = registry["refs"]
        return (isinstance(refs, list) and all(hc.REF.fullmatch(r) for r in refs)
                and registry["ref"] in refs and reference in refs)
    except hc.ERRORS:
        return False


def supervisor():
    t = live(current(), reused_is_absent=True)
    if t:
        require((t.get("labels") or {}).get("mgr.kind") == "supervisor" and not t.get("parent"), "identity")
    return None if t and hc.at_shell(t) else t


def caller():
    address = os.getenv("HC_TERMINAL_ID", "")
    require(hc.LOCAL_ADDRESS.fullmatch(address) and not os.getenv("HERDR_PANE_ID"), "not_hc")
    return hc.get(address)


def authorize():
    t = caller()
    registry = registry_snapshot()
    require(hc.ref(t) == registry.get("ref") and t["state"] == "live" and not t.get("parent")
            and (hc.MONITOR or hc.inside(t.get("pid"))) and not hc.at_shell(t)
            and (t.get("labels") or {}).get("mgr.kind") == "supervisor", "not_supervisor")
    require((registry.get("handoff") or {}).get("state") != "offered", "offered")
    return t


def ignore_settings(root, relative):
    check = hc.execute("git", "-C", root, "check-ignore", "-q", "--", relative)
    if check.returncode == 0:
        return
    require(check.returncode == 1)
    exclude = Path(root) / git(root, "rev-parse", "--git-path", "info/exclude").rstrip("\n")
    require(not exclude.parent.is_symlink() and not exclude.is_symlink())
    exclude.parent.mkdir(exist_ok=True)
    rule = b"/" + relative.encode()
    with exclude.open("a+b") as stream:
        stream.seek(0)
        existing = stream.read()
        if rule not in existing.splitlines():
            newline = b"\n" if existing and not existing.endswith(b"\n") else b""
            stream.write(newline + rule + b"\n")
    git(root, "check-ignore", "-q", "--", relative)


def write_usage_settings(path, settings):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
        try:
            json.dump(settings, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def configure_usage(root):
    relative = ".claude/settings.local.json"
    path = Path(root) / relative
    require(not path.parent.is_symlink() and not path.is_symlink())
    directory, common = git(root, "rev-parse", "--path-format=absolute", "--absolute-git-dir",
                            "--git-common-dir").splitlines()
    require(directory == common and not git(root, "ls-files", "--", relative))
    settings = {}
    if path.exists():
        require(path.is_file())
        settings = parse(path.read_text(encoding="utf-8"))
    require(isinstance(settings, dict))
    if "statusLine" in settings:
        line = settings["statusLine"]
        if not isinstance(line, dict) or line.get("type") != "command":
            return "kept"
        command = line.get("command")
        try:
            args = shlex.split(command) if isinstance(command, str) else []
        except ValueError:
            return "kept"
        if len(args) != 2 or args[0] != "python3" or Path(args[1]).name != "mgr_usage.py":
            return "kept"
    ignore_settings(root, relative)
    command = shlex.join(["python3", str(Path(__file__).resolve().with_name("mgr_usage.py"))])
    desired = {**settings.get("statusLine", {}), "type": "command", "command": command}
    if settings.get("statusLine") != desired:
        settings["statusLine"] = desired
        write_usage_settings(path, settings)
    return "ready"


def adopt(root):
    me = caller()
    registry = registry_snapshot(locked=True)
    offer = registry.get("handoff") or {}
    if offer.get("state") == "offered":
        require(hc.ref(me) not in (offer["old_ref"], offer["successor_ref"]), "offered")
        require(not any((t := live(offer[key], reused_is_absent=True)) and not hc.at_shell(t)
                        for key in ("old_ref", "successor_ref")), "offered")
    return register(root, me, registry)


def register(root, me, registry, *, accepting=False):
    ref = hc.ref(me)
    require(me["state"] == "live" and not me.get("parent") and not hc.at_shell(me)
            and (me.get("labels") or {}).get("mgr.kind") in (None, "supervisor"), "not_plain")
    require(hc.inside(me.get("pid")), "outside")
    app = wake.cli(me)
    require(app != "unknown", "unknown_cli")
    if accepting:
        require(app == "claude", "unsupported_cli")
    if str(Path.cwd().resolve()) != root:
        raise hc.Failure("rejected", 1, cause="wrong_home", home=root)
    if not accepting and registry.get("ref") != ref:
        require(not supervisor(), "exists")
        registry.pop("handoff", None)
        registry.pop("handoff_attempt", None)
    refs = registry.get("refs", [])
    require(isinstance(refs, list) and all(hc.REF.fullmatch(r) for r in refs), "bad_record")
    for registered in (registry.get("ref"), ref):
        if registered and registered not in refs:
            require(hc.REF.fullmatch(registered), "bad_record")
            refs.append(registered)
    hc.hc("label", me["address"], "mgr.kind=supervisor")
    checked = caller()
    require(hc.ref(checked) == ref and checked["labels"].get("mgr.kind") == "supervisor", "identity")
    if accepting:
        require(not expired(registry["handoff"]), "timeout")
        registry["handoff"]["state"] = "accepted"
        registry.pop("handoff_attempt", None)
    if app != "claude":
        registry.pop("registered_at", None)
    elif registry.get("ref") != ref or not registry.get("registered_at"):
        registry["registered_at"] = stamp()
    registry.update(ref=ref, refs=refs)
    write(CURRENT, registry)
    try:
        usage_settings = configure_usage(root) if app == "claude" else "not_applicable"
    except (*hc.ERRORS, RecursionError):
        usage_settings = "failed"
    return dict(ref=ref, usage_settings=usage_settings)


def launch(root, cli="claude"):
    t = supervisor()
    if t:
        actual = wake.cli(t)
        result = dict(ref=hc.ref(t), address=t["address"], cli=actual)
        if actual not in ("unknown", cli):
            result["hint"] = "統括役を替えるには今のタブを閉じてください"
        return result
    return launch_tab(hc.Space(*hc.identity(root)), cli)


def launch_tab(space, cli, old=None):
    name = "mgr-supervisor"
    names = {t.get("name") for t in hc.listing()}
    if old or name in names:
        generations = [int(m[1]) for n in names if (m := re.fullmatch(r"mgr-supervisor-g([0-9]+)", n or ""))]
        name += f"-g{max([1, *generations]) + 1}"
    place = (old and old["labels"].get("herdr.space")) or space.sid
    prompt = "mgr-supervisor 引き継いで開始" if old else "mgr-supervisor"
    result = hc.request("hc", "run", "--bg", "--no-parent", "--cwd", space.root, "--json",
                        "--name", name, "--label", "herdr.space=" + place,
                        "--label", "herdr.tab=" + space.sid + "." + name, "--", *llm.command(prompt, cli))
    if not old:
        return dict(result, cli=cli)
    require(hc.LOCAL_ADDRESS.fullmatch(result["address"]), "identity")
    t = hc.get(result["address"])
    require(t["name"] == name and hc.ref(t) != hc.ref(old), "identity")
    return t


def handoff_status(minutes):
    registry = registry_snapshot()
    ref = registry.get("ref")
    offer = registry.get("handoff") or {}
    state = offer.get("state")
    used = context_percent(ref)
    due = None if used is None else used >= HANDOFF_PERCENT
    if ref and registry.get("handoff_attempt") == ref:
        due = False
    elif ref and minutes and registry.get("registered_at") and age(registry["registered_at"]) >= minutes * 60:
        due = True
    return dict(due=due, used_percent=used, state=state, reason=offer.get("reason"))


def name_tab(space, t):
    end = time.monotonic() + min(hc.UI, hc.remaining())
    try:
        while time.monotonic() < end:
            pair = space.shown(timeout=max(.01, end - time.monotonic())).get(t["address"])
            if pair:
                tab = pair[1]
                if tab["id"] == t["labels"]["herdr.tab"] and tab["name"] != t["name"]:
                    hc.app("tab.rename", id=tab["id"], name=t["name"])
                return
            time.sleep(min(.15, hc.remaining()))
    except hc.ERRORS:
        pass


def handoff_result(registry, ref, *, failed=False):
    offer = registry.get("handoff") or {}
    fields = ("state", "old_ref", "successor_ref", "successor_name", "reason", "at")
    result = {key: offer.get(key) for key in fields}
    result.update(you_are_supervisor=registry.get("ref") == ref,
                  location="hc の端末 " + offer["successor_ref"].split("@")[0] if offer else None)
    if result["state"] == "accepted":
        result["message"] = f"引き継ぎました。以後は{result['location']}の {result['successor_name']} に話しかけてください。"
    if failed:
        raise hc.Failure("rejected", 1, cause=result["state"], **result)
    return result


def offer_handoff(root, path):
    me = authorize()
    require(wake.cli(me) == "claude", "unsupported_cli")
    body = path.read_text(encoding="utf-8")
    require(body.strip())
    registry = registry_snapshot(locked=True)
    # A stopped launch can leave a live tab even before hc returns its address.
    registry["handoff_attempt"] = hc.ref(me)
    write(CURRENT, registry)
    space = hc.Space(*hc.identity(root))
    prompts = []
    try:
        result = hc.execute("hc", "read", me["address"], timeout=3)
        if not result.returncode:
            prompts = prompt_hashes(history_lines(result.stdout.decode()))
    except hc.ERRORS:
        pass
    t = launch_tab(space, "claude", me)
    offer = dict(state="offered", old_prompts=prompts, old_ref=hc.ref(me), old_turn=me.get("turn"),
                 successor_ref=hc.ref(t), successor_name=t["name"], reason=None, at=stamp(), deadline=hc.DEADLINE)
    # Bind the body to this offer even if interrupted between the two replacements.
    write(HANDOFF, dict(at=offer["at"], body=body))
    write(CURRENT, dict(registry, handoff=offer))
    return lambda: wait_handoff(offer, space, t)


def wait_handoff(offer, space, t):
    name_tab(space, t)
    blocked = since = reason = None
    while True:
        try:
            with state_lock():
                registry = registry_snapshot(locked=True)
                latest = registry.get("handoff") or {}
                if latest == offer and reason:
                    latest.update(state="cancelled", reason=reason)
                    write(CURRENT, registry)
        except hc.Failure as exc:
            if exc.data["result"] != "timeout":
                raise
            # An accept may still be replacing CURRENT. Allow five seconds to
            # read its outcome under lock, without extending the offer itself.
            hc.DEADLINE = offer["deadline"] + 5
            with state_lock():
                registry = registry_snapshot(locked=True)
            latest = registry.get("handoff") or {}
        require(latest.get("successor_ref") == offer["successor_ref"], "changed")
        if latest["state"] != "offered":
            return handoff_result(registry, offer["old_ref"], failed=latest["state"] != "accepted")
        try:
            successor = live(offer["successor_ref"], reused_is_absent=True, timeout=3)
            if not successor:
                reason = "exited"
                continue
            status = hc.status(successor)
        except hc.ERRORS:
            status = None
        if status != blocked:
            blocked, since = status, time.monotonic()
        elif status in ("blocked", "error") and time.monotonic() - since >= 5:
            reason = status
            continue
        time.sleep(min(.4, hc.remaining()))


def close_handoff():
    location = None
    try:
        with state_lock():
            registry = load(CURRENT, {})
            offer = registry.get("handoff") or {}
            old = offer.get("old_ref")
            require(old and hc.REF.fullmatch(old), "no_handoff")
            location = "hc の端末 " + old.split("@")[0]
            require(offer.get("state") == "accepted", "not_accepted")
            ref = hc.ref(authorize())
            require(ref == offer["successor_ref"] and old != ref, "not_successor")
            turn = offer.get("old_turn")
            require(type(turn) is int and turn >= 0, "old_turn")
            message = handoff_result(registry, ref)["message"]
        return OldSupervisor(ref, old, turn + 1).wait_close(message, offer.get("old_prompts", []))
    except hc.ERRORS as e:
        failure = e if isinstance(e, hc.Failure) else hc.Failure(cause=type(e).__name__)
        failure.data["location"] = location
        raise failure


def history_lines(screen):
    # During start the input field itself may not be recognizable yet.
    lines = screen.replace("\r\n", "\n").split("\n")
    rules = [i for i, line in enumerate(lines) if RULE.fullmatch(line.rstrip(" \xa0"))]
    return lines[:rules[-2]] if len(rules) >= 2 else []


def prompt_hashes(lines):
    return [digest(line.strip()) for line in lines if line.lstrip().startswith("❯")]


def history_issue(screen, message, old_prompts):
    lines = history_lines(screen)
    prompts = prompt_hashes(lines)
    # Scrolling may hide earlier prompts, but should never add a new one.
    new_prompt = prompts and prompts != old_prompts[-len(prompts):]
    # A recap can wrap without indentation. Shell commands and their output lack the ❯ prompt.
    for i in reversed(range(len(lines))):
        line = lines[i].lstrip()
        if line.startswith(("❯", "!", "⎿", "⏺", "●")):
            break
        if line.startswith("※ recap:"):
            del lines[i:]
            break
    while lines and (not lines[-1].strip() or lines[-1].lstrip().startswith("✻")):
        lines.pop()
    expected = "".join(message.split())
    output = ""
    while lines:
        line = lines.pop()
        output = "".join(line.split()) + output
        if line.lstrip().startswith(("⏺", "●")):
            notice = "待っている間の入力は記録していません。新しいタブに同じ内容を書いてください。"
            if output[1:] == expected + notice:
                return "unrecorded_input"
            if output[1:] == expected:
                return "new_prompt" if new_prompt else None
            break
    return "new_prompt" if new_prompt else "last_message"


class OldSupervisor(hc.Space):
    def __init__(self, me, old, turn):
        self.me, self.old, self.turn = me, old, turn
        self.stable = None

    def owns(self, t):
        if hc.ref(t) != self.old or t["labels"].get("mgr.kind") != "supervisor":
            return False
        return t["state"] == "finished" or (
            wake.cli(t) == "claude" and not hc.at_shell(t) and t["turn"] == self.turn
            and t["status_ms"] == self.stable)

    def wait_reason(self, t, message, old_prompts):
        status = hc.status(t)
        require(status not in ("blocked", "error"), status)
        require(type(t["turn"]) is int, "read_failed")
        require(t["turn"] <= self.turn, "turn")
        if status not in ("idle", "done"):
            return "status"
        if t["turn"] < self.turn:
            return "turn_pending"
        self.stable = t.get("status_ms")
        if type(self.stable) is not int or not self.owns(t):
            return "identity"
        result = hc.execute("hc", "read", t["address"])
        if result.returncode:
            return "read_failed"
        screen = result.stdout.decode()
        issue = history_issue(screen, message, old_prompts)
        if issue:
            return issue
        state = input_state(screen, t["address"])
        return None if state in ("empty", "suggestion") else "input_" + state

    def wait_close(self, message, old_prompts):
        hc.DEADLINE = time.monotonic() + CLOSE_WAIT
        reason = "read_failed"
        while hc.remaining():
            previous = self.stable
            try:
                t = live(self.old)
                if not t:
                    return dict(result="gone")
                reason = self.wait_reason(t, message, old_prompts)
            except hc.Failure as e:
                if e.data.get("cause") in ("blocked", "error", "turn", "identity"):
                    raise
                # A deadline-limited get/read may not finish the last observation.
                if not hc.remaining():
                    break
                reason = "read_failed"
            except hc.ERRORS:
                reason = "read_failed"
            if reason:
                self.stable = None
            elif self.stable == previous and hc.remaining():
                return self.close(t)
            time.sleep(min(1, hc.remaining()))
        raise hc.Failure("timeout", cause=reason or "stability")


def handoff(args, root=None):
    action = args.action
    if action == "start":
        return offer_handoff(root, args.file)
    me = caller()
    ref = hc.ref(me)
    registry = registry_snapshot(locked=True)
    offer = registry.get("handoff") or {}
    state = offer.get("state")
    if action != "accept" or state != "offered":
        require(me["state"] == "live" and hc.inside(me.get("pid")), "outside")
    if action == "status":
        require(ref in (registry.get("ref"), offer.get("old_ref"), offer.get("successor_ref")), "not_supervisor")
        return handoff_result(registry, ref)
    require(offer, "no_handoff")
    if action == "cancel":
        require(ref == offer["old_ref"], "not_owner")
        if state == "offered":
            offer.update(state="cancelled", reason="cancel")
            write(CURRENT, registry)
        return handoff_result(registry, ref, failed=state == "accepted")
    require(ref == offer["successor_ref"], "not_successor")
    accepted = state == "accepted" and registry.get("ref") == ref
    if state != "offered" and not (accepted and action in ("show", "accept")):
        return handoff_result(registry, ref, failed=True)
    if action == "show":
        record = load(HANDOFF, {})
        require(record.get("at") == offer["at"], "bad_record")
        return dict(handoff_result(registry, ref), body=record["body"])
    if action == "reject":
        require(args.reason.strip())
        offer.update(state="rejected", reason=args.reason)
        write(CURRENT, registry)
    elif not accepted:
        require(registry["ref"] == offer["old_ref"], "bad_record")
        hc.DEADLINE = offer.get("deadline", hc.DEADLINE)
        try:
            register(root, me, registry, accepting=True)
        except hc.ERRORS:
            if not expired(offer):
                raise
            return handoff_result(registry_snapshot(locked=True), ref, failed=True)
    return handoff_result(registry, ref)


def receiver(space):
    return STATE / "receivers" / (space.sid + ".json")


def guard_path(space, ref):
    return STATE / "receivers" / (space.sid + "." + ref + ".lock")


def waiter_alive(space, ref):
    guard = guard_path(space, ref)
    try:
        with guard.open("r") as fd:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def outdated(space):
    lease = load(receiver(space))
    return bool(lease and lease.get("code") != CODE and waiter_alive(space, lease["ref"]))


def replaceable(previous, lease, manager, alive):
    """Time a stopped Claude manager whose only live activity is an old waiter.

    Kept apart from the idle signature: a supervisor wait from before the
    update resets that signature on every poll."""
    if (not alive or not lease or lease.get("stop") or lease["ref"] != hc.ref(manager) or lease.get("code") == CODE
            or hc.status(manager) != "working" or not finished_reply(manager)):
        return None
    key = [hc.ref(manager), manager["turn"], manager.get("status_ms"), lease.get("token")]
    return previous if previous and previous["key"] == key else dict(key=key, since=stamp())


def fresh(lease, ref):
    return bool(lease and ref and lease["ref"] == ref and not lease.get("stop")
                and 0 <= age(lease["at"]) <= 90)


def terminal_state(space):
    members = space.members()
    if not space.path.exists():
        require(not members, "missing_record")
        return None, False, []
    data = hc.record(space.path)
    manager = live(data["manager_ref"])
    offer = data.get("handoff") or {}
    handoff = offer.get("state") == "offered"
    if not manager:
        successor = live(offer["successor_ref"]) if handoff else None
        if successor:
            require(space.owns(successor) and successor["labels"]["mgr.kind"] == "manager", "identity")
        return None, bool(successor), []
    require(space.owns(manager) and manager["labels"]["mgr.kind"] == "manager", "identity")
    if hc.at_shell(manager):
        return None, handoff, []
    return manager, handoff, members


def finished_reply(manager):
    if not manager or hc.at_shell(manager):
        return False
    if hc.status(manager) in ("idle", "done"):
        return True
    msg = manager["status"].get("msg") if manager.get("status") else None
    return (hc.status(manager) == "working" and wake.cli(manager) == "claude" and isinstance(msg, str)
            and re.fullmatch(r"[0-9]+ shells? still running", msg) is not None)


class Unasked:
    """One observation clock shared by wait, watch and status under the state lock."""

    def __init__(self, space):
        self.path = STATE / "unasked" / (space.sid + ".json")
        self.data = load(self.path, {})
        self.stage = 0

    def interrupt(self, *, unknown=False):
        # A failed read suspends the alert until the same stop is confirmed.
        # Observing work resume invalidates it even if we missed earlier polls.
        fields = ("since", "last") if unknown else ("since", "last", "remote_since")
        if any(key in self.data for key in fields):
            for key in fields:
                self.data.pop(key, None)
            write(self.path, self.data)
        self.stage = 0

    def observe(self, items, manager, members, excluded, minutes):
        self.stage = 0
        active = next((d for d in items if d["state"] in ("received", "accepted")), None)
        if not active or corrections_waiting(items) or any(pending(d) for d in items if d["state"] in OPEN) or outstanding(items):
            if self.data:
                self.path.unlink(missing_ok=True)
                self.data = {}
            return
        key = [active["id"], active["state"], len(active["questions"]), len(active["history"])]
        if self.data and self.data["key"] != key:
            self.path.unlink(missing_ok=True)
            self.data = {}
        if not manager or members is None:
            self.interrupt(unknown=members is None)
            return
        personas = [t for t in members if t["labels"]["mgr.kind"] == "persona"]
        if (excluded or not finished_reply(manager)
                or any(hc.status(t) in ("blocked", "error") for t in members)
                or any(hc.status(t) not in ("idle", "done") or type(t.get("turn")) is not int
                       or t["turn"] < 0 for t in personas)):
            self.interrupt()
            return
        workers = sorted([hc.ref(t), t["turn"]] for t in personas)
        if self.data.get("manager") != hc.ref(manager) or self.data.get("workers") != workers:
            queued = self.data.get("queued") if self.data.get("manager") == hc.ref(manager) else None
            self.data = dict(key=key, manager=hc.ref(manager), workers=workers)
            if queued:
                self.data["queued"] = queued
        now = stamp()
        if self.data.get("turn") != manager.get("turn"):
            self.data.pop("remote_since", None)
            self.data["since"] = now
        elif not 0 <= age(self.data.get("last")) <= 90:
            self.data["since"] = now
        self.data.update(last=now, turn=manager.get("turn"))
        write(self.path, self.data)
        elapsed = age(self.data["since"])
        self.stage = int(elapsed >= minutes * 60) + int(elapsed >= minutes * 120)

    def remote_due(self):
        # A gap resets the observation clock, not an alert already issued
        # for this same stop. Only a fresh eligible observation can use it.
        return self.stage == 2 or bool(self.data.get("remote_since") and self.data.get("since"))

    def summary(self):
        if self.stage or self.remote_due():
            return dict(id=self.data["key"][0], since=self.data.get("remote_since", self.data["since"]))

    def queued_for(self, ref):
        return self.data.get("manager") == ref and bool(self.data.get("queued")) and not self.data.get("local")

    def manager_event(self, ref, *, wake, collect):
        if self.data.get("manager") != ref or self.data.get("local"):
            return
        # The queued turn itself makes the manager working. A change to the
        # directive or a new question already invalidated the saved event.
        if self.data.get("queued"):
            if not collect:
                return
        elif not self.stage:
            return
        self.data.pop("queued", None)
        self.data["queued" if wake else "local"] = stamp()
        write(self.path, self.data)
        return dict(event="unasked", id=self.data["key"][0], question_id=None)

    def cancel_queue(self):
        self.data.pop("queued")
        write(self.path, self.data)

    def supervisor_event(self, project, *, consume):
        if self.remote_due() and not self.data.get("remote"):
            self.data.setdefault("remote_since", self.data["since"])
            if consume:
                self.data["remote"] = stamp()
            write(self.path, self.data)
            return {"kind": "unasked", "project": project, "from": None, "to": self.data["key"][0]}


def observe_stall(previous, items, manager, members, offered, minutes):
    """Measure how long the directives and their workers have not advanced.

    The manager's own turns and wording do not count as progress. Gaps are
    harmless because work finished meanwhile changes a turn or the history."""
    active = idle_candidates(items)
    personas = [t for t in members if t["labels"]["mgr.kind"] == "persona"]
    if (not active or not manager or offered or any(hc.status(t) in ("blocked", "error") for t in members)
            or any(hc.status(t) == "working" and not finished_reply(t) for t in personas)):
        return None
    key = [hc.ref(manager), [[d["id"], d["state"], len(d["questions"]), len(d["history"])] for d in active],
           sorted([hc.ref(t), t["turn"]] for t in personas)]
    data = previous if previous and previous["key"] == key else dict(key=key, since=stamp())
    data["due"] = age(data["since"]) >= 6 * minutes * 60
    return data


def classify(manager, offered, states, directives, receiving, stopped):
    if offered:
        return "handoff"
    if not manager:
        return "absent"
    if {"blocked", "error"}.intersection([hc.status(manager), *states]):
        return "attention"
    active = occupying(directives)
    if any(d["state"] == "question" for d in active):
        return "question"
    if active:
        return "in_progress"
    if "working" in states:
        return "busy"
    if receiving:
        return "ready"
    return "lapsed" if stopped else "busy"


def observation_path(space):
    return STATE / "observations" / (space.sid + ".json")


def wait_started(space):
    path = observation_path(space)
    data = load(path, {})
    if data:
        data.pop("sent", None)
        data.update(signature=None, idle_at=None, read=None)
        write(path, data)


SGR = re.compile(r"\x1b\[([0-9;]*)m")
RULE = re.compile(r"─{3,}")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
TAIL = re.compile(
    r"\x1b(?:\[(?:([0-9]+);([0-9]+)H|>?[0-9;]*m|[=><][0-9;]*u"
    r"|\?(?:25|2026)[hl]|[0-9]+ q)|\(B|\][^\x00-\x1f\x7f-\x9f]*(?:\x07|\x1b\\))"
)


def final_cursor(footer):
    # Before the first non-SGR control, the footer may still contain text.
    pos = 0
    while match := CONTROL.search(footer, pos):
        if match[0] == "\n":
            pos = match.end()
        elif sgr := SGR.match(footer, match.start()):
            pos = sgr.end()
        else:
            pos = match.start()
            break
    else:
        return None

    cursor = None
    while pos < len(footer):
        control = TAIL.match(footer, pos)
        if not control:
            return None
        if control[1]:
            cursor = int(control[1]), int(control[2])
        pos = control.end()
    return cursor


def input_lines(screen, *, observed=False):
    lines = screen.replace("\r\n", "\n").split("\n")
    plain = [SGR.sub("", line) if observed else line for line in lines]
    # The terminal can restore the cursor directly after the bottom rule.
    if observed:
        plain[-1] = CONTROL.split(plain[-1], 1)[0]
    rules = [i for i, line in enumerate(plain) if RULE.fullmatch(line.rstrip(" \xa0"))]
    if len(rules) < 2:
        return None
    top, bottom = rules[-2:]
    field = plain[top+1:bottom]
    if (plain[top].rstrip(" \xa0") != plain[bottom].rstrip(" \xa0")
            or not field or not re.match(r"❯(?:[ \xa0]|$)", field[0])
            or any(line and not re.match(r"[ \xa0]{2}", line) for line in field[1:])
            or any(CONTROL.search(line) for line in field)):
        return None
    cursor = final_cursor("\n".join(lines[bottom:])) if observed else None
    return [line.rstrip(" \xa0") for line in field], lines[top+1:bottom], top + 2, cursor


def observe(address):
    deadline = time.monotonic() + 3
    with subprocess.Popen(["hc", "attach", "--observe", address], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            data = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                if not select.select([proc.stdout], [], [], min(.3, remaining))[0]:
                    if time.monotonic() >= deadline or proc.poll() not in (None, 0):
                        return None
                    break
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    if proc.wait(timeout=max(0, deadline-time.monotonic())):
                        return None
                    break
                data.extend(chunk)
            return data.decode()
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


def gray_index(index):
    if index < 16:
        return index == 8
    if index < 232:
        # The six neutral cells of the 6x6x6 cube are 43 indices apart.
        return index in (59, 102, 145)
    return 64 <= 8 + 10 * (index - 232) <= 192


def style(params, dim, gray, reverse):
    codes = iter(int(n or 0) for n in params.split(";"))
    for code in codes:
        if code == 0:
            dim = gray = reverse = False
        elif code in (2, 22):
            dim = code == 2
        elif code in (7, 27):
            reverse = code == 7
        elif code in (38, 48, 58):
            mode = next(codes)
            if mode == 5:
                neutral = gray_index(next(codes))
            elif mode == 2:
                r, g, b = next(codes), next(codes), next(codes)
                neutral = r == g == b and 64 <= r <= 192
            else:
                raise ValueError
            if code == 38:
                gray = neutral
        elif 30 <= code <= 39 or 90 <= code <= 97:
            gray = code == 90
    return dim, gray, reverse


def input_state(screen, address):
    field = input_lines(screen)
    if not field:
        return "unknown"
    plain, _, row, _ = field
    try:
        frame = observe(address)
        colored = input_lines(frame, observed=True) if frame else None
        if not colored or colored[0] != plain or colored[3] is None:
            return "unknown"
        at_start = colored[3] == (row, 3)
        if not "".join(plain)[1:].strip():
            return "empty" if len(plain) == 1 and at_start else "unknown"
        dim = gray = reverse = False
        prompt = True
        cursor = False
        colors = []
        for line in colored[1]:
            pos = 0
            while pos < len(line):
                match = SGR.match(line, pos)
                if match:
                    dim, gray, reverse = style(match[1], dim, gray, reverse)
                    pos = match.end()
                    continue
                char = line[pos]
                pos += 1
                if ord(char) < 32 or 127 <= ord(char) <= 159:
                    return "unknown"
                if char.isspace():
                    continue
                if prompt:
                    prompt = False
                elif reverse and not cursor:
                    cursor = True
                else:
                    colors.append(dim or gray)
        if not colors or not all(colors):
            return "draft"
        return "suggestion" if at_start else "unknown"
    except (OSError, ValueError, StopIteration, subprocess.TimeoutExpired):
        return "unknown"


class Observation:
    replace = False

    def __init__(self, space, items, minutes, sample=None):
        self.space = space
        self.path = observation_path(space)
        self.data = load(self.path, {})
        self.manager = None
        self.working = None
        self.reference = None
        self.can_wake = False
        self.assignable = False
        self.wake_failed = False
        self.unasked = Unasked(space)
        try:
            t, offered, members = sample or terminal_state(space)
            states = [hc.status(m) for m in members if m["labels"]["mgr.kind"] == "persona"
                      or hc.status(m) in ("blocked", "error")]
            self.working = states.count("working")
            self.manager = t
            self.reference = hc.ref(t) if t else None
            lease = load(receiver(space))
            running = bool(self.reference and waiter_alive(space, self.reference))
            receiving = fresh(lease, self.reference) and running
            on_hold = bool(outstanding(filter(held, items)))
            answered = (bool(corrections_waiting(items)) or bool(outstanding(d for d in items if not held(d)))
                        or (on_hold and not running))
            unreceived = any(d["state"] == "sent" for d in items)
            if receiving and lease.get("code") != CODE and (answered or unreceived):
                receiving = False
            signature = [self.reference, t["turn"], t.get("status_ms")] if t else None
            if not t or hc.status(t) not in ("idle", "done") or receiving:
                signature = None
            if not signature or self.data.get("signature") != signature:
                self.data.update(signature=signature, idle_at=stamp() if signature else None, read=None)
            stopped = signature is not None and age(self.data["idle_at"]) >= 120
            state = classify(t, offered, states, items, receiving and not lease.get("answers"), stopped)
            self.unasked.observe(items, t, members, offered or (receiving and lease.get("answers")), minutes)
            first_stall_poll = "stall" not in self.data
            self.data["stall"] = observe_stall(self.data.get("stall"), items, t, members, offered, minutes)
            stall = self.data["stall"]
            remote = self.unasked.data.get("remote")
            # The stall clock spans manager turns. Only suppress unasked for
            # the finished reply covered by a stalled notification.
            if stall and not finished_reply(t):
                stall.pop("covered_turn", None)
            # An older watch may have consumed unasked before our first poll
            # or between polls.
            if (stall and remote and (first_stall_poll or remote >= stall["since"])
                    and self.unasked.data["key"] in stall["key"][1]
                    and self.unasked.data.get("manager") == self.reference
                    and self.unasked.data.get("workers") == stall["key"][2]):
                stall["notified"] = True
            # A live waiter owns the only PR polling slot even when its
            # heartbeat expires. A held answer can only prompt a restart.
            lapsed = state == "lapsed" and not (on_hold and running)
            eligible = stopped and (
                self.unasked.remote_due() or (answered and state in ("busy", "question", "lapsed", "in_progress"))
                or (not self.working and (lapsed or (state in ("in_progress", "question") and unreceived))))
            self.wake_failed = eligible and self.data.get("sent") == self.reference
            self.can_wake = eligible and not self.wake_failed
            old = replaceable(self.data.get("old_wait"), lease, t, running) if t else None
            self.data["old_wait"] = old
            if old and not lease.get("token"):
                self.wake_failed = True
            elif (old and age(old["since"]) >= 120 and state in ("ready", "busy", "question", "lapsed", "in_progress")
                    and (answered or not (self.working or lease.get("answers")))):
                # Its process ending starts a turn. Nothing is typed, so a
                # draft or an open prompt in the terminal is left alone.
                self.replace = True
                self.answered = answered
                self.can_wake = True
            self.assignable = state == "ready" or (
                state in ("in_progress", "question") and accepting(items)
                and (not running or (bool(lease) and lease.get("code") == CODE and not lease.get("answers"))))
        except hc.ERRORS:
            state = "unknown"
            self.unasked.interrupt(unknown=True)
            self.data.update(signature=None, read=None)
        if self.data.get("state") != state or self.data.get("manager") != self.reference:
            self.data.update(state=state, since=stamp(), manager=self.reference)
        self.state = state
        write(self.path, self.data)

    def stalled(self):
        stall = self.data.get("stall")
        if self.state != "unknown" and stall and stall["due"]:
            return dict(ids=[row[0] for row in stall["key"][1]], since=stall["since"])

    def supervisor_event(self, project, *, consume):
        stall = self.data.get("stall")
        if (stall and self.manager and stall.get("covered_turn") == self.manager["turn"]
                and self.unasked.data.get("key") in stall["key"][1]):
            return
        event = self.unasked.supervisor_event(project, consume=consume)
        if event:
            if consume and stall and self.unasked.data["key"] in stall["key"][1]:
                stall["notified"] = True
                write(self.path, self.data)
            return event
        return self.stall_event(project, consume=consume)

    def stall_event(self, project, *, consume):
        found = self.stalled()
        if found and not self.data["stall"].get("notified"):
            if consume:
                self.data["stall"]["notified"] = True
                if finished_reply(self.manager):
                    self.data["stall"]["covered_turn"] = self.manager["turn"]
                write(self.path, self.data)
            return {"kind": "stalled", "project": project, "from": None, "to": found["ids"]}

    def screen(self):
        require(self.manager and self.state != "unknown", "not_available")
        t = self.manager
        result = hc.execute("hc", "read", t["address"])
        require(not result.returncode, "read_failed")
        screen = result.stdout.decode()
        if wake.cli(t) == "codex":
            return screen, [self.data.get("signature"), None, "not_needed"]
        token = [self.data.get("signature"), digest(screen), input_state(screen, t["address"])]
        return screen, token

    def read(self):
        screen, token = self.screen()
        self.data["read"] = token if self.can_wake else None
        write(self.path, self.data)
        return dict(ref=self.reference, turn=self.manager["turn"], screen=screen, input=token[2])

    def wake(self, turn):
        require(self.can_wake and turn == self.manager["turn"], "not_lapsed")
        app = wake.cli(self.manager)
        require(app != "unknown", "unknown_cli")
        if self.replace:
            return self.replace_wait()
        if app == "codex":
            data = wake.lookup(self.space, self.reference)
            token = [self.data.get("signature"), None, "not_needed"]
        else:
            _, token = self.screen()
            require(token[2] in ("empty", "suggestion"), "input_" + token[2])
        require(self.data.get("read") == token, "screen_changed")
        t = live(self.reference)
        require(t and wake.cli(t) == app and not hc.at_shell(t) and t["turn"] == turn and hc.status(t) in ("idle", "done")
                and t.get("status_ms") == self.manager.get("status_ms")
                and t.get("labels") == self.manager.get("labels"), "changed")
        require(not PAUSE.exists(), "paused")
        with wake.send_slot(self.reference) if app == "codex" else nullcontext():
            self.data.update(sent=self.reference, read=None)
            write(self.path, self.data)
            if app == "codex":
                if not wake.queue(data, WAKE):
                    raise hc.Failure("wake_failed", 3, cause="wake_failed")
                return lambda: wake.remote_result(t)
        try:
            return hc.send(t, WAKE)
        except hc.Failure as exc:
            if exc.data["result"] in ("not_sent", "rejected"):
                self.data.pop("sent")
                write(self.path, self.data)
            raise

    def replace_wait(self):
        before = self.manager
        t, offered, members = terminal_state(self.space)
        path = receiver(self.space)
        lease = load(path)
        old = self.data["old_wait"]
        require(t and not offered and t["labels"] == before["labels"]
                and replaceable(old, lease, t, waiter_alive(self.space, self.reference)) is old
                and not any(hc.status(m) in ("blocked", "error") for m in members)
                and (self.answered or not any(m["labels"]["mgr.kind"] == "persona" and hc.status(m) == "working"
                                              for m in members)), "changed")
        require(not PAUSE.exists(), "paused")
        # Every released waiter exits when its token is gone from the record.
        write(path, dict(lease, token=None))

        def confirm():
            end = time.monotonic() + 45
            # A successor can take the guard before the next poll.
            while waiter_alive(self.space, self.reference) and not load(path, {}).get("token"):
                if time.monotonic() >= end:
                    raise hc.Failure("wake_failed", 3, cause="wake_failed")
                time.sleep(.5)
            return dict(result="replaced", turn_before=before["turn"])
        return confirm


def start(space, launch):
    if space.path.exists():
        handoff = hc.record(space.path).get("handoff") or {}
        if handoff.get("state") == "offered":
            require(not live(handoff["successor_ref"]), "offered")
    with hc.common_lock():
        name = space.next_name(space.managers())
        t = space.launch(name, "manager", space.root, llm.command("mgr", **launch))
        hc.save(space.path, dict(manager_ref=hc.ref(t)))
    return dict(ref=hc.ref(t), **launch)
