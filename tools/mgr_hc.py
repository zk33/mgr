import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import threading

ROLES = {
    "spec-analyst": "spec", "developer-frontend": "fe", "developer-backend": "be",
    "developer-infra": "inf", "designer": "ds", "reviewer": "rv", "qa": "qa",
    "llm-expert": "llm", "researcher": "rs", "audio-expert": "au",
    "technical-writer": "doc",
}
BASE = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "mgr"
NUMBER = BASE / "persona-number"
MANAGER_HINT = "mgr-hc adopt を実行するか、mgr-hc で開いたタブから始めてください"
LOCAL_ADDRESS = re.compile(r"t[0-9a-z]+")
REF = re.compile(LOCAL_ADDRESS.pattern + r"@[0-9]+")
READY, DECISION, UI = 60, 540, 10
# Each invocation handles one command. Its budget includes startup and all subprocesses.
DEADLINE = float("inf")


MONITOR = None
_local = threading.local()


class TerminalGone(Exception):
    """Must propagate through best-effort status and fetch handlers."""


@contextmanager
def checking_terminal():
    _local.checking = True
    try:
        yield
    finally:
        _local.checking = False


def checkpoint():
    if MONITOR and not getattr(_local, "checking", False):
        MONITOR.checkpoint()


def remaining():
    return max(0, DEADLINE - time.monotonic())


class Failure(Exception):
    def __init__(self, result="unknown", rc=3, **details):
        self.rc = rc
        self.data = dict(result=result, **details)


class DeliveryUnknown(Failure):
    """hc send ran but its reply did not confirm delivery."""


def execute(*args, timeout=40):
    checkpoint()
    if not getattr(_local, "checking", False):
        timeout = min(timeout, remaining())
    if not timeout:
        raise Failure("timeout")
    try:
        if not MONITOR or getattr(_local, "checking", False) or timeout <= 8:
            return subprocess.run(args, capture_output=True, timeout=timeout)
        end = time.monotonic() + timeout
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                while True:
                    try:
                        out, err = proc.communicate(timeout=min(6, max(0, end - time.monotonic())))
                        return subprocess.CompletedProcess(args, proc.returncode, out, err)
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= end:
                            raise
                        checkpoint()
            finally:
                if proc.poll() is None:
                    proc.kill()
    except (OSError, ValueError):
        raise Failure("execution_failed") from None
    except subprocess.TimeoutExpired:
        raise Failure() from None


def request(*args, timeout=40):
    p = execute(*args, timeout=timeout)
    if p.returncode:
        try:
            error = json.loads(p.stderr or p.stdout)["error"]
            reason = error["kind"]
            if (args[:2] == ("hc", "send") and p.returncode == 5 and reason == "unavailable"
                    and error.get("message") == f"{args[2]} is still starting: its output has not settled"
                    and error.get("hint") == f"nothing was typed; check hc read {args[2]}, then retry"):
                raise Failure("not_sent", 1, cause="starting")
        except (ValueError, TypeError, KeyError):
            reason = "unknown"
        if args == ("herdr-app", "ls") and p.returncode == 2:
            raise Failure("no_app", 1)
        raise Failure(cause=reason)
    try:
        value = json.loads(p.stdout)
        if isinstance(value, dict):
            return value
    except ValueError:
        pass
    raise Failure()


def hc(*args, timeout=40):
    return request("hc", *args, "--json", timeout=timeout)


def app(action, **fields):
    return request("herdr-app", "do", action, json.dumps(fields))


def app_spaces(timeout=40):
    if not shutil.which("herdr-app"):
        raise Failure("no_app", 1)
    return request("herdr-app", "ls", timeout=timeout)["spaces"]


def unnamed_tab():
    try:
        app_spaces()
    except Failure as e:
        if e.data["result"] == "no_app":
            return None
    except (KeyError, TypeError):
        pass
    return False


def identity(directory, *, require_git=False):
    here = Path(directory).resolve()
    p = execute("git", "-C", here, "rev-parse", "--path-format=absolute",
                "--git-common-dir", "--show-toplevel")
    if p.returncode:
        if require_git:
            raise Failure("rejected", 1, cause="not_git")
        common = repo = root = here
        title = here.name
    else:
        common, root = (Path(s).resolve() for s in p.stdout.decode().splitlines())
        repo = common.parent
        title = repo.name + "/" + ("main" if root == repo else root.name)
    digest = hashlib.sha256(os.fsencode(common) + b"\0" + os.fsencode(root)).hexdigest()[:10]

    def sanitize(name):
        return re.sub("[^a-zA-Z0-9._]+", "-", name).strip("-.")
    prefix, project = sanitize(root.name) or "wt", sanitize(repo.name)
    if project and prefix != project and not prefix.startswith(project + "-"):
        prefix = project + "-" + prefix
    return str(root), "mgr-" + prefix[:29].rstrip("-.") + "-" + digest, title


