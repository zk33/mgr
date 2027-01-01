"""All CLI invocations use a private PATH and state directory."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import fcntl
import signal
from contextlib import contextmanager
import subprocess
import sys
import tempfile
import time
import unittest

TOOLS = Path(__file__).resolve().parents[1]
FAKE = r'''#!/usr/bin/env python3
import fcntl, json, os, sys, time
from pathlib import Path

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
home = Path.home()
# A barrier outside the database lock lets other commands continue.
pause = os.getenv("PAUSE")
if pause and [tool, *args][:len(pause.split())] == pause.split():
    (home / "paused").touch()
    limit = time.monotonic() + 12
    while not (home / "release").exists() and time.monotonic() < limit:
        time.sleep(.02)
lock = (home / "mutex").open("a")
fcntl.lockf(lock, fcntl.LOCK_EX)
db = home / "world"
w = json.loads(db.read_text())
terms = w["terms"]
with (home / "calls").open("a") as log:
    print(json.dumps([tool] + args), file=log)

def finish(value, rc=0):
    db.write_text(json.dumps(w))
    print(json.dumps(value), file=sys.stderr if rc else sys.stdout)
    sys.exit(rc)

def fail(kind):
    finish({"error":{"kind":kind}}, 1)

def opt(flag):
    return args[args.index(flag)+1]

def set_state(t, state):
    status = None
    if state:
        status = {"state":state}
        app = (t.get("status") or {}).get("app")
        if app:
            status["app"] = app
    if status != t.get("status"):
        t.update(status=status, status_ms=int(time.time()*1000))

if tool == "codex" and args[:1] == ["queue"]:
    if w.get("queue_error"):
        fail("queue_failed")
    if not w.get("queue_stall"):
        target = terms[w.get("queue_target", os.environ["HC_TERMINAL_ID"])]
        target["turn"] += 1
        set_state(target, "working")
    finish({})
if tool == "mgr-notify":
    sys.exit()
if tool == "launchctl":
    print(w.get("session", "Aqua"))
    sys.exit()
if tool == "alerter":
    print("開く")
    sys.exit(0)
if tool == "open":
    w["app"] = True
    finish({})
if tool == "herdr-app":
    if not w.get("app"):
        finish({}, 2)
    if args[:2] == ["do", "pane.focus"]:
        if w.get("focus_hang"):
            time.sleep(30)
        if w.get("delay", 0):
            w["delay"] -= 1
            finish({}, 1)
        finish({})
    if args[0] == "status":
        finish(w["selected"])
    if args[0] == "ls":
        if w.get("views"):
            finish({"spaces":w["views"].pop(0)})
        if "spaces" in w:
            finish({"spaces":w["spaces"]})
        if w.get("block_on_sync"):
            set_state(terms[w["block_on_sync"]], "blocked")
        if w.get("drop_on_sync"):
            w["missing"] = w["drop_on_sync"]
        spaces = {}
        if w.get("delay", 0):
            w["delay"] -= 1
            finish({"spaces":[]})
        for a,t in terms.items():
            if t.get("hidden") or not t.get("labels", {}).get("herdr.tab"):
                continue
            sid = t["labels"]["herdr.space"]
            tab = t["labels"]["herdr.tab"]
            names = w.setdefault("names", {})
            s = spaces.setdefault(sid, dict(id=sid, name=names.get(sid), tabs=[]))
            panes = [dict(terminal=a, pane=a+"p"+str(i)) for i in range(t.get("panes", 1))]
            s["tabs"].append(dict(id=tab, name=names.get(tab), terminals=panes))
        finish({"spaces": list(spaces.values())})
    if args[1] == "pane.close":
        t = terms[opt("--pane").rsplit("p",1)[0]]
        if not w.get("still_live"):
            t["state"] = "finished"
        if not w.get("still_visible"):
            t["hidden"] = True
    else:
        fields = json.loads(args[2])
        if args[1] == "tab.rename" and fields["id"] == w.get("fail_tab"):
            fail("missing")
        if args[1].endswith(".rename") and not w.get("ignore"):
            w.setdefault("names", {})[fields["id"]] = fields["name"]
        if args[1].endswith(".select"):
            w.setdefault("selected", {})[args[1].split(".")[0]] = fields["id"]
    finish({})
if tool != "hc":
    sys.exit(99)
cmd = args[0]
if cmd == "exec":
    if w.get("connection") == "unreachable":
        fail("offline")
    if w.get("local_outbox"):
        os.execv(sys.executable, args[args.index("--")+1:])
    print(w["outbox"], end="", flush=True)
    if w.get("hang"):
        time.sleep(30)
    sys.exit()
if cmd == "ls":
    if "remote" in w:
        finish(dict(terminals=w["remote"], machines=[dict(name="remote-mac",state=w["connection"])]))
    if w.get("ls_error"):
        fail("offline")
    rows = []
    for t in terms.values():
        if "--label" in args:
            k,v = opt("--label").split("=",1)
            if t.get("labels",{}).get(k) != v:
                continue
        row = {k:t[k] for k in ("address","state","name","turn")}
        if t.get("status"):
            row["status"] = t["status"]["state"]
        rows.append(row)
    finish({"terminals":rows})
if cmd == "run":
    if w.get("taken"):
        fail("name_taken")
    w["counter"] += 1
    a = w["addresses"].pop(0) if w.get("addresses") else "t"+str(w["counter"])
    labels = dict(args[i+1].split("=",1) for i,x in enumerate(args) if x=="--label")
    argv = args[args.index("--")+1:] if "--" in args else []
    command = Path(argv[0]).name if argv else "claude"
    app = "claude-code" if command == "claude" else command
    terms[a] = dict(address=a, created_ms=w["counter"], name=opt("--name"), labels=labels,
                    pid=int(os.environ["TEST_PID"]), parent=None, foreground=None, where=None,
                    argv=argv, state=w.get("state","live"), turn=1,
                    status_ms=int(time.time()*1000), status=w.get("status",{"state":"idle","app":app}))
    finish({"address":a})
a = args[1]
if a not in terms or w.get("missing") == a:
    fail("not_found")
t = terms[a]
if cmd == "label":
    if w.get("ignore_label"):
        finish(t)
    t["labels"].update(dict(x.split("=", 1) for x in args[2:] if x != "--json"))
    finish(t)
if cmd == "get":
    if w.get("startup", {}).get(a):
        state = w["startup"][a].pop(0)
        set_state(t, state)
    if w.get("offline") == a:
        fail("offline")
    finish(t)
if cmd == "send":
    result = w.get("send", True)
    if isinstance(result, dict):
        finish({"error":result}, 5)
    if result == "broken":
        print("bad")
        sys.exit()
    if isinstance(result, str):
        fail(result)
    finish({"started":result})
if cmd == "wait":
    if w.get("events"):
        event = w["events"].pop(0)
        if not w["events"]:
            set_state(t, "done")
            t["turn"] = 2
        if event is None:
            finish(None)
        finish({"reason":event})
    finish({"reason":"message"})
if cmd == "read":
    print("body")
    sys.exit()
if cmd == "kill":
    if not w.get("still_live"):
        t["state"] = "finished"
    finish({})
if cmd == "rm":
    del terms[a]
    finish({})
fail("unexpected")
'''


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = dict(HOME=str(self.home), XDG_STATE_HOME=str(self.home / "state"),
                        PATH=f"{self.bin}:/usr/bin:/bin", HC_SESSION="unit", TEST_PID=str(os.getpid()),
                        MGR_NOTIFY_DRYRUN="1", GIT_CONFIG_NOSYSTEM="1",
                        GIT_CEILING_DIRECTORIES=str(self.home.parent))
        (self.bin / "python3").symlink_to(sys.executable)
        for tool in ("launchctl", "hc", "herdr-app", "open", "alerter", "osascript", "zed", "claude", "codex", "agy"):
            p = self.bin / tool
            p.write_text(FAKE)
            p.chmod(0o755)
        self.cli = self.bin / "mgr-hc"
        # Compress only the long internal deadlines, never --timeout.
        self.cli.write_text((TOOLS / "mgr-hc").read_text())
        (self.bin / "mgr_hc.py").write_text((TOOLS / "mgr_hc.py").read_text().replace(
            "READY, DECISION, UI = 60, 540, 10", "READY, DECISION, UI = 10, 4, 1.2"))
        for name in ("mgr_wake.py", "mgr_portfolio.py"):
            (self.bin / name).write_text((TOOLS / name).read_text())
        self.cli.chmod(0o755)
        self.root = self.home / "project"
        self.root.mkdir()
        self.db = self.home / "world"
        self.put(terms={}, counter=0, app=False)
        self.number = self.home / "state/mgr/persona-number"
        self.me = "t1"
        self.s = self.home / "state/mgr/manager"

    def world(self):
        return json.loads(self.db.read_text())

    def put(self, **changes):
        w = self.world() if self.db.exists() else {}
        w.update(changes)
        self.db.write_text(json.dumps(w))

    def calls(self, *prefix):
        path = self.home / "calls"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if r[:len(prefix)] == list(prefix)]

    def invoke(self, *args, rc=0, me=None, cwd=None, raw=False, exe=None):
        p = subprocess.run([exe or self.cli, *args], cwd=cwd or self.root, timeout=35,
                           env=dict(self.env, HC_TERMINAL_ID=me or self.me),
                           text=True, capture_output=True)
        if rc is not None:
            self.assertEqual(p.returncode, rc, (args, p.stdout, p.stderr))
        if raw:
            return p.stdout
        value = json.loads(p.stdout)
        return (p.returncode, value) if rc is None else value

    @contextmanager
    def paused(self, barrier, *args, me="t1"):
        for name in ("paused", "release"):
            (self.home / name).unlink(missing_ok=True)
        proc = subprocess.Popen([self.cli, *args], cwd=self.root, start_new_session=True,
                                env=dict(self.env, HC_TERMINAL_ID=me, PAUSE=barrier),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            limit = time.monotonic() + 8
            while not (self.home / "paused").exists():
                if proc.poll() is not None:
                    self.fail(proc.communicate())
                self.assertLess(time.monotonic(), limit)
                time.sleep(.02)
            yield proc
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
            proc.communicate(timeout=5)

    def boot(self):
        self.put(app=True)
        self.invoke()
        self.put(app=False)
        self.record = next(self.s.glob("*.json"))
        self.sid = self.record.stem

    def term(self, a="t2"):
        return self.world()["terms"][a]

    def edit(self, a="t2", **changes):
        terms = self.world()["terms"]
        if "status" in changes and changes["status"] != terms[a].get("status"):
            changes.setdefault("status_ms", int(time.time()*1000))
        terms[a].update(changes)
        self.put(terms=terms)

    def spawn(self, role="qa", work="test", **kwargs):
        return self.invoke("spawn", role, work, "--cwd", ".", "--", "codex", "--no-daemon", **kwargs)

    def start(self, **kwargs):
        return self.invoke("handoff", "start", "--cwd", ".", "--", "claude", **kwargs)

    def terminal_ref(self, address):
        return f"{address}@{self.term(address)['created_ms']}"

    def offer(self, successor="t2", state="offered"):
        old = self.terminal_ref(self.me)
        h = dict(state=state, old_ref=old, successor_ref=self.terminal_ref(successor))
        self.record.write_text(json.dumps(dict(manager_ref=old, handoff=h)))

    def manager(self):
        a = self.spawn()["ref"].split("@")[0]
        labels = self.term(a)["labels"]
        labels["mgr.kind"] = "manager"
        self.edit(a, labels=labels)
        return a

    def plain(self, address="t1", **changes):
        subprocess.run(["git", "init", "-q"], cwd=self.root, env=self.env, check=True)
        w = self.world()
        w["counter"] += 1
        term = dict(address=address, name=None, created_ms=w["counter"], state="live",
                    turn=1, status_ms=int(time.time()*1000), status={"state":"idle","app":"claude-code"},
                    pid=os.getpid(), parent=None,
                    foreground={"pid":os.getpid()+1, "name":"codex"}, where="Work / Shell",
                    labels={"herdr.space":"work", "herdr.tab":"tab-"+address})
        w["terms"][address] = dict(term, **changes)
        self.put(**w)

    def rejected(self, cause, **kwargs):
        def snapshot():
            return self.world()["terms"], {p:p.read_bytes() for p in self.s.glob("*.json")}
        before = snapshot()
        result = self.invoke("adopt", rc=1, **kwargs)
        self.assertEqual((result["result"], result["cause"]), ("rejected", cause))
        self.assertEqual(snapshot(), before)
        return result

    def test_plain_adopt(self):
        self.plain()
        self.put(app=True, names={"work":"Work", "tab-t1":"Shell"})
        result = self.invoke("adopt")
        path = next(self.s.glob("*.json"))
        self.assertEqual(result, dict(name="mgr-project", ref="t1@1"))
        self.assertEqual(self.term("t1")["labels"], {
            "mgr.space":path.stem, "mgr.root":str(self.root), "mgr.kind":"manager",
            "mgr.name":result["name"], "herdr.space":"work", "herdr.tab":"tab-t1"})
        self.assertEqual(json.loads(path.read_text()), dict(manager_ref="t1@1", handoff=None))
        stamp = path.stat().st_mtime_ns
        self.assertEqual(self.invoke("adopt"), result)
        self.assertEqual(path.stat().st_mtime_ns, stamp)
        self.assertEqual(len(self.calls("hc","label")), 1)
        self.assertFalse(self.calls("herdr-app"))
        self.assertEqual(self.invoke("sync"), [dict(result, space="Work", tab="Shell", tab_named=True)])
        preview = self.invoke("--print", raw=True)
        self.assertIn("space.select --id work", preview)
        self.assertIn("tab.select --id tab-t1", preview)
        self.assertNotIn("rename", preview)
        self.assertEqual(self.invoke()["space"], "Work")
        self.assertEqual(self.world()["selected"], dict(space="work", tab="tab-t1"))
        self.assertFalse(self.calls("herdr-app","do","tab.rename"))
        self.assertFalse(self.calls("herdr-app","do","space.rename"))

    def test_plain_location(self):
        self.plain()
        self.invoke("adopt")

        def view(sid):
            tab = dict(id=sid+"-tab", name="Shell", terminals=[dict(terminal="t1")])
            return [dict(id=sid, name=sid.title(), tabs=[tab])]

        self.put(app=True, spaces=view("other"))
        plan = self.invoke("--print", raw=True)
        self.assertIn("space.select --id other", plan)
        self.assertIn("tab.select --id other-tab", plan)
        self.put(views=[view("first"), view("first"), view("last")])
        self.assertEqual(self.invoke()["space"], "Last")
        self.assertEqual(self.world()["selected"], dict(space="last", tab="last-tab"))

        for spaces in ([], view("one")+view("two")):
            self.put(spaces=spaces)
            self.assertEqual(self.invoke("--print", rc=3)["result"], "unverified")
            self.put(views=[view("first"), view("first"), spaces])
            result = self.invoke(rc=3)
            self.assertEqual(result["result"], "unverified")
            self.assertNotIn("space", result)
        self.assertEqual(len(self.calls("herdr-app","do","space.select")), 1)
        self.assertEqual(len(self.calls("herdr-app","do","tab.select")), 1)

    def test_plain_label_not_applied(self):
        self.plain()
        self.put(ignore_label=True)
        self.invoke("adopt", rc=3)
        self.assertEqual(len(self.calls("hc","label")), 1)
        self.assertFalse(list(self.s.glob("*.json")))

    def test_plain_rejections(self):
        self.plain()
        self.rejected("not_hc", me="other")
        self.env["HERDR_PANE_ID"] = "old"
        self.rejected("not_hc")
        del self.env["HERDR_PANE_ID"]
        self.rejected("not_git", cwd=self.home)
        self.rejected("not_plain", me="t9")
        for patch in (dict(parent="t2"), dict(state="finished"), dict(labels={"mgr.kind":"persona"})):
            self.plain(**patch)
            self.rejected("not_plain")
        self.plain(pid=99999999)
        self.rejected("outside")
        self.plain(labels={"mgr.kind":"manager","mgr.root":"/other"})
        self.assertEqual(self.rejected("other_repository")["root"], "/other")
        self.assertFalse(self.calls("hc","label"))

    def test_plain_takeover(self):
        self.plain()
        self.plain("t2")
        old = self.invoke("adopt")
        self.me = "t2"
        for front in (None, {"name":"codex","pid":os.getpid()}, {"name":"sh","pid":1234567}):
            self.edit("t1", foreground=front)
            self.assertEqual(self.rejected("exists"), dict(old, result="rejected", cause="exists", hint="mgr-hc"))
        path = next(self.s.glob("*.json"))
        path.write_text("{")
        self.rejected("exists")
        path.unlink()
        self.rejected("exists")
        self.edit("t1", foreground={"pid":os.getpid(),"name":"zsh"})
        self.assertEqual(self.invoke("adopt")["name"], "mgr-project-g2")
        self.assertEqual(self.invoke("close", old["ref"], rc=1)["cause"], "user_tab")
        self.assertEqual(self.spawn(me="t1", rc=1)["result"], "not_manager")

    def test_plain_offered(self):
        for a in ("t1","t2","t3"):
            self.plain(a)
        self.invoke("adopt")
        self.record = next(self.s.glob("*.json"))
        self.edit(labels=self.term("t1")["labels"])
        self.offer()
        for a in ("t1","t2","t3"):
            self.rejected("offered", me=a)
        self.edit(state="finished")
        self.rejected("offered")
        self.rejected("exists", me="t3")
        self.edit("t1", state="finished")
        self.invoke("adopt", me="t3")

    def test_plain_race(self):
        self.plain()
        self.plain("t2")
        with ThreadPoolExecutor(2) as pool:
            results = sorted(pool.map(lambda a: self.invoke("adopt", me=a, rc=None), ("t1","t2")))
        self.assertEqual([rc for rc, _ in results], [0,1])
        self.assertEqual(results[1][1]["cause"], "exists")
        self.assertEqual(len(self.calls("hc","label")), 1)

    def test_plain_interrupted(self):
        self.plain(labels={})
        with self.paused("hc get t1", "adopt"):
            self.assertFalse(self.calls("hc","label"))
        with self.paused("hc label", "adopt") as proc:
            self.put(offline="t1")
            (self.home / "release").touch()
            # The next get fails after label has succeeded.
            self.assertEqual(proc.wait(timeout=5), 3)
        self.put(offline=None)
        self.assertFalse(list(self.s.glob("*.json")))
        self.assertEqual(self.spawn(rc=3)["result"], "bad_record")
        result = self.invoke("adopt")
        labels = self.term("t1")["labels"]
        self.assertEqual(labels["herdr.space"], labels["mgr.space"])
        self.assertEqual(labels["herdr.tab"], labels["mgr.space"]+"."+result["name"])
        self.assertIsNone(self.invoke("sync")[0]["tab_named"])

    def test_plain_move(self):
        self.me = "ta"
        self.plain(self.me)
        old = self.invoke("adopt")
        self.put(app=True, addresses=["tb","tc","td"], names={"work":"Work","tab-ta":"Shell"})
        sid = self.term(self.me)["labels"]["mgr.space"]
        first = self.spawn()["ref"]
        labels = self.term(self.me)["labels"]
        labels.update({"herdr.space":"new", "herdr.tab":"moved"})
        self.edit(self.me, labels=labels)
        self.put(names=dict(self.world()["names"], new="New", moved="Moved"))
        self.spawn()
        self.assertEqual(self.invoke("send", first, "hi")["result"], "started")
        self.assertEqual(self.invoke("wait", first)["result"], "stopped")
        places = {r["ref"]:r["space"] for r in self.invoke("sync")}
        self.assertEqual(places, {old["ref"]:"New",first:"Work","tc@3":"New"})
        with self.paused("herdr-app ls","handoff","start","--cwd",".","--","claude",me=self.me) as proc:
            self.invoke("handoff","accept",me="td")
            (self.home/"release").touch()
            stdout, stderr = proc.communicate(timeout=6)
            self.assertEqual(proc.returncode, 0, stderr)
            self.assertEqual(json.loads(stdout)["state"], "accepted")
        for a, place in (("tb","work"),("tc","new"),("td","new")):
            labels = self.term(a)["labels"]
            self.assertEqual((labels["herdr.space"],labels["mgr.space"]), (place,sid))
        self.assertEqual(self.invoke("close",old["ref"],me="td",rc=1)["cause"], "user_tab")
        self.rejected("exists")

    def test_plain_launch_collision(self):
        self.plain()
        first = self.invoke("adopt")
        other = self.home / "other/project"
        other.mkdir(parents=True)
        subprocess.run(["git","init","-q"], cwd=other, env=self.env, check=True)
        second = self.invoke(cwd=other)
        self.assertRegex(second["name"], "^"+first["name"]+"-[a-f0-9]{4}$")

    def test_plain_shared(self):
        self.plain()
        self.plain("ta")
        other = self.home / "other/project"
        other.mkdir(parents=True)
        subprocess.run(["git","init","-q"], cwd=other, env=self.env, check=True)
        self.put(app=True, names={"work":"Work","tab-t1":"One","tab-ta":"Two"})
        own = self.invoke("adopt")
        a = self.spawn()
        self.assertRegex(self.invoke("--print", cwd=other, raw=True), r"--name mgr-project-[a-f0-9]{4}")
        b = self.invoke("adopt", me="ta", cwd=other)
        self.assertRegex(b["name"], r"^mgr-project-[a-f0-9]{4}$")
        target = self.spawn(me="ta", cwd=other)["ref"]
        self.assertEqual({t["ref"] for t in self.invoke("sync")}, {own["ref"],a["ref"]})
        for op in ("send","read","wait","close"):
            args = ["hi"] if op == "send" else []
            self.assertEqual(self.invoke(op,target,*args,rc=1), dict(result="rejected",cause="identity"))
        names = self.world()["names"]
        self.assertEqual([names[k] for k in ("work","tab-t1","tab-ta")], ["Work","One","Two"])

    def test_plain_legacy(self):
        subprocess.run(["git","init","-q"], cwd=self.root, env=self.env, check=True)
        self.boot()
        ref = self.spawn()["ref"]
        for a in ("t1","t2"):
            labels = self.term(a)["labels"]
            del labels["mgr.space"]
            self.edit(a, labels=labels)
        self.invoke("adopt")
        self.assertFalse(self.calls("hc","label"))
        self.assertEqual(len(self.invoke("sync")), 2)
        self.invoke("send", ref, "hi")
        self.spawn()
        self.put(status={"state":"blocked"})
        self.assertEqual(self.start(rc=1)["state"], "offered")
        self.invoke("handoff","accept",me="t4")
        self.invoke("close",ref,me="t4")

    def test_plain_relay(self):
        self.setup_relay()
        tabs = [dict(id=tid,name="",terminals=[dict(terminal="remote-mac/t7")]*n)
                for tid,n in (("mgr-a.manager",1),("plain.manager",1),("mgr-b.manager",2))]
        self.relay_once(app=True, spaces=[dict(id="work",machine="remote-mac",tabs=tabs)])
        self.assertEqual(self.world()["names"], {"remote-mac/mgr-a.manager":"manager"})

    def test_01_launch(self):
        self.boot()
        self.assertFalse(self.number.exists())
        self.put(status={"state":"blocked"})
        self.start(rc=1)
        self.invoke("handoff","cancel")
        self.assertFalse(self.number.exists())
        self.put(status={"state":"working"})
        self.assertFalse(self.spawn()["tab_named"])
        for i, kind in enumerate(("manager", "manager", "persona"), 1):
            t = self.term(f"t{i}")
            self.assertIn("--no-parent", self.calls("hc", "run")[i-1])
            self.assertEqual(t["labels"], {"mgr.kind":kind, "mgr.root":str(self.root),
                             "mgr.space":self.sid, "herdr.space":self.sid, "herdr.tab":self.sid+"."+t["name"]})

    def test_technical_writer_spawn(self):
        self.boot()
        self.assertEqual(self.spawn("technical-writer", "guide")["name"], "doc1-guide")
        self.assertEqual(self.spawn("qa", "guide")["name"], "qa2-guide")

    def test_02_arguments(self):
        self.boot()
        for role, work, cli in (("manager","job","claude"), ("bad","job","claude"),
                                ("qa","X","claude"), ("qa","x"*26,"claude"),
                                ("qa","job","codex"), ("qa","job","/bin/codex"),
                                ("qa","job","sh")):
            self.invoke("spawn", role, work, "--cwd", ".", "--", cli, rc=2)
        self.invoke("--session", "old", rc=2)
        self.edit("t1", labels={})
        self.spawn(rc=1)
        self.assertFalse(self.number.exists())

    def test_03_failure(self):
        self.boot()
        for st in ({"state":"blocked"}, None):
            self.put(status=st)
            self.spawn(rc=1)
        self.put(taken=True)
        self.assertEqual(self.spawn(rc=1)["result"], "name_taken")
        self.assertEqual(len(self.calls("hc", "run")), 4)
        self.assertEqual(self.number.read_text().strip(), "3")
        self.put(app=True, taken=False, status={"state":"idle"}, block_on_sync="t4")
        self.assertEqual(self.spawn(rc=1)["status"], "blocked")
        self.assertEqual(len(self.calls("hc", "run")), 5)
        self.assertFalse([c for c in self.calls("hc") if c[1] in ("keys","send","kill")])

    def other(self):
        other = self.home / "other"
        other.mkdir()
        self.put(app=True)
        a = self.invoke(cwd=other)["ref"].split("@")[0]
        self.put(app=False)
        return a

    def test_04_sequence(self):
        self.boot()
        for role, prefix in (("spec-analyst","spec1"), ("developer-frontend","fe2"), ("reviewer","rv3")):
            self.assertEqual(self.spawn(role)["name"], prefix+"-test")
        self.assertEqual(self.spawn(work="other", me=self.other())["name"], "qa4-other")

    def test_05_parallel(self):
        self.boot()
        other = self.other()
        def launch(i):
            return self.spawn(("qa","reviewer")[i%2], f"job-{i}", me=other if i%3 else "t1")
        with ThreadPoolExecutor(10) as pool:
            names = [t["name"] for t in pool.map(launch, range(10))]
        self.assertEqual({int(re.search("[0-9]+", n)[0]) for n in names}, set(range(1,11)))

    def test_06_wrap(self):
        self.boot()
        self.spawn()
        self.edit(state="finished")
        self.assertEqual(self.spawn()["name"], "qa2-test")
        self.number.write_text("99")
        self.assertEqual(self.spawn()["name"], "qa1-test")
        self.number.write_text("99")
        self.assertEqual(self.spawn()["name"], "qa3-test")
        self.number.unlink()
        self.assertEqual(self.spawn()["name"], "qa4-test")
        self.number.write_text("broken")
        self.assertEqual(self.spawn()["name"], "qa5-test")
        self.put(ls_error=True)
        self.spawn(rc=1)
        terms = self.world()["terms"]
        for i in range(1,100):
            a = f"t{100+i}"
            terms[a] = dict(self.term(), address=a, name=f"rv{i}-full", state="live")
        self.put(terms=terms, ls_error=False)
        self.assertEqual(self.spawn(rc=1)["result"], "full")

    def test_07_identity(self):
        self.boot()
        self.spawn()
        labels = self.term()["labels"]
        self.edit(state="finished")
        self.number.write_text("99")
        self.assertEqual(self.spawn()["ref"], "t3@3")
        self.assertEqual(self.term()["name"], self.term("t3")["name"])
        self.assertEqual(self.invoke("wait","t2@2",rc=1)["result"], "exited")
        for op in ("send","close"):
            args = ["hi"] if op == "send" else []
            self.invoke(op,"t2@2",*args,rc=1)
        self.edit(state="live")
        for target, patch in (("t2@3",{}), ("t1@1",{}), ("remote/t2@2",{}),
                              ("t2@2",{"mgr.space":"other"}), ("t2@2",{"mgr.root":None}),
                              ("t2@2",{"mgr.kind":None}), ("t3@2",{})):
            self.edit(labels={k:v for k,v in {**labels,**patch}.items() if v})
            for op in ("read","send","wait","close"):
                args = ["hello"] if op == "send" else []
                response = self.invoke(op,target,*args,rc=1)
                self.assertEqual(response,dict(result="rejected",cause="identity"))
        for op in ("send","read","rm","wait"):
            self.assertFalse(self.calls("hc",op))
        self.assertFalse(self.calls("herdr-app","do","pane.close"))

    def test_08_send(self):
        self.boot()
        target = self.spawn()["ref"]
        path = self.home / "message"
        for body in (None, b"", bytes([255])):
            if body is not None:
                path.write_bytes(body)
            self.invoke("send",target,"--file",str(path),rc=2)
        for offline in ("t1", "t2", None):
            self.put(offline=offline)
            if offline is None:
                original = self.record.read_bytes()
                self.record.write_text("bad")
            self.assertEqual(self.invoke("send",target,"hi",rc=1),
                             dict(result="not_sent",cause="check_failed"))
        self.record.write_bytes(original)
        for state in ("working","blocked","error",None):
            self.edit(status={"state":state} if state else None)
            r = self.invoke("send",target,"hi",rc=1)
            self.assertEqual((r["result"], r["cause"]), ("not_sent","status"))
        self.assertFalse(self.calls("hc","send"))
        for state in ("idle","done"):
            self.edit(status={"state":state})
            self.assertEqual(self.invoke("send",target,"hi")["turn_before"],1)
            self.assertEqual("--if" in self.calls("hc","send")[-1], state=="idle")
        for i, response in enumerate((False,None,"broken","offline","blocked","status_mismatch",
                                      "not_found","finished"), 3):
            self.put(send=response)
            result = self.invoke("send",target,"hi",rc=3 if i<7 else 1)
            self.assertEqual(result["result"],"unknown" if i<7 else "not_sent" if i<9 else "rejected")
            self.assertEqual(len(self.calls("hc","send")),i)

    def test_send_starting(self):
        self.boot()
        target = self.spawn()["ref"]
        error = dict(kind="unavailable", message="t2 is still starting: its output has not settled",
                     hint="nothing was typed; check hc read t2, then retry")
        for response in ("unavailable", dict(kind="unavailable", message=error["message"]),
                         dict(error, hint="check hc read t2, then retry"),
                         dict(error, message="t2 is still starting"), dict(error, kind="offline")):
            self.put(send=response)
            self.assertEqual(self.invoke("send",target,"hi",rc=3)["result"], "unknown")
        self.put(send=error)
        self.assertEqual(self.invoke("send",target,"hi",rc=1),
                         dict(result="not_sent",cause="starting"))
        self.assertEqual(len(self.calls("hc","send")), 6)

    def test_wait_queue(self):
        self.boot()
        self.env["CODEX_THREAD_ID"] = "manager-thread"
        self.edit("t1", status=dict(state="done", app="codex"))
        ref = self.spawn()["ref"]
        notice = self.bin / "mgr-notify"
        notice.write_text(FAKE)
        notice.chmod(0o755)
        for state, result in (("done", "stopped"), ("blocked", "blocked"), ("finished", "exited")):
            self.edit(status=dict(state=state), state="finished" if state == "finished" else "live")
            data = self.invoke("wait", ref, "--wake", "--after", "0", rc=int(state != "done"))
            if state == "done":
                self.assertIn(data["cleanup_hint"], self.calls("codex")[-1][-1])
            self.assertEqual(data["result"], result)
            self.assertIn("mgr-hc read " + ref, self.calls("codex")[-1][-1])
        self.put(queue_error=True)
        self.assertEqual(self.invoke("wait", ref, "--wake", rc=3)["result"], "wake_failed")
        self.assertEqual(len(self.calls("mgr-notify", "--type", "confirmation")), 1)
        self.assertEqual(len(self.calls("codex", "queue")), 4)

    def test_target_failures_queue(self):
        self.boot()
        self.env["CODEX_THREAD_ID"] = "manager-thread"
        self.edit("t1", status=dict(state="done", app="codex"))
        ref = self.spawn()["ref"]
        for i, fault in enumerate(("missing", "offline", "malformed"), 1):
            self.put(missing=None, offline=None)
            if fault == "malformed":
                self.edit(status=42)
            else:
                self.put(**{fault: "t2"})
            result = self.invoke("wait", ref, "--wake", rc=1 if fault == "missing" else 3)
            calls = self.calls("codex", "queue")
            self.assertEqual(len(calls), i)
            self.assertIn("result=" + result["result"], calls[-1][-1])
            self.assertIn("cause=", calls[-1][-1])
            cooldown = self.home / "state/mgr/supervisor/wake/t1@1.cooldown"
            self.assertGreater(float(cooldown.read_text()), time.time()+50)
            cooldown.unlink()
        self.record.write_text(json.dumps(dict(manager_ref="t9@9")))
        self.invoke("wait", ref, "--wake", rc=1)
        self.assertEqual(len(self.calls("codex")), 3)

    def test_handoff_queue(self):
        self.boot()
        self.manager()
        self.env["CODEX_THREAD_ID"] = "old-thread"
        self.edit("t1", status=dict(state="working", app="codex"))
        self.assertEqual(self.invoke("handoff", "wait", "--wake", rc=1)["state"], "none")
        self.assertFalse(self.calls("codex"))
        self.assertFalse(self.calls("mgr-notify"))
        for state in ("accepted", "rejected", "cancelled"):
            self.offer(state=state)
            self.invoke("handoff", "wait", "--wake", rc=int(state != "accepted"))
            message = self.calls("codex")[-1][-1]
            self.assertIn("mgr-hc handoff status", message)
            self.assertIn("t2@2", message)
            self.assertIn(state, message)

    def test_handoff_successor_does_not_wake_itself(self):
        self.boot()
        self.manager()
        self.env["CODEX_THREAD_ID"] = "successor-thread"
        self.edit("t1", status=dict(state="done", app="codex"))
        self.edit("t2", status=dict(state="done", app="codex"))
        handoff = dict(state="accepted", old_ref="t2@2", successor_ref="t1@1")
        self.record.write_text(json.dumps(dict(manager_ref="t1@1", handoff=handoff)))
        self.assertEqual(self.invoke("handoff", "wait", "--wake", rc=1)["state"], "accepted")
        self.assertFalse(self.calls("codex"))
        self.assertFalse(self.calls("mgr-notify"))
        self.env["CODEX_THREAD_ID"] = "old-thread"
        self.assertEqual(self.invoke("handoff", "wait", "--wake", me="t2")["state"], "accepted")
        self.assertEqual(len(self.calls("codex", "queue")), 1)

    def test_handoff_lost_during_wait(self):
        self.boot()
        self.manager()
        self.offer()
        self.env["CODEX_THREAD_ID"] = "old-thread"
        self.edit("t1", status=dict(state="done", app="codex"))
        with self.paused("hc get t2", "handoff", "wait", "--wake") as proc:
            lost = time.monotonic()
            self.put(missing="t1")
            (self.home / "release").touch()
            self.assertEqual(json.loads(proc.communicate(timeout=14)[0])["result"], "terminal_gone")
        self.assertFalse(self.calls("codex"))
        self.assertFalse(self.calls("mgr-notify"))
        self.assertLess(time.monotonic() - lost, 30)
        self.put(missing=None)
        self.assertEqual(json.loads(self.record.read_text())["handoff"]["state"], "offered")
        self.offer(state="accepted")
        self.assertEqual(self.invoke("handoff", "wait", "--wake")["state"], "accepted")
        self.assertEqual(len(self.calls("codex", "queue")), 1)

    def test_wait_lost_before_queue(self):
        self.boot()
        self.env["CODEX_THREAD_ID"] = "old-thread"
        self.edit("t1", status=dict(state="done", app="codex"))
        ref = self.spawn()["ref"]
        with self.paused("hc get t2", "wait", ref, "--wake") as proc:
            lost = time.monotonic()
            self.edit("t1", created_ms=99)
            (self.home / "release").touch()
            self.assertEqual(json.loads(proc.communicate(timeout=8)[0])["result"], "terminal_gone")
        self.assertFalse(self.calls("codex"))
        self.assertFalse(self.calls("mgr-notify"))
        self.assertLess(time.monotonic() - lost, 30)
        self.edit("t1", created_ms=1)
        self.assertEqual(self.invoke("wait", ref, "--wake")["result"], "stopped")
        self.assertEqual(len(self.calls("codex", "queue")), 1)

    def test_09_wait(self):
        self.boot()
        ref = self.spawn()["ref"]
        self.assertEqual(self.invoke("wait",ref,"--after","0")["result"],"stopped")
        self.assertEqual(self.invoke("wait",ref,"--after","1",rc=1)["result"],"no_progress")
        self.edit(status=None)
        self.assertEqual(self.invoke("wait",ref,rc=1)["result"],"lost")
        self.edit(status={"state":"working"})
        self.put(events=["timeout","message",None])
        self.invoke("wait",ref,"--after","1")
        self.assertEqual(len(self.calls("hc","wait")),3)
        self.edit(status={"state":"working"})
        before = time.monotonic()
        self.assertEqual(self.invoke("wait",ref,"--timeout","1",rc=1)["result"],"timeout")
        self.assertLess(time.monotonic()-before,2)
        with (self.number.parent/"lock").open("a") as common, self.record.with_suffix(".lock").open("a") as local:
            for lock in (common, local):
                fcntl.flock(lock, fcntl.LOCK_EX)
            before = time.monotonic()
            self.assertEqual(self.invoke("wait",ref,"--timeout","0.5",rc=1)["result"],"timeout")
            self.assertLess(time.monotonic()-before,1.5)
        self.env["PAUSE"] = "hc get t1"
        before = time.monotonic()
        self.assertEqual(self.invoke("wait",ref,"--timeout","0.5",rc=1)["result"],"timeout")
        self.assertLess(time.monotonic()-before,1.5)
        del self.env["PAUSE"]
        self.edit(state="finished")
        self.assertEqual(self.invoke("wait",ref,rc=1)["result"],"exited")
        self.assertEqual(self.invoke("read",ref,raw=True),"body\n")

    def check_headless(self):
        self.env.pop("HC_SESSION")
        plan = self.invoke("--print", raw=True)
        self.assertIn("hc run", plan)
        self.assertNotIn("herdr-app", plan)
        self.assertNotIn("open", plan)
        guide = self.invoke()
        self.assertEqual(guide["attach"], "hc attach t1")
        self.assertNotIn("tab_named", guide)
        self.assertEqual(self.invoke(), guide)
        self.assertIsNone(self.spawn()["tab_named"])
        self.assertEqual([t["tab_named"] for t in self.invoke("sync")], [None, None])
        self.put(status={"state":"blocked"})
        self.assertIsNone(self.start(rc=1)["tab_named"])
        self.assertFalse(self.calls("open"))
        self.assertFalse(self.calls("herdr-app","do"))

    def test_background(self):
        self.put(session="Background")
        self.check_headless()

    def test_missing_app(self):
        (self.bin / "herdr-app").unlink()
        self.check_headless()

    def test_headless_close(self):
        self.boot()
        ref = self.spawn()["ref"]
        self.invoke("close","t2@0",rc=1)
        self.edit(status={"state":"blocked"})
        self.invoke("close",ref,rc=1)
        self.assertFalse(self.calls("hc","kill"))
        self.edit(status={"state":"done"})
        self.put(still_live=True)
        self.assertEqual(self.invoke("close",ref,rc=3)["result"], "unverified")
        self.assertEqual(len(self.calls("hc","kill")), 1)
        self.assertFalse(self.calls("hc","rm"))
        self.put(still_live=False)
        self.assertEqual(self.invoke("close",ref),
                         dict(result="closed",finished=True,pane_gone=None,removed=True))
        self.assertEqual([c[1] for c in self.calls("hc")[-4:]], ["kill","get","rm","get"])

    def test_discard_error(self):
        self.boot()
        ref = self.spawn()["ref"]
        args = ("close", ref, "--discard-error", "調査を取りやめた")
        for state in ("working", "blocked", "idle", "done"):
            self.edit(status=dict(state=state))
            self.assertEqual(self.invoke(*args, rc=1)["cause"], "status")
        self.edit(status=dict(state="error"))
        self.assertIn("cleanup_hint", self.invoke("wait", ref, "--after", "0", rc=1))
        labels = self.term()["labels"]
        self.edit(labels={**labels, "mgr.kind": "manager"})
        self.assertEqual(self.invoke(*args, rc=1)["cause"], "identity")
        self.edit(labels={**labels, "mgr.name": "user"})
        self.assertEqual(self.invoke(*args, rc=1)["cause"], "user_tab")
        self.assertFalse(self.calls("hc", "kill"))
        self.edit(labels=labels)
        self.assertEqual(self.invoke(*args)["result"], "closed")

    def test_10_close(self):
        self.boot()
        ref = self.spawn()["ref"]
        def refused(cause):
            self.assertEqual(self.invoke("close",ref,rc=1), dict(result="rejected",cause=cause))
        self.put(app=True,offline="t2")
        refused("check_failed")
        self.put(offline=None)
        self.offer()
        refused("offered")
        self.offer(state="cancelled")
        for state in ("working","blocked","error",None):
            self.edit(status={"state":state} if state else None)
            refused("status")
        for n in (0,2):
            self.edit(status={"state":"idle"},panes=n)
            refused("pane_count")
        self.assertFalse(self.calls("herdr-app","do","pane.close"))
        for i, live in enumerate((True,False),1):
            self.edit(panes=1,hidden=False,state="live")
            self.put(still_live=live,still_visible=not live)
            result = self.invoke("close",ref,rc=3)
            self.assertEqual(result["finished"],not live)
            self.assertEqual(result["pane_gone"],live)
            self.assertEqual(len(self.calls("herdr-app","do","pane.close")),i)
            self.assertFalse(self.calls("hc","rm"))

        self.edit(hidden=False,state="live")
        self.put(still_live=False,still_visible=False)
        self.assertEqual(self.invoke("close",ref)["result"], "closed")
        calls = self.calls()
        i = calls.index(self.calls("hc","rm")[0])
        self.assertEqual([c[:2] for c in calls[i-3:i+2]], [
            ["herdr-app","do"], ["hc","get"], ["herdr-app","ls"], ["hc","rm"], ["hc","get"]])
        self.assertEqual(calls[i-3][2],"pane.close")
        self.assertNotIn("t2",self.world()["terms"])

    def test_11_decisions(self):
        self.boot()
        self.manager()
        self.manager()
        self.offer()
        pending = self.start(rc=1)
        self.assertEqual((pending["state"], pending["cause"]), ("offered", "pending"))
        self.assertEqual(self.invoke("handoff","cancel")["state"], "cancelled")
        self.put(status={"state":"blocked"})
        self.assertEqual(self.start(rc=1)["cause"], "blocked")
        self.invoke("handoff","cancel")
        self.offer()
        self.invoke("handoff","accept",me="t3",rc=1)
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.invoke,"handoff","accept",me="t2",rc=None)
            b = pool.submit(self.invoke,"handoff","cancel",rc=None)
            self.assertEqual(sorted([a.result()[0],b.result()[0]]),[0,1])
        self.offer()
        self.invoke("handoff","cancel")
        self.invoke("handoff","accept",me="t2",rc=1)
        self.put(app=True,status={"state":"idle"},drop_on_sync="t5")
        missing = self.start(rc=1)
        self.assertEqual((missing["state"],missing["reason"]), ("cancelled","exited"))
        self.put(app=False,missing=None,drop_on_sync=None,state="finished")
        exited = self.start(rc=1)
        self.assertEqual((exited["state"],exited["reason"]), ("cancelled","exited"))
        self.put(state="live",status={"state":"idle"})
        with (self.number.parent/"lock").open("a") as common:
            fcntl.flock(common, fcntl.LOCK_EX)
            start = time.monotonic()
            failed = self.start(rc=3)
            self.assertLess(time.monotonic()-start,5)
            self.assertTrue(failed["you_are_manager"])
            self.assertEqual(failed["state"],"none")

        owner = "t1"
        for state, cause in (("blocked","blocked"),("error","error"),("idle","timeout")):
            self.put(status={"state":state})
            if cause == "timeout":
                # A busy space lock at the notification threshold must not
                # prevent a read-only return or the successor's later accept.
                with self.paused("herdr-app ls","handoff","start","--cwd",".","--","claude",me=owner) as proc:
                    with self.record.with_suffix(".lock").open("a") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                        (self.home/"release").touch()
                        stdout, stderr = proc.communicate(timeout=6)
                        self.assertEqual(proc.returncode,1,stderr)
                        result = json.loads(stdout)
            else:
                result = self.start(me=owner,rc=1)
            self.assertEqual((result["state"],result["cause"]), ("offered",cause))
            self.assertTrue(result["you_are_manager"])
            successor = result["successor_ref"].split("@")[0]
            self.edit(successor,status={"state":"idle"})
            accepted = self.invoke("handoff","accept",me=successor)
            self.assertTrue(accepted["you_are_manager"])
            self.assertEqual(accepted["state"],"accepted")
            self.assertFalse(self.invoke("handoff","status",me=owner)["you_are_manager"])
            owner = successor

    def test_12_interruption(self):
        self.boot()
        start = ("handoff","start","--cwd",".","--","claude")
        def check(new, state, owner):
            info = [self.invoke("handoff","status",me=a) for a in ("t1",new)]
            self.assertEqual({x["state"] for x in info},{state})
            self.assertEqual({x["manager_ref"] for x in info},{self.terminal_ref(owner)})
            self.assertEqual([x["you_are_manager"] for x in info],[owner=="t1",owner==new])

        def failed_retry(owner):
            self.put(taken=True)
            for result in (self.start(me=owner,rc=3), self.invoke("handoff","cancel",me=owner)):
                self.assertEqual(result["state"],"none")
                self.assertTrue(result["you_are_manager"])
                self.assertIsNone(result["successor_name"])
            self.put(taken=False)

        # Interrupt registration, then interrupt the UI phase after each decision.
        with self.paused("hc get t2", *start):
            self.assertIn("t2", self.world()["terms"])
        check("t2","none","t1")
        self.invoke("handoff","accept",me="t2",rc=1)
        self.invoke("handoff","cancel")
        with self.paused("herdr-app ls", *start):
            pass
        check("t3","offered","t1")
        self.invoke("handoff","cancel")
        check("t3","cancelled","t1")
        with self.paused("herdr-app ls", *start):
            self.invoke("handoff","reject","--reason","missing",me="t4")
        check("t4","rejected","t1")
        failed_retry("t1")
        with self.paused("herdr-app ls", *start):
            result = self.invoke("handoff","accept",me="t5")
            self.assertEqual(result["successor_name"],self.term("t5")["name"])
        self.invoke("handoff","accept",me="t5")
        check("t5","accepted","t5")
        self.spawn(rc=1)
        self.invoke("send","t5@5","hi",rc=1)
        self.invoke("close","t5@5",rc=1)
        self.put(app=True,ignore=True)
        self.invoke("sync",me="t5",rc=3)
        check("t5","accepted","t5")
        failed_retry("t5")
        self.assertEqual(self.invoke("close","t1@1",me="t5")["result"],"closed")

    def git(self, cwd, *args):
        return subprocess.check_output(["git","-c","user.name=test","-c","user.email=test@example.invalid",
                                        *args],cwd=cwd,env=self.env,text=True,stderr=subprocess.PIPE).strip()

    def init(self, path):
        path.mkdir(parents=True,exist_ok=True)
        self.git(path,"init","-b","main")
        self.git(path,"commit","--allow-empty","-m","initial")

    def test_13_names(self):
        self.put(app=True)
        name = "Repo_Abc."+"x"*40
        a,b,wt = [self.home/k/name for k in ("a","b","wt")]
        self.init(a)
        self.init(b)
        wt.parent.mkdir()
        self.git(a,"worktree","add","-b","branch",str(wt))
        for path in (a,b,wt):
            r = self.invoke(cwd=path)
            self.assertRegex(r["name"],r"^[a-z0-9-]{1,32}$")
            self.assertEqual(self.invoke(cwd=path)["ref"],r["ref"])
        self.assertEqual(len(list(self.s.glob("*.json"))),3)
        digest = self.term()["labels"]["herdr.space"].split("-")[-1][:4]
        self.assertTrue(self.term()["name"].endswith("-"+digest))
        self.put(app=False,status={"state":"blocked"})
        r = self.start(me="t2",rc=1)
        self.assertTrue(r["successor_name"].endswith("-"+digest+"-g2"))
        self.assertLessEqual(len(r["successor_name"]),32)
        mixed = self.home / "MyRepo"
        mixed.mkdir()
        self.put(app=True,status={"state":"idle"})
        self.assertEqual(self.invoke(cwd=mixed)["name"],"mgr-myrepo")

    def test_14_sync(self):
        self.boot()
        self.spawn()
        self.put(app=True,delay=2)
        self.assertTrue(all(t["tab_named"] for t in self.invoke("sync")))
        self.put(ignore=True,names={})
        self.assertFalse(any(t["tab_named"] for t in self.invoke("sync",rc=3)))

    def test_15_notify(self):
        self.init(self.root)
        self.boot()
        cwd = self.home / "other"
        self.init(cwd)
        for mode in ("label","timeout","failure","missing"):
            if mode == "timeout":
                self.env["PAUSE"] = "hc get t1"
                started = time.monotonic()
            if mode == "failure":
                self.put(missing="t1")
            if mode == "missing":
                self.put(missing=None)
                self.edit("t1",labels={})
            out = self.invoke("--type","completion",exe=TOOLS/"mgr-notify",cwd=cwd,raw=True)
            if mode == "timeout":
                del self.env["PAUSE"]
                self.assertTrue((self.home / "paused").exists())
                # The fake command would otherwise resume after 12 seconds.
                self.assertLess(time.monotonic() - started, 5)
            expected = self.root if mode=="label" else cwd
            self.assertIn(expected.name+"/main",out)
            self.assert_herdr_click(out, expected, "t1")

    def assert_herdr_click(self, out, root, address):
        self.assertIn(f"path: {root}", out.splitlines())
        self.assertIn(f"click-herdr-command: '{self.bin}/herdr-app' 'do' 'pane.focus' "
                      f"'--terminal' '{address}'", out.splitlines())
        self.assertNotIn("click-editor-command:", out)
        self.assertNotIn(str(self.bin / "zed"), out)

    def test_notify_without_app(self):
        (self.bin / "herdr-app").unlink()
        out = self.invoke("--type", "completion", "--repo", "project",
                          exe=TOOLS/"mgr-notify", raw=True)
        self.assertIn(f"click-editor-command: '{self.bin}/zed' '--existing' '{self.root}'",
                      out.splitlines())
        self.assertNotIn("click-herdr-command:", out)

    def setup_notify_worker(self):
        # Run the private worker copy synchronously without contacting launchd.
        for tool, body in {
            "launchctl": """
                if [ "$1" = managername ]; then
                    echo "${SESSION:-Aqua}"
                    exit "${SESSION_RC:-0}"
                fi
                if [ "$1" = submit ]; then
                    for arg in "$@"; do
                        if [ "$arg" = "${FAIL_TITLE:-}" ]; then exit 1; fi
                    done
                    shift 8
                    cd /
                    exec "$@"
                fi""",
            "getconf": 'echo "$HOME"',
        }.items():
            path = self.bin / tool
            path.write_text("#!/bin/bash\n" + body + "\n")
            path.chmod(0o755)
        notify = self.bin / "mgr-notify"
        notify.write_text((TOOLS / "mgr-notify").read_text()
                          .replace("/bin/launchctl", str(self.bin / "launchctl"))
                          .replace("/usr/bin/getconf", str(self.bin / "getconf")))
        notify.chmod(0o755)
        self.env.pop("MGR_NOTIFY_DRYRUN")
        return notify

    def run_notify_worker(self):
        notify = self.setup_notify_worker()
        started = time.monotonic()
        self.invoke("--type", "confirmation", "--repo", "project", me="t1b",
                    exe=notify, raw=True)
        elapsed = time.monotonic() - started
        self.assertEqual(len(self.calls("alerter")), 1)
        self.assertEqual(self.calls("open"), [["open", "-a", "Herdr"]])
        self.assertFalse(self.calls("zed"))
        self.assertFalse(list(self.home.glob("mgr-notify-worker.*")))
        return elapsed

    def test_notify_spacing_failure(self):
        notify = self.setup_notify_worker()
        stamp = self.home / "mgr-notify-alerter.lock"
        calls = self.home / "starts"
        # alerter 自身が失敗しても再送しない。
        (self.bin / "alerter").write_text('#!/bin/bash\necho start >> "$HOME/starts"\nexit 7\n')

        def send_once():
            calls.write_text("")
            self.invoke("--type", "completion", "--title", "mgr test", exe=notify, raw=True)
            self.assertEqual(calls.read_text(), "start\n")

        for bad in (b"bad", b"\xff\x00"):
            with self.subTest(bad=bad):
                stamp.write_bytes(bad)
                send_once()
                self.assertGreater(float(stamp.read_bytes()), 0)
        stamp.unlink()
        stamp.mkdir()
        send_once()
        stamp.rmdir()
        python = self.bin / "python3"
        python.unlink()
        python.write_text("#!/bin/bash\nexit 127\n")
        python.chmod(0o755)
        send_once()

    def test_notify_burst(self):
        notify = self.setup_notify_worker()
        # 起動が近すぎると「開く」を待たずに終了する alerter を模す。
        (self.bin / "alerter").write_text("""#!/usr/bin/env python3