@contextmanager
def file_lock(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a") as fd:
        if DEADLINE == float("inf") and not MONITOR:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    checkpoint()
                    if not remaining():
                        raise Failure("timeout")
                    time.sleep(min(.05, remaining()))
        yield


def common_lock():
    return file_lock(BASE / "lock")


def save(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        try:
            json.dump(value, f)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def record(path):
    try:
        data = json.loads(path.read_text())
        manager_ref = data["manager_ref"]
        if not REF.fullmatch(manager_ref):
            raise Failure("bad_record")
        h = data.get("handoff")
        if h is not None:
            if (h["state"] not in ("offered", "accepted", "cancelled", "rejected")
                    or not REF.fullmatch(h["old_ref"]) or not REF.fullmatch(h["successor_ref"])
                    or h["old_ref"] == h["successor_ref"]
                    or (h["state"] == "offered" and h["old_ref"] != manager_ref)):
                raise Failure("bad_record")
        return data
    except (ValueError, KeyError, TypeError, AttributeError, FileNotFoundError):
        raise Failure("bad_record") from None


def ref(t):
    return f"{t['address']}@{t['created_ms']}"


def status(t):
    return (t.get("status") or {}).get("state")


def get(address, timeout=40):
    if MONITOR and address == MONITOR.address and not getattr(_local, "checking", False):
        return MONITOR.check()
    t = hc("get", address, timeout=timeout)
    if t.get("address") != address:
        raise Failure("rejected", 1, cause="identity")
    if not REF.fullmatch(ref(t)) or t["state"] not in ("live", "finished"):
        raise Failure()
    # A plain tab has no terminal name, so its manager name lives in a label.
    t["name"] = (t.get("labels") or {}).get("mgr.name") or t.get("name")
    return t


def space_id(labels):
    # Terminals started before mgr.space existed only have herdr.space.
    return labels.get("mgr.space", labels.get("herdr.space"))


def at_shell(t):
    front = t.get("foreground") or {}
    return (front.get("pid") is not None and front["pid"] == t.get("pid")
            and front.get("name") in ("sh", "bash", "zsh", "fish"))


def inside(pid, *, strict=False):
    """Whether this process descends from the terminal's own program."""
    try:
        proc = execute("ps", "-axo", "pid=,ppid=", timeout=4 if strict else 40)
        if proc.returncode:
            raise Failure()
        parents = dict(map(int, row.split()) for row in proc.stdout.splitlines())
    except (Failure, ValueError):
        if strict:
            raise
        return False
    current = os.getpid()
    if strict and current not in parents:
        raise Failure()
    while current:
        current = parents.pop(current, None)
        if current and current == pid:
            return True
    return False


def listing(label=None):
    rows = hc("ls", *(["--label", label] if label else []))["terminals"]
    if not isinstance(rows, list):
        raise Failure()
    return [t for t in rows if "/" not in t["address"] and t["state"] == "live"]


def allocate():
    try:
        rows = listing("mgr.kind=persona")
    except (Failure, KeyError, TypeError):
        raise Failure("listing_failed", 1)
    used = {int(m[1]) for t in rows
            if (m := re.match(r"^[a-z]+([1-9][0-9]?)-", t.get("name") or ""))}
    try:
        last = json.loads(NUMBER.read_text())
        if type(last) != int or not 1 <= last <= 99:
            raise ValueError
    except (FileNotFoundError, ValueError):
        last = max(used, default=0)
    for offset in range(99):
        n = (last + offset) % 99 + 1
        if n not in used:
            save(NUMBER, n)
            return n
    raise Failure("full", 1)


class Space:
    def __init__(self, root, sid, title, me=None, place=None):
        self.root, self.sid, self.title, self.me = root, sid, title, me
        self.path = BASE / "manager" / (sid + ".json")
        # The app keeps herdr.space up to date when a tab moves.
        self.place = place or sid

    @classmethod
    def current(cls, *, with_title=True):
        address = os.getenv("HC_TERMINAL_ID", "")
        denied = Failure("not_manager", 1, hint=MANAGER_HINT)
        if not LOCAL_ADDRESS.fullmatch(address):
            raise denied
        try:
            me = get(address)
        except Failure as e:
            if e.data.get("cause") == "not_found":
                raise denied
            raise
        labels = me.get("labels") or {}
        sid, root = space_id(labels), labels.get("mgr.root")
        if (me["state"] != "live" or labels.get("mgr.kind") != "manager"
                or not re.fullmatch("[A-Za-z0-9._-]+", sid or "")
                or not root or not os.path.isabs(root)):
            raise denied
        title = identity(root)[2] if with_title else None
        return cls(root, sid, title, ref(me), labels.get("herdr.space"))

    def space_lock(self):
        return file_lock(self.path.with_suffix(".lock"))

    def authorize(self, operation=None):
        data = record(self.path)
        if data["manager_ref"] != self.me:
            raise Failure("not_manager", 1, hint=MANAGER_HINT)
        if operation in ("spawn", "send", "close") and (data.get("handoff") or {}).get("state") == "offered":
            result = "not_sent" if operation == "send" else "rejected"
            raise Failure(result, 1, cause="offered")
        return data

    def owns(self, t):
        labels = t.get("labels") or {}
        return (space_id(labels) == self.sid and labels.get("mgr.root") == self.root
                and labels.get("mgr.kind") in ("manager", "persona"))

    def target(self, target, finished=False, timeout=40):
        if not REF.fullmatch(target) or target == self.me:
            raise Failure("rejected", 1, cause="identity")
        try:
            t = get(target.split("@")[0], timeout)
        except Failure as e:
            if e.data.get("cause") == "not_found":
                raise Failure("rejected", 1, cause="identity")
            raise
        if ref(t) != target or not self.owns(t) or (not finished and t["state"] != "live"):
            raise Failure("rejected", 1, cause="identity")
        return t

    def members(self):
        live = []
        for row in listing("mgr.root=" + self.root):
            t = get(row["address"])
            if t["state"] == "live" and self.owns(t):
                live.append(t)
        return live

    def managers(self):
        return {ref(t): t for t in self.members() if t["labels"]["mgr.kind"] == "manager"}

    def base_name(self):
        return ("mgr-" + (re.sub("[^a-z0-9-]", "-", Path(self.root).name.lower()) or "wt"))[:32]

    def next_name(self, managers):
        base = self.base_name()
        digest = "-" + self.sid.rsplit("-", 1)[-1][:4]
        names = [t["name"] for t in managers.values()]
        def generation(name):
            if name in (base, base[:32-len(digest)] + digest):
                return 1
            match = re.search(r"-g([0-9]+)$", name)
            return int(match[1]) if match else 1
        gen = max(map(generation, names), default=0) + 1
        suffix = f"-g{gen}" if gen > 1 else ""
        plain = base[:32-len(suffix)] + suffix
        taken = {row.get("name") for row in listing()}
        taken |= {get(row["address"])["name"] for row in listing("mgr.kind=manager")}
        if plain in taken or any(re.sub(r"-g[0-9]+$", "", n).endswith(digest) for n in names):
            suffix = digest + suffix
        return base[:32-len(suffix)] + suffix

    def command(self, name, kind, cwd, argv):
        labels = {"herdr.space": self.place, "herdr.tab": self.sid + "." + name, "mgr.space": self.sid,
                  "mgr.root": self.root, "mgr.kind": kind}
        cmd = ["hc", "run", "--bg", "--no-parent", "--name", name, "--cwd", cwd, "--json"]
        for key, value in labels.items():
            cmd.extend(["--label", key + "=" + value])
        if argv:
            cmd.extend(["--", *argv])
        return cmd, labels

    def launch(self, name, kind, cwd, argv):
        cmd, labels = self.command(name, kind, cwd, argv)
        try:
            address = request(*cmd)["address"]
        except Failure as e:
            if e.data.get("cause") == "name_taken" and kind == "persona":
                raise Failure("name_taken", 1, name=name)
            raise
        if not LOCAL_ADDRESS.fullmatch(address):
            raise Failure()
        t = get(address)
        if t["name"] != name or not labels.items() <= t["labels"].items():
            raise Failure()
        return t

    def choose(self, preview=False):
        managers = self.managers()
        try:
            data = record(self.path)
        except Failure:
            if len(managers) > 1:
                raise Failure("ambiguous", refs=list(managers), hint="manager を確認してください")
            data = {}
            if managers:
                data["manager_ref"] = next(iter(managers))
                if not preview:
                    save(self.path, data)
        if data.get("manager_ref") in managers:
            return managers[data["manager_ref"]]
        h = data.get("handoff") or {}
        if h.get("state") == "offered":
            if h["successor_ref"] in managers:
                return managers[h["successor_ref"]]
            h.update(state="cancelled", reason="exited")
            if not preview:
                save(self.path, data)
        with nullcontext() if preview else common_lock():
            name = self.next_name(managers)
            if preview:
                cmd, labels = self.command(name, "manager", self.root, [])
                return dict(name=name, labels=labels, command=cmd)
            t = self.launch(name, "manager", self.root, [])
        data["manager_ref"] = ref(t)
        save(self.path, data)
        return t

    def adopt(self, me):
        if me["labels"].get("mgr.kind") == "manager" and me["labels"].get("mgr.root") != self.root:
            raise Failure("rejected", 1, cause="other_repository", root=me["labels"].get("mgr.root"))
        self.me = ref(me)
        with self.space_lock():
            others = self.managers()
            others.pop(self.me, None)
            try:
                data = record(self.path)
                holders = [data["manager_ref"]]
            except Failure:
                data, holders = {}, list(others)
            h = data.get("handoff") or {}
            if h.get("state") == "offered" and (
                    self.me in (h["old_ref"], h["successor_ref"]) or h["successor_ref"] in others):
                raise Failure("rejected", 1, cause="offered")
            for holder in holders:
                if holder in others and not at_shell(others[holder]):
                    raise Failure("rejected", 1, cause="exists", name=others[holder]["name"], ref=holder,
                                  hint="mgr-hc")
            if data.get("manager_ref") != self.me or not self.owns(me):
                with common_lock():
                    name = me["name"] or self.next_name(others)
                    labels = {"mgr.space": self.sid, "mgr.root": self.root,
                              "mgr.kind": "manager", "mgr.name": name}
                    if "herdr.space" not in me["labels"]:
                        labels.update({"herdr.space": self.sid, "herdr.tab": self.sid + "." + name})
                    hc("label", me["address"], *(k + "=" + v for k, v in labels.items()))
                me = get(me["address"])
                if me["state"] != "live" or ref(me) != self.me or not labels.items() <= me["labels"].items():
                    raise Failure()
                save(self.path, dict(manager_ref=self.me, handoff=None))
        return 0, dict(name=me["name"], ref=self.me)

    def shown(self, timeout=40):
        shown = {}
        for space in app_spaces(timeout):
            if space.get("machine"):
                continue
            for tab in space["tabs"]:
                for pane in tab["terminals"]:
                    address = pane["terminal"]
                    shown[address] = (space, tab) if address not in shown else None
        return {a: location for a, location in shown.items() if location is not None}

    def sync(self, terms):
        results = [dict(name=t["name"], ref=ref(t), tab_named=False) for t in terms]
        end = time.monotonic() + UI
        try:
            shown = {}
            while time.monotonic() < end:
                try:
                    shown = self.shown(max(.001, end - time.monotonic()))
                except Failure:
                    if shown and time.monotonic() >= end:
                        break
                    raise
                if all(t["address"] in shown for t in terms):
                    break
                time.sleep(min(.15, remaining(), max(0, end - time.monotonic())))
            if any(s["id"] == self.sid and s["name"] != self.title for s, _ in shown.values()):
                app("space.rename", id=self.sid, name=self.title)
            for t in terms:
                tab = shown.get(t["address"], (None, {}))[1]
                if tab and tab["id"] == self.sid + "." + t["name"] and tab["name"] != t["name"]:
                    app("tab.rename", id=tab["id"], name=t["name"])
            shown = self.shown()
            for t, result in zip(terms, results):
                if t["address"] in shown:
                    space, tab = shown[t["address"]]
                    tab_ok = tab["id"] != self.sid + "." + t["name"] or tab["name"] == t["name"]
                    space_ok = space["id"] != self.sid or space["name"] == self.title
                    result.update(space=space["name"], tab=tab["name"], tab_named=tab_ok and space_ok)
            rc = 0 if all(r["tab_named"] for r in results) else 3
            return rc, results, shown
        except Failure as e:
            if e.data["result"] == "no_app":
                return 0, [dict(r, tab_named=None) for r in results], {}
            return e.rc, results, {}
        except (KeyError, TypeError):
            return 3, results, {}

    def panes(self, address, timeout=40, pane=None):
        return [p["pane"] for space in app_spaces(timeout) if not space.get("machine")
                for tab in space["tabs"] for p in tab["terminals"]
                if p["terminal"] == address or (pane is not None and p["pane"] == pane)]

    def check_close(self, t, discard_error):
        if "mgr.name" in t["labels"]:
            raise Failure("rejected", 1, cause="user_tab")
        if discard_error is not None and t["labels"]["mgr.kind"] != "persona":
            raise Failure("rejected", 1, cause="identity")
        allowed = ("error",) if discard_error is not None else ("idle", "done")
        if status(t) not in allowed:
            raise Failure("rejected", 1, cause="status")

    def close(self, t, discard_error=None):
        self.check_close(t, discard_error)
        address = t["address"]
        try:
            panes = self.panes(address)
        except Failure as e:
            if e.data["result"] != "no_app":
                raise Failure("rejected", 1, cause="check_failed")
            panes = None
        if panes is not None and (len(panes) != 1 or not panes[0]):
            raise Failure("rejected", 1, cause="pane_count")
        current = self.target(ref(t))
        self.check_close(current, discard_error)
        if current["turn"] != t["turn"] or current["labels"]["mgr.kind"] != t["labels"]["mgr.kind"]:
            raise Failure("rejected", 1, cause="identity")
        checks = dict(finished=False, pane_gone=None if panes is None else False, removed=False)
        end = time.monotonic() + UI
        try:
            if panes is None:
                hc("kill", address, timeout=UI)
            else:
                request("herdr-app", "do", "pane.close", "--pane", panes[0], timeout=UI)
            while time.monotonic() < end:
                current = self.target(ref(t), True, max(.001, end - time.monotonic()))
                checks["finished"] = current["state"] == "finished"
                if panes is not None:
                    checks["pane_gone"] = not self.panes(address, max(.001, end - time.monotonic()), panes[0])
                if checks["finished"] and (panes is None or checks["pane_gone"]):
                    hc("rm", address)
                    try:
                        get(address)
                    except Failure as e:
                        if e.data.get("cause") == "not_found":
                            return dict(checks, result="closed", removed=True)
                    break
                time.sleep(.15)
        except (Failure, KeyError, TypeError):
            pass
        raise Failure("unverified", **checks)

    def handoff_info(self, data):
        h = data.get("handoff") or {}
        if self.me not in (h.get("old_ref"), h.get("successor_ref")):
            h = dict(state="none", old_ref=None, successor_ref=None)
        return dict(h, successor_name=h.get("successor_name"), manager_ref=data["manager_ref"], you_are_manager=self.me == data["manager_ref"])

    def transition(self, args):
        data = record(self.path)
        h = data.get("handoff") or {}
        action = args.action
        state = h.get("state")
        rc = 1
        if action == "status":
            rc = 0
        elif self.me == h.get("successor_ref") and action in ("accept", "reject"):
            if state == "offered":
                if action == "accept":
                    h.update(state="accepted")
                    data["manager_ref"] = self.me
                else:
                    h.update(state="rejected", reason=args.reason)
                save(self.path, data)
                rc = 0
            elif action == "accept" and state == "accepted" and self.me == data["manager_ref"]:
                rc = 0
        elif action == "cancel":
            if state == "offered" and self.me == h["old_ref"]:
                h.update(state="cancelled", reason="cancel")
                save(self.path, data)
                rc = 0
            elif state != "offered" and self.me == data["manager_ref"]:
                rc = 0
        return rc, self.handoff_info(data)

    def start(self, args):
        with self.space_lock():
            data = self.authorize()
            if (data.get("handoff") or {}).get("state") == "offered":
                return 1, dict(self.handoff_info(data), tab_named=unnamed_tab(), cause="pending")
            data["handoff"] = None
            save(self.path, data)
            managers = self.managers()
            with common_lock():
                name = self.next_name(managers)
                t = self.launch(name, "manager", args.cwd, args.argv)
            data["handoff"] = dict(old_ref=self.me, successor_ref=ref(t), state="offered",
                                   reason=None, successor_name=name)
            save(self.path, data)
        _, results, _ = self.sync([t])
        return self.wait_handoff(ref(t), results[0]["tab_named"])

    def wait_handoff(self, successor=None, named=False):
        # A resumed wait must not report the same unresolved prompt again.
        armed = successor is not None
        cause = None
        while True:
            with self.space_lock() if cause == "exited" else nullcontext():
                data = record(self.path)
                h = data.get("handoff") or {}
                if h.get("old_ref") != self.me:
                    return (1 if successor is None else 3), dict(self.handoff_info(data), tab_named=named)
                if successor is None:
                    successor = h["successor_ref"]
                elif successor != h["successor_ref"]:
                    return 3, dict(self.handoff_info(data), tab_named=named)
                if h["state"] == "offered" and cause == "exited":
                    h.update(state="cancelled", reason="exited")
                    save(self.path, data)
                result = dict(self.handoff_info(data), tab_named=named)
                if h["state"] != "offered":
                    return (0 if h["state"] == "accepted" else 1), result
                if cause == "unknown":
                    return 3, result
                if cause or not remaining():
                    return 1, dict(result, cause=cause or "timeout")

            try:
                current = get(successor.split("@")[0])
            except Failure as e:
                if e.data.get("cause") == "not_found":
                    cause = "exited"
                elif remaining():
                    cause = "unknown"
                continue
            if ref(current) != successor or not self.owns(current):
                cause = "unknown"
            elif current["state"] == "finished":
                cause = "exited"
            elif status(current) in ("blocked", "error"):
                if armed:
                    cause = status(current)
            else:
                armed = True
            if cause is None:
                time.sleep(min(.4, remaining()))

    def spawn(self, args):
        with self.space_lock():
            self.authorize("spawn")
            with common_lock():
                name = f"{ROLES[args.role]}{allocate()}-{args.work}"
                t = self.launch(name, "persona", args.cwd, args.argv)
        _, results, _ = self.sync([t])
        end = time.monotonic() + READY
        failure_since = None
        result = dict(results[0], argv=t["argv"], status=None)
        while True:
            try:
                t = self.target(results[0]["ref"], True, max(.001, min(40, end - time.monotonic())))
            except Failure:
                if time.monotonic() >= end:
                    return 1, dict(result, result="timeout")
                return 3, dict(result, result="unknown")
            result["status"] = status(t)
            if t["state"] == "finished":
                return 1, dict(result, result="exited")
            if status(t) in ("idle", "working", "done"):
                return 0, result
            if result["status"] in ("blocked", "error"):
                if os.path.basename(args.argv[0]) != "agy":
                    return 1, result
                # agy の同時起動では一時的な認証待ちが2秒を超えることがある。
                now = time.monotonic()
                if failure_since is None:
                    failure_since = now
                elif now - failure_since >= 5:
                    return 1, result
            else:
                failure_since = None
            if time.monotonic() >= end:
                return 1, dict(result, result="timeout")
            time.sleep(min(.2, max(0, end - time.monotonic())))


def send(t, text):
    if status(t) not in ("idle", "done"):
        raise Failure("not_sent", 1, cause="status", status=status(t))
    turn = t["turn"]
    flags = ["--if", "idle"] if status(t) == "idle" else []
    try:
        reply = request("hc", "send", t["address"], "--json", *flags, "--", text)
        if reply.get("started") is True:
            return dict(result="started", turn_before=turn)
    except Failure as e:
        if e.data["result"] == "not_sent":
            raise
        if e.data["result"] == "execution_failed":
            raise Failure("not_sent", 1, cause="check_failed")
        cause = e.data.get("cause")
        if cause in ("blocked", "status_mismatch"):
            raise Failure("not_sent", 1, cause=cause)
        if cause in ("not_found", "finished"):
            raise Failure("rejected", 1, cause=cause)
    raise DeliveryUnknown(turn_before=turn)


def wait(space, args):
    while True:
        space.authorize()
        t = space.target(args.ref, True)
        state = status(t)
        if t["state"] == "finished":
            raise Failure("exited", 1)
        hint = {}
        if args.after is not None and t["labels"]["mgr.kind"] == "persona":
            hint["cleanup_hint"] = "担当の終了条件を確認し、閉じた結果か残す理由を chat.md に記録してください。"
        if state in ("idle", "done"):
            if args.after is not None and t["turn"] <= args.after:
                raise Failure("no_progress", 1, turn=t["turn"])
            return dict(result="stopped", turn=t["turn"], status=state, **hint)
        if state == "error":
            raise Failure("error", 1, **hint)
        if state in ("blocked", None):
            raise Failure(state or "lost", 1)
        if state != "working":
            raise Failure()
        seconds = min(86400, remaining())
        if seconds <= 0:
            raise Failure("timeout", 1)
        try:
            hc("wait", t["address"], "--timeout", str(seconds), timeout=seconds)
        except Failure:
            time.sleep(min(.1, remaining()))
        if not remaining():
            raise Failure("timeout", 1)


def adopt():
    address = os.getenv("HC_TERMINAL_ID", "")
    if os.getenv("HERDR_PANE_ID") or not LOCAL_ADDRESS.fullmatch(address):
        raise Failure("rejected", 1, cause="not_hc")
    space = Space(*identity(".", require_git=True))
    try:
        me = get(address)
    except Failure as e:
        if e.data.get("cause") == "not_found":
            raise Failure("rejected", 1, cause="not_plain")
        raise
    me["labels"] = me.get("labels") or {}
    if me["state"] != "live" or me["labels"].get("mgr.kind") not in (None, "manager") or me.get("parent"):
        raise Failure("rejected", 1, cause="not_plain")
    if not inside(me.get("pid")):
        raise Failure("rejected", 1, cause="outside")
    return with_answers(space.adopt(me), space)


def startup(preview):
    space = Space(*identity("."))
    isolated = any(k in os.environ for k in ("HC_SESSION", "HC_SOCKET", "HERDR_APP_HOME"))
    opening = headless = False
    try:
        shown = space.shown()
    except Failure as e:
        if e.data["result"] != "no_app":
            raise
        if not isolated and shutil.which("herdr-app") and shutil.which("launchctl"):
            session = execute("launchctl", "managername")
            opening = session.returncode == 0 and session.stdout.strip() == b"Aqua"
        headless = not opening
        shown = {}
    if opening and not preview:
        if execute("open", "-a", "Herdr").returncode:
            raise Failure("no_app", 1)
        end = time.monotonic() + 15
        while time.monotonic() < end:
            try:
                shown = space.shown(max(.001, end - time.monotonic()))
                break
            except Failure:
                time.sleep(.2)
        else:
            raise Failure("no_app", 1)
    with nullcontext() if preview else space.space_lock():
        t = space.choose(preview)
    if not preview:
        space.me = ref(t)
    commands = ["claude", "codex --no-daemon"]
    if headless:
        if preview:
            if "command" in t:
                print(shlex.join(t["command"]))
            else:
                print("hc attach", t["address"])
            return 0, None
        guide = dict(name=t["name"], ref=ref(t), attach="hc attach " + t["address"], commands=commands)
        return with_answers((0, guide), space)
    terms = space.members()
    if preview:
        if opening:
            print("open -a Herdr")
        if "command" in t:
            print(shlex.join(t["command"]))
            terms.append(t)
            sid, tab = t["labels"]["herdr.space"], t["labels"]["herdr.tab"]
        elif opening:
            print("herdr-app ls")
            print("# 起動後に所在を再確認:", t["address"], repr(t["name"]), repr(t["labels"].get("herdr.tab")))
            return 0, None
        elif t["address"] in shown:
            sid, tab = (item["id"] for item in shown[t["address"]])
        else:
            return 3, dict(result="unverified", name=t["name"], ref=ref(t))
        names = {s["id"]: s["name"] for s, _ in shown.values()}
        new = {term["labels"].get("herdr.space") for term in terms if term.get("address") not in shown}
        if (space.sid in names or space.sid in new) and names.get(space.sid) != space.title:
            print(shlex.join(["herdr-app", "do", "space.rename", "--id", space.sid, "--name", space.title]))
        for term in terms:
            key = space.sid + "." + term["name"]
            visible = shown.get(term.get("address"))
            current = visible[1] if visible else {"id": term["labels"].get("herdr.tab")}
            if current["id"] == key and current.get("name") != term["name"]:
                print(shlex.join(["herdr-app", "do", "tab.rename", "--id", key, "--name", term["name"]]))
        print("herdr-app ls")
        print("herdr-app do space.select --id", shlex.quote(sid))
        print("herdr-app do tab.select --id", shlex.quote(tab))
        print("herdr-app status")
        return 0, None
    rc, results, shown = space.sync(terms)
    guide = dict(name=t["name"], ref=ref(t), commands=commands)
    add_answers(guide, space)
    if t["address"] not in shown or not any(r["ref"] == ref(t) for r in results):
        return 3, dict(guide, result="unverified", terminals=results)
    current, target = shown[t["address"]]
    sid, tab = current["id"], target["id"]
    guide["space"] = current["name"]
    try:
        app("space.select", id=sid)
        app("tab.select", id=tab)
        now = request("herdr-app", "status")
        if now.get("space") != sid or now.get("tab") != tab:
            rc = 3
    except Failure:
        rc = 3
    if rc:
        return 3, dict(guide, result="unverified", terminals=results)
    return 0, guide


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, add_help=False, allow_abbrev=False, **kwargs)

    def error(self, message):
        raise Failure("invalid_arguments", 2, message=message)


def parse(argv):
    parser = Parser()
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("sync")
    sub.add_parser("adopt")
    spawn = sub.add_parser("spawn")
    spawn.add_argument("role", choices=ROLES)
    spawn.add_argument("work")
    for op in ("send", "read", "wait", "close"):
        p = sub.add_parser(op)
        p.add_argument("ref")
        if op == "send":
            p.add_argument("--file", type=Path)
            p.add_argument("text", nargs="?")
        if op == "close":
            p.add_argument("--discard-error", metavar="REASON")
        if op == "read":
            p.add_argument("--lines", type=int)
        if op == "wait":
            p.add_argument("--wake", action="store_true")
            p.add_argument("--after", type=int)
            p.add_argument("--timeout", type=float)
    handoff = sub.add_parser("handoff").add_subparsers(dest="action", required=True)
    for op in ("status", "accept", "cancel", "wait"):
        cmd = handoff.add_parser(op)
        if op == "wait":
            cmd.add_argument("--wake", action="store_true")
    handoff.add_parser("reject").add_argument("--reason", required=True)
    start = handoff.add_parser("start")
    for cmd in (start, spawn):
        cmd.add_argument("--cwd", required=True)
    launch = argv[0] == "spawn" or argv[:2] == ["handoff", "start"]
    if launch:
        if "--" not in argv:
            parser.error("missing --")
        i = argv.index("--")
        argv, command = argv[:i], argv[i+1:]
    args = parser.parse_args(argv)
    if launch:
        cli = os.path.basename(command[0]) if command else ""
        options = command[1:command.index("--")] if "--" in command else command[1:]
        allowed = ("claude", "codex", "agy") if args.op == "spawn" else ("claude", "codex")
        if cli not in allowed or (cli == "codex" and "--no-daemon" not in options):
            parser.error("expected claude or codex --no-daemon" + (" or agy" if args.op == "spawn" else ""))
        if args.op == "spawn" and (len(args.work) > 25 or not re.fullmatch(
                r"[a-z0-9]+(?:-[a-z0-9]+)*", args.work) or re.match(r"task-[0-9]", args.work)):
            parser.error("invalid work name")
        if not os.path.isdir(args.cwd):
            parser.error("invalid cwd")
        args.cwd = os.path.abspath(args.cwd)
        args.argv = command
    if args.op == "close" and args.discard_error is not None and not args.discard_error.strip():
        parser.error("missing reason")
    if args.op == "send":
        if (args.file is None) == (args.text is None):
            parser.error("provide TEXT or --file PATH")
        if args.file is not None:
            try:
                args.text = args.file.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as e:
                parser.error(str(e))
        if not args.text or "\0" in args.text:
            parser.error("invalid message")
    for key in ("lines", "timeout", "after"):
        value = getattr(args, key, None)
        if value is not None and not (0 <= value < float("inf") and (key == "after" or value > 0)):
            parser.error("invalid " + key)
    return args


def dispatch(args, space):
    if args.op == "handoff":
        if args.action == "start":
            return space.start(args)
        if args.action == "wait":
            return space.wait_handoff()
        with nullcontext() if args.action == "status" else space.space_lock():
            return space.transition(args)
    if args.op == "spawn":
        return space.spawn(args)
    if args.op == "wait":
        return 0, wait(space, args)
    with space.space_lock() if args.op in ("send", "close") else nullcontext():
        space.authorize(args.op)
        if args.op == "sync":
            return space.sync(space.members())[:2]
        if args.op == "close":
            try:
                return 0, space.close(space.target(args.ref), args.discard_error)
            except ERRORS as e:
                if isinstance(e, Failure) and e.data["result"] in ("rejected", "unverified"):
                    raise
                raise Failure("rejected", 1, cause="check_failed")
        t = space.target(args.ref, args.op == "read")
        if args.op == "send":
            return 0, send(t, args.text)
        flags = ["--lines", str(args.lines)] if args.lines else []
        p = execute("hc", "read", t["address"], *flags)
        if p.returncode:
            raise Failure()
        hint = {}
        add_answers(hint, space)
        sys.stdout.buffer.write(p.stdout)
        if hint:
            if p.stdout and not p.stdout.endswith(b"\n"):
                print()
            print(json.dumps(hint))
        return 0, None


ERRORS = (Failure, OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError)


def add_answers(output, space):
    # Hints are a best-effort read of atomically replaced files. Never wait
    # on the supervisor lock or change a command's success on a bad record.
    try:
        if not space or not (BASE / "supervisor/directives").is_dir():
            return
        import mgr_directives as directives
        space.authorize()
        items = [d for d in directives.records() if d["root"] == space.root]
        ids = [q["id"] for q in directives.outstanding(items) + directives.corrections_waiting(items)]
        if not all(re.fullmatch(r"D-\d{8}-\d+-[QC]\d+", key) for key in ids):
            return
    except (ImportError, RecursionError, *ERRORS):
        return
    if ids:
        if isinstance(output, list):  # sync returns one row per terminal
            for row in output:
                row["answers_waiting"] = ids
        else:
            output["answers_waiting"] = ids


def with_answers(result, space):
    rc, output = result
    if output is not None:
        add_answers(output, space)
    return rc, output


def main(argv):
    global DEADLINE
    started = time.monotonic()
    space = None
    try:
        if not argv or argv == ["--print"]:
            return startup(bool(argv))
        args = parse(argv)
        if args.op == "wait" and args.timeout is not None:
            DEADLINE = started + args.timeout
        elif argv[:2] == ["handoff", "start"]:
            DEADLINE = started + DECISION
        if args.op == "adopt":
            return adopt()
        if getattr(args, "wake", False):
            import mgr_wake
            waiter = mgr_wake.Wait()
            with waiter.monitor():
                space = Space.current()
                result = mgr_wake.wait_for_target(args, space, waiter)
            waiter.confirm()
            return with_answers(result, space)
        space = Space.current()
        return with_answers(dispatch(args, space), space)
    except TerminalGone:
        return 1, dict(result="terminal_gone", cause="terminal_gone")
    except ERRORS as e:
        failure = e if isinstance(e, Failure) else Failure(message=str(e))
        if argv[:1] == ["wait"] and not remaining():
            return with_answers((1, dict(result="timeout")), space)
        if argv[:1] == ["send"] and failure.rc == 3 and not isinstance(e, DeliveryUnknown):
            return with_answers((1, dict(result="not_sent", cause="check_failed")), space)
        if argv[:1] == ["handoff"]:
            info = dict(state="unknown", manager_ref=None, old_ref=None, successor_ref=None,
                        successor_name=None, you_are_manager=None)
            if space:
                try:
                    info = space.handoff_info(record(space.path))
                except ERRORS:
                    pass
            failure.data.update(info)
            if argv[:2] == ["handoff", "start"]:
                failure.data["tab_named"] = unnamed_tab()
        return with_answers((failure.rc, failure.data), space)