import fcntl, time
from pathlib import Path
path = Path.home() / "starts"
with path.open("a+") as log:
    fcntl.flock(log, fcntl.LOCK_EX)
    log.seek(0)
    starts = log.readlines()
    now = time.clock_gettime(time.CLOCK_MONOTONIC)
    print(now, file=log)
if not starts:
    # 先頭が「開く」を待つ間にも次が起動できること。
    deadline = time.monotonic() + 5
    while len(path.read_text().splitlines()) < 2:
        if time.monotonic() >= deadline:
            raise SystemExit(1)
        time.sleep(.05)
print("@CLOSED" if starts and now - float(starts[-1]) < .7 else "開く")
""")
        def send(address):
            self.invoke("--type", "completion", "--title", "mgr test",
                        "--terminal", address, exe=notify, raw=True)

        addresses = ["test/t1", "test/t2", "test/t3"]
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(send, addresses))
        self.assertEqual(len((self.home / "starts").read_text().splitlines()), 3)
        self.assertCountEqual([call[-1] for call in self.calls("herdr-app")], addresses)

    def test_notify_worker_retry(self):
        self.put(delay=2)
        elapsed = self.run_notify_worker()
        self.assertEqual(self.calls("herdr-app"),
                         [["herdr-app", "do", "pane.focus", "--terminal", "t1b"]] * 3)
        self.assertTrue(1 <= elapsed < 6, elapsed)

    def test_notify_worker_timeout(self):
        self.put(focus_hang=True)
        elapsed = self.run_notify_worker()
        self.assertEqual(len(self.calls("herdr-app")), 1)
        self.assertTrue(15 <= elapsed < 20, elapsed)

    def test_notify_herdr(self):
        self.init(self.root)
        cwd = self.home / "other"
        self.init(cwd)
        self.env.update(HERDR_PANE_ID="w1:p1", HERDR_SESSION="legacy",
                        MGR_HERDR_LAUNCH_SESSION="legacy", MGR_HERDR_LAUNCH_ROOT=str(self.root))
        for terminal, session, expected in [("", "legacy", self.root), ("t1", "legacy", self.root),
                                            ("t1", "different", cwd)]:
            with self.subTest(terminal=terminal, session=session):
                self.me = terminal
                self.env["HERDR_SESSION"] = session
                out = self.invoke("--type", "completion", exe=TOOLS/"mgr-notify", cwd=cwd, raw=True)
                self.assertIn(expected.name + "/main", out)
                self.assertIn(str(expected), next(line for line in out.splitlines()
                                                  if line.startswith("click-editor-command:")))
                self.assertFalse(self.calls("hc"))

    def test_16_preview(self):
        self.env.pop("HC_SESSION")
        for key in ("HC_SESSION","HC_SOCKET","HERDR_APP_HOME"):
            self.env[key] = "unit"
            self.assertNotIn("open", self.invoke("--print",raw=True))
            del self.env[key]
        self.assertFalse(self.calls("open"))
        self.assertFalse(self.s.exists())

        def preview(opening,launch):
            before = len(self.calls())
            records = {p:p.read_bytes() for p in self.s.glob("*.json")}
            plan = self.invoke("--print",raw=True)
            self.assertEqual(records,{p:p.read_bytes() for p in self.s.glob("*.json")})
            for call in self.calls()[before:]:
                self.assertIn(call[:2], [["hc","get"],["hc","ls"],["herdr-app","ls"],["launchctl","managername"]])
            self.assertEqual("open -a Herdr" in plan,opening)
            self.assertEqual("hc run" in plan,launch)
            actual = self.invoke()
            self.assertIn(actual["name"],plan)
            self.assertIn(self.world()["selected"]["tab"],plan)

        preview(True,True)
        preview(False,False)
        self.put(app=False)
        preview(True,False)
        self.put(app=False)
        self.record = next(self.s.glob("*.json"))
        self.manager()
        self.offer()
        self.invoke("handoff","accept",me="t2")
        self.put(app=True)
        preview(False,False)
        self.record.unlink()
        self.assertEqual(self.invoke("--print",rc=3)["result"],"ambiguous")
        self.assertFalse(self.record.exists())

    def test_17_recovery(self):
        self.boot()
        self.put(app=True)
        self.record.unlink()
        self.assertEqual(self.invoke()["ref"],"t1@1")
        self.record.write_text("bad")
        self.assertEqual(self.invoke()["ref"],"t1@1")
        self.put(app=False)
        self.manager()
        self.put(app=True)
        self.record.unlink()
        self.invoke(rc=3)
        self.assertFalse(self.record.exists())
        self.record.write_text("bad")
        self.invoke(rc=3)
        self.assertEqual(self.record.read_text(),"bad")
        self.offer()
        self.invoke("handoff","accept",me="t2")
        self.assertEqual(self.invoke()["ref"],"t2@2")
        self.offer()
        self.edit("t1",state="finished")
        self.assertEqual(self.invoke()["ref"],"t2@2")
        self.edit(state="finished")
        self.assertEqual(self.invoke()["ref"],"t3@3")
        self.assertEqual(json.loads(self.record.read_text())["handoff"]["state"],"cancelled")
        self.edit("t3",state="finished")
        self.record.write_text("bad")
        self.assertEqual(self.invoke()["ref"],"t4@4")
        self.edit("t4",state="finished")
        self.assertEqual(self.invoke()["ref"],"t5@5")


        self.spawn(me="t5")
        self.edit("t6",hidden=True)
        partial = self.invoke(rc=3)
        self.assertEqual(partial["result"],"unverified")
        self.assertIn("claude",partial["commands"])
        named = {row["ref"]:row["tab_named"] for row in partial["terminals"]}
        self.assertTrue(named["t5@5"])
        self.assertFalse(named["t6@6"])
        self.assertEqual(self.world()["selected"]["tab"],self.term("t5")["labels"]["herdr.tab"])

    def test_19_independent_spaces(self):
        # Keep the normal UI timeout so the other space can finish its commands.
        self.cli = TOOLS / "mgr-hc"
        self.boot()
        ref = self.spawn()["ref"]
        other = self.other()
        path = self.s / (self.term(other)["labels"]["herdr.space"] + ".json")
        self.put(app=True)
        for barrier, cmd in (("hc send", ("send",ref,"message")),
                             ("herdr-app do pane.close", ("close",ref)),
                             ("herdr-app ls", ("spawn","qa","job","--cwd",".","--","claude"))):
            with self.paused(barrier, *cmd) as proc:
                target = self.spawn(me=other)["ref"]
                self.invoke("send",target,"message",me=other)
                with ThreadPoolExecutor(1) as pool:
                    future = pool.submit(self.start,me=other)
                    while not future.done():
                        h = json.loads(path.read_text()).get("handoff") or {}
                        if h.get("state") == "offered":
                            other = h["successor_ref"].split("@")[0]
                            self.invoke("handoff","accept",me=other)
                            break
                        time.sleep(.02)
                    self.assertEqual(future.result()["state"],"accepted")
                self.assertIsNone(proc.poll())
                (self.home/"release").touch()
                stdout, stderr = proc.communicate(timeout=6)
                self.assertEqual(proc.returncode,0,(stdout,stderr))

    def test_agy_spawn(self):
        self.boot()
        argv = ["agy", "--model", "gemini-4-carbon", "--effort", "low"]
        self.invoke("handoff", "start", "--cwd", ".", "--", "agy", rc=2)
        # launch reads the terminal once before readiness polling starts.
        self.put(startup={"t2":["blocked", "blocked", "idle"]})
        spawn = ("spawn", "qa", "test", "--cwd", ".", "--", *argv)
        result = self.invoke(*spawn)
        self.assertEqual(result["argv"], argv)
        self.assertEqual(result["status"], "idle")
        for state in ("blocked", "error"):
            self.put(status={"state":state})
            started = time.monotonic()
            result = self.invoke(*spawn, rc=1)
            self.assertGreaterEqual(time.monotonic() - started, 5)
            self.assertEqual(result["status"], state)
            self.assertNotEqual(result.get("result"), "timeout")

    def test_agy_restart_grace_period(self):
        self.boot()
        # 200ms 間隔で計26回の停止を観測するが、途中で状態が消える。
        blocked = ["blocked"] * 13
        self.put(startup={"t2":["blocked", *blocked, None, *blocked, "idle"]})
        result = self.invoke("spawn", "qa", "test", "--cwd", ".", "--", str(self.bin / "agy"))
        self.assertEqual(result["status"], "idle")

    def test_codex_blocked_immediately(self):
        self.boot()
        # 次のポーリングで idle になる前に blocked を返す。
        self.put(startup={"t2":["blocked", "blocked", "idle"]})
        self.assertEqual(self.spawn(rc=1)["status"], "blocked")
        self.assertEqual(self.world()["startup"]["t2"], ["idle"])

    def test_20_agent_options(self):
        for cli, flags in (("claude",["--model","model","--effort","high"]),
                           ("agy",["--model","gemini-4-carbon","--effort","low"]),
                           ("codex",["--no-daemon","-c","check_for_update_on_startup=false",
                                     "-m","model","-c",'model_reasoning_effort="high"'])):
            agent = self.home / cli
            agent.symlink_to(TOOLS/"tests/fixtures/fake-agent.py")
            script = self.home / (cli+".json")
            log = self.home / (cli+".jsonl")
            script.write_text(json.dumps([{"state":"idle"},{"run":["echo","ok"]},{"state":"done"}]))
            out = self.invoke(*flags,script,log,exe=agent,raw=True,me="t1b")
            events = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual({event["terminal"] for event in events},{"t1b"})
            self.assertEqual([events[i]["state"] for i in (0,2)],["idle","done"])
            self.assertEqual(events[1]["stdout"].strip(),"ok")
            self.assertIn("state=idle:app=fake",out)
            self.assertIn("state=done:app=fake",out)

    def test_21_handoff_wait(self):
        self.boot()
        self.manager()
        self.invoke("handoff","wait",rc=1)
        for decision in ("accept","reject","cancel","exit"):
            self.offer()
            self.edit(state="live")
            self.invoke("handoff","wait",me="t2",rc=1)
            with self.paused("hc get t2","handoff","wait") as proc:
                if decision == "exit":
                    self.edit(state="finished")
                elif decision == "reject":
                    self.invoke("handoff","reject","--reason","missing",me="t2")
                else:
                    self.invoke("handoff",decision,me="t2" if decision=="accept" else "t1")
                (self.home/"release").touch()
                stdout, stderr = proc.communicate(timeout=5)
                rc = 0 if decision=="accept" else 1
                self.assertEqual(proc.returncode,rc,stderr)
                expected = {"accept":"accepted","reject":"rejected"}.get(decision,"cancelled")
                self.assertEqual(json.loads(stdout)["state"],expected)
                settled = self.invoke("handoff","wait",rc=rc)
                self.assertEqual(settled["state"],expected)
                self.assertEqual(settled["you_are_manager"],decision!="accept")

        for state in ("blocked","error"):
            self.offer()
            self.edit(state="live",status={"state":state})
            with self.paused("hc get t2","handoff","wait") as proc:
                (self.home/"release").touch()
                # Stay blocked longer than the compressed start limit.
                time.sleep(4.5 if state=="blocked" else 1)
                self.assertIsNone(proc.poll())
                with (self.home/"mutex").open("a") as lock:
                    fcntl.lockf(lock,fcntl.LOCK_EX)
                    self.edit(status={"state":"working"})
                    observed = len(self.calls("hc","get","t2"))
                limit = time.monotonic()+4
                while True:
                    with (self.home/"mutex").open("a") as lock:
                        fcntl.lockf(lock,fcntl.LOCK_EX)
                        if len(self.calls("hc","get","t2")) > observed:
                            self.edit(status={"state":state})
                            break
                    self.assertLess(time.monotonic(),limit)
                    time.sleep(.05)
                stdout, stderr = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode,1,stderr)
                result = json.loads(stdout)
                self.assertEqual((result["state"],result["cause"]),("offered",state))

    def test_22_offered(self):
        self.boot()
        ref = self.spawn()["ref"]
        self.put(app=True,status={"state":"blocked"})
        self.assertEqual(self.start(rc=1)["state"],"offered")
        number = self.number.read_bytes()
        before = len(self.calls())
        refused = dict(result="rejected",cause="offered")
        self.assertEqual(self.spawn(rc=1),refused)
        self.assertEqual(self.invoke("send",ref,"hello",rc=1),dict(result="not_sent",cause="offered"))
        self.assertEqual(self.invoke("close",ref,rc=1),refused)
        self.assertEqual(self.number.read_bytes(),number)
        for call in self.calls()[before:]:
            self.assertNotIn(call[:2], [["hc","run"],["hc","send"]])
            self.assertNotEqual(call[:3],["herdr-app","do","pane.close"])
        self.invoke("sync")
        self.invoke("wait",ref)
        self.assertEqual(self.invoke("read",ref,raw=True),"body\n")
        self.assertEqual(self.invoke("handoff","cancel")["state"],"cancelled")
        self.put(status={"state":"idle"})
        self.spawn()
        self.invoke("send",ref,"hello")
        self.invoke("close",ref)

    def test_23_alphanumeric_addresses(self):
        other = self.home / "other"
        self.init(other)
        self.init(self.root)
        self.put(app=True, addresses=["t19","t1b","t1p","t1q","t1r","t1s","t1z"])
        self.assertEqual(self.invoke(cwd=other)["ref"], "t19@1")
        old = self.invoke()["ref"]
        self.assertEqual(old, "t1b@2")
        self.me = "t1b"
        notice = self.invoke("--type","completion",exe=TOOLS/"mgr-notify",cwd=other,raw=True)
        self.assertIn("project/main",notice)
        self.assert_herdr_click(notice, self.root, "t1b")
        persona = self.spawn()["ref"]
        self.assertEqual(persona, "t1p@3")
        self.assertEqual(self.invoke()["ref"], old)
        self.assertEqual({t["ref"] for t in self.invoke("sync")}, {old, persona})
        self.assertNotIn("hc run",self.invoke("--print",raw=True))
        for invalid in ("machine/t1b", "t1P", "t1p-extra"):
            self.assertEqual(self.invoke("sync",me=invalid,rc=1)["result"],"not_manager")
            self.assertEqual(self.invoke("send",invalid+"@3","hi",rc=1)["cause"], "identity")
            self.assertFalse(self.calls("hc","get",invalid))
            before = self.calls("hc", "get")
            notice = self.invoke("--type", "completion", exe=TOOLS/"mgr-notify",
                                 cwd=other, me=invalid, raw=True)
            self.assertEqual(self.calls("hc", "get"), before)
            self.assertIn("other/main", notice)
            self.assertIn(str(other), next(line for line in notice.splitlines()
                                           if line.startswith("click-editor-command:")))
        for invalid in ("t1p@4", "t1p@3b", "t1p"):
            self.assertEqual(self.invoke("send",invalid,"hi",rc=1)["cause"], "identity")
        self.assertFalse(self.calls("hc","send"))
        self.assertEqual(self.invoke("send",persona,"hi")["result"], "started")
        self.assertEqual(self.invoke("wait",persona)["result"], "stopped")
        self.assertEqual(self.invoke("read",persona,raw=True), "body\n")

        self.put(status={"state":"blocked"})
        self.assertEqual(self.start(rc=1)["successor_ref"], "t1q@4")
        self.assertEqual(self.invoke("handoff","status",me="t1q")["old_ref"],old)
        rejected = self.invoke("handoff","reject","--reason","missing",me="t1q")
        self.assertEqual(rejected["state"],"rejected")
        self.assertEqual(self.start(rc=1)["successor_ref"], "t1r@5")
        self.assertEqual(self.invoke("handoff","cancel")["state"],"cancelled")
        self.invoke("handoff","accept",me="t1r",rc=1)
        offer = self.start(rc=1)
        self.assertEqual((offer["old_ref"],offer["successor_ref"]), (old,"t1s@6"))
        self.put(status={"state":"idle"})
        self.edit("t1s",status={"state":"idle"})
        accepted = self.invoke("handoff","accept",me="t1s")
        self.assertEqual(accepted["manager_ref"], "t1s@6")
        self.assertEqual(self.invoke("handoff","wait")["state"], "accepted")
        self.me = "t1s"
        self.assertEqual(self.invoke()["ref"], "t1s@6")
        self.invoke("close",old)
        self.invoke("send",persona,"follow-up")
        self.invoke("wait",persona)
        self.assertEqual(self.spawn()["ref"], "t1z@7")
        self.invoke("close",persona)
        self.assertNotIn("t1p",self.world()["terms"])

    def test_outbox(self):
        self.put(session="Background")
        path = self.home / "state/mgr/outbox.jsonl"
        plan = self.invoke("--type", "completion", "--repo", "repo", "--message", "preview",
                           exe=TOOLS/"mgr-notify", me="t1b", raw=True)
        for field in ("notifier: outbox", "type: completion", "title: mgr: repo",
                      "message: preview", "address: t1b"):
            self.assertIn(field, plan.splitlines())
        self.assertFalse(path.exists())
        self.env.pop("MGR_NOTIFY_DRYRUN")
        path.parent.mkdir(parents=True)
        path.write_text("0\n" * 100)
        for address in ("t1b", "remote/t1"):
            self.invoke("--type", "completion", "--repo", "repo", "--message", "a\nb",
                        exe=TOOLS/"mgr-notify", me=address, raw=True)
            lines = path.read_text().splitlines()
            self.assertEqual(len(lines), 100)
            item = json.loads(lines[-1])
            self.assertEqual(item["message"], "a\nb")
            self.assertEqual(item["address"], "t1b" if address == "t1b" else None)
        self.assertEqual(lines.count("0"), 98)
        self.assertFalse(self.calls("alerter") or self.calls("osascript"))

    def test_remote_click(self):
        def plan(address):
            return self.invoke("--type", "confirmation", "--title", "remote-mac: repo",
                               "--terminal", address, exe=TOOLS/"mgr-notify", raw=True)
        self.assertIn("'--terminal' 'remote-mac/t7'", plan("remote-mac/t7"))
        for address in ("", "t1", "remote-mac/t7!", "remote-mac/x/t7", "a b/t7", "a/tA"):
            self.assertNotIn("--actions", plan(address))
            self.assertNotIn("click-editor", plan(address))
        (self.bin / "herdr-app").unlink()
        self.assertNotIn("--actions", plan("remote-mac/t7"))

    def setup_relay(self, *, timeout=1):
        self.relay = self.bin / "mgr-notify-relay"
        self.relay.write_text((TOOLS / self.relay.name).read_text().replace("TIMEOUT = 10", f"TIMEOUT = {timeout}"))
        self.relay.chmod(0o755)
        notify = self.bin / "mgr-notify"
        notify.write_text(FAKE)
        notify.chmod(0o755)
        self.remote = dict(address="remote-mac/t7", name="manager", status="blocked")
        self.put(connection="connected", remote=[self.remote], outbox="")

    def test_relay_without_machine(self):
        self.setup_relay()
        result = subprocess.run([self.relay], env=self.env, cwd=self.root, timeout=5,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("MGR_RELAY_MACHINE", result.stderr)
        self.assertEqual(self.calls(), [])

    def relay_once(self, **changes):
        self.env["MGR_RELAY_MACHINE"] = "remote-mac"
        self.put(**changes)
        self.assertEqual(self.invoke(exe=self.relay, raw=True), "")

    def test_relay(self):
        self.setup_relay()
        (self.bin / "herdr-app").unlink()
        text = "$(touch unexpected); ' \n" + "あ"*220
        entries = [json.dumps(dict(id=str(i), type="completion", title="repo", message=text,
                                   address=address)) for i, address in enumerate(
                                       ("t7", "a/t1", "/", "t1 ", "t1!", None))]
        self.relay_once(outbox="broken\n" + "\n".join(entries + entries))
        self.assertTrue(self.calls("hc", "exec", "--on", "remote-mac"))
        notices = self.calls("mgr-notify")
        self.assertEqual(len(notices), 7)
        self.assertEqual(notices[0][3:7], ["--title","remote-mac: repo","--message",text.replace("\n","")[:200]])
        self.assertEqual(notices[0][-2:], ["--terminal","remote-mac/t7"])
        self.assertTrue(all("--terminal" not in n for n in notices[1:-1]))
        self.assertFalse((self.root/"unexpected").exists())
        self.assertIn("blocked", notices[-1])
        self.relay_once(connection="unreachable", remote=[])
        self.relay_once(connection="connected", remote=[self.remote])
        self.assertEqual(self.calls("mgr-notify"), notices)
        for status in ("idle", "error"):
            self.remote["status"] = status
            self.relay_once(remote=[self.remote])
        self.assertEqual(len(self.calls("mgr-notify")), 8)

    def test_relay_outbox_lock(self):
        self.setup_relay()
        path = self.home / ".local/state/mgr/outbox.jsonl"
        path.parent.mkdir(parents=True)
        line = json.dumps(dict(id="sample", type="completion", title="repo", message="done")) + "\n"
        path.write_text(line)
        self.relay_once(local_outbox=True, remote=[])
        self.assertEqual(len(self.calls("mgr-notify")), 1)
        with path.open("r+") as out:
            fcntl.flock(out, fcntl.LOCK_EX)
            out.truncate(0)
            self.relay_once()
            out.write(line)
        self.relay_once()
        self.assertEqual(len(self.calls("mgr-notify")), 1)

    def test_relay_session(self):
        self.setup_relay()
        self.setup_notify_worker()
        (self.bin / "herdr-app").unlink()
        line = json.dumps(dict(id="sample", type="completion", title="repo", message="done"))
        for session, rc in (("Background", "0"), ("Aqua", "1")):
            self.env.update(SESSION=session, SESSION_RC=rc)
            self.relay_once(outbox=line)
            self.assertFalse((self.home / "state/mgr/outbox.jsonl").exists())
            self.assertFalse(self.calls("alerter"))
        self.env["SESSION_RC"] = "0"
        self.relay_once()
        self.assertEqual(len(self.calls("alerter")), 2)

    def test_relay_retry(self):
        # Allow for the one-second gap between consecutive notifications.
        self.setup_relay(timeout=5)
        self.setup_notify_worker()
        (self.bin / "herdr-app").unlink()
        self.env["FAIL_TITLE"] = "remote-mac: manager"
        other = dict(address="remote-mac/t8", name="other", status="error")
        line = json.dumps(dict(id="sample", type="completion", title="manager", message="done"))
        path = self.home / "state/mgr/notify-relay.json"
        self.relay_once(outbox=line, remote=[self.remote, other])
        self.assertEqual(json.loads(path.read_text()), dict(seen=[], stopped=["remote-mac/t8"]))
        self.assertEqual(len(self.calls("alerter")), 1)
        del self.env["FAIL_TITLE"]
        self.relay_once()
        self.assertEqual(json.loads(path.read_text()),
                         dict(seen=["sample"], stopped=["remote-mac/t7", "remote-mac/t8"]))
        self.assertEqual(len(self.calls("alerter")), 3)
        self.relay_once()
        self.assertEqual(len(self.calls("alerter")), 3)
        self.relay_once(outbox="")
        self.assertEqual(json.loads(path.read_text())["seen"], [])

    def test_relay_limits(self):
        self.setup_relay()
        def space(sid, machine="remote-mac", count=1, name="", suffix="manager"):
            tab = dict(id=sid+"."+suffix, name=name, terminals=[dict(terminal="remote-mac/t7")]*count)
            return dict(id=sid, machine=machine, tabs=[tab])
        spaces = [space("mgr-a"), space("mgr-b", None), space("other"), space("mgr-c", count=2),
                  space("mgr-d", name="manager"), space("mgr-e", suffix="wrong")]
        line = json.dumps(dict(id="1", type="completion", title="repo", message="hello")) + "\n"
        for i, hang in enumerate((True, False), 1):
            self.remote["address"] = "remote-mac/t" + str(i)
            self.relay_once(app=True, spaces=spaces, hang=hang, remote=[self.remote, dict(
                address="remote-mac/t7",name="manager")], outbox=line if hang else line.ljust(65537))
            self.assertEqual(len(self.calls("mgr-notify")), i)
            self.assertEqual(len(self.calls("herdr-app","do")), i)
            call = self.calls("herdr-app","do")[-1]
            self.assertEqual(call[2], "tab.rename")
            self.assertEqual(json.loads(call[3]), dict(id="remote-mac/mgr-a.manager", name="manager"))
        self.relay_once(outbox=line.ljust(65536))
        self.assertIn("hello", self.calls("mgr-notify")[-1])
        self.relay_once(spaces=[space("mgr-f"), space("mgr-g")], fail_tab="remote-mac/mgr-f.manager")
        self.assertEqual(self.world()["names"]["remote-mac/mgr-g.manager"], "manager")
