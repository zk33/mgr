"""Exercise both CLIs with disposable Git remotes, fake gh/hc and a private clock."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
from itertools import permutations, product
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import test_mgr_hc as fixtures

TOOLS = fixtures.TOOLS
sys.path.insert(0, str(TOOLS))
import mgr_inbox as cards
import mgr_portfolio as portfolio
import mgr_supervisor as sup
import mgr_terminals as terms
import mgr_usage as usage

GIT = """#!/bin/sh
for arg in "$@"; do
    case "$arg" in
        fetch|push)
            echo "$*" >> "$HOME/network"
            test ! -e "$HOME/fail-$arg" || exit 1
            export GIT_ALLOW_PROTOCOL=file
            exec /usr/bin/git -c "url.file://$HOME/remotes/.insteadOf=https://github.com/example/" "$@"
            ;;
    esac
done
exec /usr/bin/git "$@"
"""
GH = """#!/bin/sh
test ! -f "$HOME/no-gh" || exit 1
if test "$1" = pr && test -f "$HOME/pr.json"; then cat "$HOME/pr.json"; exit; fi
if test "$1" = pr; then echo '{"state":"MERGED"}'; exit; fi
test "$1" = repo && test "$2" = view && test "$3" = https://github.com/example/control || exit 1
visibility=PRIVATE
test ! -f "$HOME/public" || visibility=PUBLIC
printf '{"visibility":"%s","nameWithOwner":"example/control"}\\n' "$visibility"
"""
GOAL = "## 目的\nexample\n## 達成条件\nexample\n## してはいけないこと\nexample\n"
SCREEN = "body\n────────\n❯ {}\n────────"
TAIL = ("\033[0m\033[>4;2m\033[3;3H\033[0m\033[=5;1u\033(B"
        "\033]2;title\033\\\033]7501;status\033\\")


def paint(screen):
    return screen.replace("\n", "\r\n") + "\r\nfooter" + TAIL


ATTACH = r"""
if cmd == "get" and w.get("offline_after_launch") and args[1] == w["offline_after_launch"]:
    w["offline"] = w.pop("offline_after_launch")
    finish(terms[args[1]])
if cmd == "read":
    (home / "read_address").write_text(args[1])
if cmd == "attach":
    assert args == ["attach", "--observe", (home / "read_address").read_text()]
    assert sys.stdin.read() == ""
    (home / "observer").write_text(str(os.getpid()))
    if w.get("stream"):
        while True:
            print("drawing", flush=True)
            time.sleep(.05)
    sys.stdout.write(w.get("frame", DEFAULT_FRAME))
    sys.exit(w.get("exit_code", 0))
""".replace("DEFAULT_FRAME", repr(paint(SCREEN.format(""))))
OPTION = dict(result="変更する", good="短い", bad="情報が減る")
CARD = dict(kind="decision", title="表示を短くしますか", background="画面が狭い", case="行が折り返した",
            now="二行になる", options=[dict(OPTION, label="短くする"), dict(OPTION, label="維持する")],
            recommend=dict(choice="a", reason="読みやすい"), if_ignored="現状を保つ", blocks="task", blocked="画面の調整")
ACTION = dict(kind="action", title="表示を確認してください", background="画面の確認が必要",
              steps=["画面を開く", "表示を確かめて閉じる"], effects="なし", done_when="表示が見える",
              if_not_done="閉じてよい", if_ignored="確認が止まる", blocks="task", blocked="画面の調整")
MERGE_CARD = json.dumps(dict(CARD, options=[OPTION]*3))
CHOICE = dict(what="x", why="why", impact="impact", revert="revert")


def put(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data))


def read(path):
    return json.loads(path.read_text())


class Sandbox(unittest.TestCase):
    world = fixtures.Commands.world
    put = fixtures.Commands.put
    plain = fixtures.Commands.plain
    edit = fixtures.Commands.edit
    term = fixtures.Commands.term
    calls = fixtures.Commands.calls

    def git(self, root, *args):
        return subprocess.check_output(["git", *args], env=self.env, cwd=root, text=True,
                                       stderr=subprocess.PIPE).strip()

    def repo(self, name):
        folder = self.home / name
        folder.mkdir(exist_ok=True)
        remote = self.home / "remotes" / name
        remote.mkdir(parents=True)
        self.git(remote, "init", "--bare", "-b", "main")
        self.git(folder, "init", "-b", "main")
        self.git(folder, "remote", "add", "origin", "https://github.com/example/" + name)
        (folder / "README.md").write_text("example")
        self.commit(folder)
        return folder

    def commit(self, root):
        self.git(root, "add", ".")
        self.git(root, "commit", "-m", "example")
        self.git(root, "push", "origin", "main")
        return self.git(root, "rev-parse", "HEAD")

    def setUp(self):
        fixtures.Commands.setUp(self)
        self.env.update(GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                        GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid",
                        XDG_CONFIG_HOME=str(self.home / "config"), GIT_ALLOW_PROTOCOL="file",
                        PYTHONDONTWRITEBYTECODE="1")
        for name, code in (("gh", GH), ("git", GIT)):
            path = self.bin / name
            path.write_text(code)
            path.chmod(0o755)
        fake = self.bin / "hc"
        fake.write_text(fixtures.FAKE.replace('cmd = args[0]', 'cmd = args[0]' + ATTACH)
                        .replace('print("body")', 'print(w.get("screen", ' + repr(SCREEN.format("")) + '))'))
        self.control = self.repo("control")
        self.repo("project")
        self.guards = {}
        self.state = self.home / "state/mgr/supervisor"
        self.plain("t1")
        self.plain("t2")
        self.file = self.home / "body"
        self.file.write_text("work")
        self.card = self.home / "card"
        put(self.card, CARD)
        self.action = self.home / "action"
        put(self.action, ACTION)
        self.portfolio = self.control / "portfolio.json"
        self.settings = self.control / ".claude/settings.local.json"
        self.exclude = self.control / ".git/info/exclude"
        self.goal = self.control / "goals/a.md"
        self.policy = self.control / "policy.json"
        self.spec = dict(id="a", repo="example/project")

    def invoke(self, *args, me="t1", rc=0, manager=False, cwd=None):
        argv = [TOOLS / "mgr-hc", "directive"] if manager else [TOOLS / "mgr-sup"]
        p = subprocess.run([*argv, *args], cwd=cwd or (self.root if manager else self.control),
                           env=dict(self.env, HC_TERMINAL_ID=me), text=True, capture_output=True, timeout=30)
        if rc is None:
            return p.returncode, json.loads(p.stdout)
        self.assertEqual(p.returncode, rc, (args, p.stdout, p.stderr))
        if args[0] == "inbox" and "--json" not in args and not rc:
            return p.stdout
        return json.loads(p.stdout)

    def mgr(self, *args, me="t2", **kwargs):
        return self.invoke(*args, manager=True, me=me, **kwargs)

    def setup_home(self):
        self.invoke("init", self.control)
        self.invoke("adopt")
        self.invoke("link", "a", self.root)
        put(self.portfolio, dict(projects=[self.spec]))
        self.goal.parent.mkdir()
        self.goal.write_text(GOAL)

    def save(self, **kwargs):
        rc, draft = self.invoke("diff", "--draft", rc=None)
        if rc:
            self.assertEqual(kwargs.get("rc"), rc, draft)
        return self.invoke("save", draft.get("to", "0"*40), "--quote", "yes", **kwargs)

    def setup_manager(self, me="t2", folder=None):
        p = subprocess.run([TOOLS / "mgr-hc", "adopt"], env=dict(self.env, HC_TERMINAL_ID=me),
                           cwd=folder or self.root, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
        sid = self.term(me)["labels"]["mgr.space"]
        self.record = self.s / (sid + ".json")
        self.lease = self.state / "receivers" / (sid + ".json")
        self.observed = self.state / "observations" / (sid + ".json")

    def ready(self, me="t2"):
        ref = me + "@" + str(self.term(me)["created_ms"])
        put(self.lease, dict(ref=ref, at=portfolio.stamp(), token="fake"))
        if me not in self.guards:
            guard = self.lease.with_suffix("." + ref + ".lock").open("a")
            self.addCleanup(guard.close)
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.guards[me] = guard
        self.edit(me, status={"state": "working", "app": self.term(me)["status"]["app"]})

    def boot(self):
        self.setup_home()
        self.save()
        self.setup_manager()
        self.ready()

    def assign(self, key="a", condition="example", **kwargs):
        return self.invoke("assign", key, "--kind", "work", "--condition", condition,
                           "--file", self.file, **kwargs)

    def waiting(self, me="t2", *options):
        if me in self.guards:
            self.guards.pop(me).close()
        p = subprocess.Popen([TOOLS / "mgr-hc", "directive", "wait", *options], cwd=self.root,
                             env=dict(self.env, HC_TERMINAL_ID=me), text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def cleanup():
            if p.poll() is None:
                p.terminate()
            p.communicate(timeout=5)
        self.addCleanup(cleanup)
        return p

    def receive(self, me="t2"):
        p = self.waiting(me)
        out, err = p.communicate(timeout=12)
        self.assertEqual(p.returncode, 0, (out, err))
        return json.loads(out)

    def accepted(self):
        self.boot()
        key = self.assign()["id"]
        self.lease.unlink()
        self.assertEqual(self.receive()["event"], "directive")
        self.mgr("update", key, "--state", "accepted", "--task", "example")
        return key

    def ask(self, key, scene="spec_choice", **kwargs):
        return self.mgr("ask", key, "--scene", scene, "--file", self.card, **kwargs)

    def answer(self, q, by="supervisor", **kwargs):
        return self.invoke("answer", q, "--by", by, "--file", self.file, **kwargs)

    def project(self):
        return self.invoke("status")["projects"][0]


class TestPortfolio(Sandbox):
    def test_init_outside_control_clone(self):
        for cwd in (self.home, self.root):
            with self.subTest(cwd=cwd.name):
                config = self.invoke("init", self.control, cwd=cwd)
                self.assertEqual(config["home"], str(self.control))
                self.assertEqual(config["repo"], "example/control")

    def test_diff_ignores_binary_attributes(self):
        self.setup_home()
        (self.control / ".gitattributes").write_text("policy.json -diff\ngoals/* binary\n")
        put(self.policy, dict(supervisor_answers=["completion"]))
        self.commit(self.control)
        for args in [("diff",), ("diff", "--draft")]:
            data = self.invoke(*args)
            self.assertIsNone(data["from"])
            self.assertIn('+{"supervisor_answers": ["completion"]}', data["diff"])
            self.assertIn("+## 目的", data["diff"])
        self.assertEqual(self.invoke("policy")["values"]["supervisor_answers"], [])
        self.invoke("save", data["to"], "--quote", "yes")
        put(self.policy, dict(supervisor_answers=["other"]))
        self.assertIn('+{"supervisor_answers": ["other"]}', self.invoke("diff", "--draft")["diff"])
        self.commit(self.control)
        self.assertIn('+{"supervisor_answers": ["other"]}', self.invoke("diff")["diff"])

    def test_diff_escapes_non_utf8(self):
        self.setup_home()
        (self.control / "legacy.txt").write_bytes("あ".encode("shift_jis"))
        (self.control / "image.bin").write_bytes(b"\x00\xff")
        self.commit(self.control)
        for args in [("diff",), ("diff", "--draft")]:
            diff = self.invoke(*args)["diff"]
            self.assertIn("+++ b/legacy.txt", diff)
            self.assertIn(r"+\x82\xa0", diff)
            self.assertIn("+\x00\\xff", diff)
            self.assertIn("+## 目的", diff)
        self.policy.write_bytes(b"\xff")
        self.invoke("diff", "--draft", rc=3)

    def test_diff_target_policy(self):
        self.setup_home()
        self.commit(self.control)
        defaults = read(TOOLS.parent / "skills/mgr-supervisor/references/policy.json")
        self.assertEqual(len(defaults["supervisor_answers"]), 4)
        for args in [("diff",), ("diff", "--draft")]:
            self.assertEqual(self.invoke(*args)["policy"], defaults)
        put(self.policy, dict(supervisor_answers=[]))
        self.assertEqual(self.invoke("diff", "--draft")["policy"], dict(defaults, supervisor_answers=[]))
        self.assertEqual(self.invoke("diff")["policy"], defaults)
        self.assertEqual(self.invoke("policy")["values"]["supervisor_answers"], [])
        self.policy.write_text("invalid")
        self.commit(self.control)
        result = self.invoke("diff")
        self.assertIsNone(result["policy"])
        self.assertIn("+invalid", result["diff"])

    def test_first_approval_shows_whole_tree(self):
        self.setup_home()
        put(self.policy, dict(supervisor_answers=["completion"]))
        (self.control / "CLAUDE.md").write_text("example instructions")
        sha = self.commit(self.control)
        tree = self.git(self.control, "rev-parse", "HEAD^{tree}")

        def check_full():
            remote = self.invoke("diff")
            draft = self.invoke("diff", "--draft")
            self.assertEqual(remote["to"], sha)
            self.assertEqual(draft["to"], tree)
            self.assertIsNone(remote["from"])
            self.assertIsNone(draft["from"])
            self.assertEqual(remote["diff"], draft["diff"])
            self.assertEqual(remote["policy"], draft["policy"])
            self.assertEqual(remote["policy"]["supervisor_answers"], ["completion"])
            for name in ("README.md", "portfolio.json", "goals/a.md", "policy.json", "CLAUDE.md"):
                self.assertIn("+++ b/" + name, draft["diff"])
                for line in (self.control / name).read_text().splitlines():
                    self.assertIn("+" + line, draft["diff"])
            self.assertFalse(self.invoke("status")["projects"])
            self.assertEqual(self.invoke("policy")["values"]["supervisor_answers"], [])

        check_full()
        self.invoke("save", tree, "--quote", "ok")
        self.assertEqual(self.invoke("policy")["values"]["supervisor_answers"], ["completion"])
        self.control = self.home / "second"
        self.git(self.home, "clone", str(self.home / "remotes/control"), str(self.control))
        self.git(self.control, "remote", "set-url", "origin", "https://github.com/example/control")
        self.invoke("init", self.control)
        self.invoke("link", "a", self.root)
        check_full()
        (self.control / "README.md").write_text("draft")
        draft = self.invoke("diff", "--draft")
        self.assertIsNone(draft["from"])
        self.assertNotEqual(draft["to"], tree)
        for line in ("+draft", "+example instructions", '+{"supervisor_answers": ["completion"]}'):
            self.assertIn(line, draft["diff"])
        self.invoke("approve", "home", sha, "--quote", "ok")
        delta = self.invoke("diff", "--draft")
        self.assertEqual(delta["from"], sha)
        self.assertEqual(delta["to"], draft["to"])
        self.assertIn("+draft", delta["diff"])
        self.assertNotIn("policy.json", delta["diff"])
        self.assertNotIn("CLAUDE.md", delta["diff"])

    def test_first_save_from_readme(self):
        self.invoke("init", self.control)
        self.exclude.write_bytes(b"# local")
        self.assertEqual(self.invoke("adopt")["usage_settings"], "ready")
        self.assertEqual(self.exclude.read_bytes(), b"# local\n/.claude/settings.local.json\n")
        self.assertEqual(shlex.split(read(self.settings)["statusLine"]["command"]),
                         ["python3", str(TOOLS / "mgr_usage.py")])
        draft = self.invoke("diff", "--draft")
        self.assertIsNone(draft["from"])
        self.assertIn("+example", draft["diff"])
        self.assertIn("+++ b/portfolio.json", draft["diff"])
        self.assertTrue(self.invoke("save", draft["to"], "--quote", "yes")["pushed"])
        self.assertFalse(self.git(self.control, "ls-tree", "-r", "HEAD", "--", ".claude"))
        self.assertIsNone(self.invoke("status")["policy_error"])

    def test_registration_and_save(self):
        for name in ("public", "no-gh"):
            (self.home / name).touch()
            self.assertEqual(self.invoke("init", self.control, rc=1)["cause"], "not_private")
            (self.home / name).unlink()
        self.git(self.control, "remote", "set-url", "origin", "https://example.invalid/a/b")
        self.invoke("init", self.control, rc=1)
        self.assertFalse((self.home / "config/mgr/supervisor.json").exists())
        self.git(self.control, "remote", "set-url", "origin", "https://github.com/example/control")
        before = self.git(self.control, "rev-parse", "HEAD")
        network = self.home / "network"
        network.write_text("")
        self.setup_home()
        self.assertEqual(before, self.git(self.control, "rev-parse", "HEAD"))
        self.assertEqual(network.read_text(), "")
        self.invoke("save", "--quote", "", rc=1)
        (self.home / "public").touch()
        self.save(rc=1)
        (self.home / "public").unlink()
        bad = self.control / "AGENTS.md"
        bad.write_text("unexpected")
        self.assertEqual(self.save(rc=1)["cause"], "unexpected_file")
        bad.unlink()
        self.git(self.control, "remote", "set-url", "--push", "origin", "https://github.com/example/project")
        self.save(rc=1)
        self.assertNotIn("push", network.read_text())
        self.git(self.control, "remote", "set-url", "--push", "origin", "https://github.com/example/control")
        self.assertTrue(self.save()["pushed"])
        pushes = [s for s in network.read_text().splitlines() if " push " in s]
        self.assertEqual(len(pushes), 1)
        self.assertNotIn("--force", pushes[0])
        self.assertIn(str(self.control), pushes[0])

    def test_invalid(self):
        self.setup_home()
        for projects in ([self.spec, self.spec], [dict(self.spec, goal_path="../goal")],
                         [dict(self.spec, extra=1)], [dict(self.spec, repo="example/control")],
                         [dict(self.spec, id=1)], [self.spec, dict(self.spec, id="b")]):
            put(self.portfolio, dict(projects=projects))
            self.save(rc=1)
        put(self.portfolio, dict(projects=[self.spec]))
        self.goal.write_text("## 目的\nexample")
        self.save(rc=1)
        self.assign(rc=1)
        self.goal.write_text(GOAL)
        for invalid in (dict(extra=1), dict(report_hours=True), dict(supervisor_answers=["must_stop"])):
            put(self.policy, invalid)
            self.save(rc=1)

    def test_unpushed_and_approval(self):
        self.setup_home()
        (self.home / "fail-push").touch()
        self.assertFalse(self.save()["pushed"])
        self.assertTrue(self.invoke("status")["home"]["unpushed"])
        (self.home / "fail-push").unlink()
        self.assertTrue(self.save()["pushed"])
        self.goal.write_text(GOAL + "changed")
        put(self.policy, dict(report_hours=3))
        self.assertEqual(self.project()["goal"], "ok")
        self.assertEqual(self.invoke("policy")["values"]["report_hours"], 24)
        sha = self.commit(self.control)
        self.assertEqual(self.project()["goal"], "changed")
        self.assertEqual(self.invoke("policy")["values"]["report_hours"], 24)
        self.assertEqual(self.save(rc=1)["cause"], "behind")
        self.assertIn("changed", self.invoke("diff")["diff"])
        self.invoke("approve", "home", sha, "--quote", "ok")
        self.assertEqual(self.project()["goal"], "ok")
        self.assertEqual(self.invoke("policy")["values"]["report_hours"], 3)

    def advance_remote(self):
        editor = self.home / "editor"
        self.git(self.home, "clone", str(self.home / "remotes/control"), str(editor))
        self.git(editor, "remote", "set-url", "origin", "https://github.com/example/control")
        (editor / "goals/a.md").write_text(GOAL + "remote")
        sha = self.commit(editor)
        self.git(self.control, "fetch", "origin")
        return sha

    def test_align_and_save(self):
        self.setup_home()
        self.save()
        sha = self.advance_remote()
        self.assertEqual(self.save(rc=1)["cause"], "behind")
        draft = self.control / "README.md"
        draft.write_text("draft")
        self.invoke("approve", "home", sha, "--quote", "ok")
        self.assertEqual(self.git(self.control, "rev-parse", "HEAD"), sha)
        self.assertEqual(self.goal.read_text(), GOAL + "remote")
        self.assertEqual(draft.read_text(), "draft")
        self.assertTrue(self.save()["pushed"])

    def test_align_diverged_unpushed(self):
        self.setup_home()
        self.save()
        (self.home / "fail-push").touch()
        self.goal.write_text(GOAL + "local")
        self.assertFalse(self.save()["pushed"])
        (self.home / "fail-push").unlink()
        sha = self.advance_remote()
        self.assertIn("-local", self.invoke("diff")["diff"])
        self.invoke("approve", "home", sha, "--quote", "ok")
        self.assertEqual(self.goal.read_text(), GOAL + "remote")
        self.goal.write_text(GOAL + "combined")
        self.assertTrue(self.save()["pushed"])

    def test_align_refuses_conflicts_and_local_commits(self):
        self.setup_home()
        head = self.save()["approved"]
        sha = self.advance_remote()
        approvals = self.state / "approvals.json"
        original = read(approvals)
        self.goal.write_text("draft")
        cmd = ("approve", "home", sha, "--quote", "ok")
        self.assertEqual(self.invoke(*cmd, rc=1)["cause"], "local_changes")
        self.assertEqual(self.git(self.control, "rev-parse", "HEAD"), head)
        self.assertEqual(self.goal.read_text(), "draft")
        self.assertEqual(read(approvals), original)
        self.git(self.control, "commit", "-am", "local")
        local = self.git(self.control, "rev-parse", "HEAD")
        self.assertEqual(self.invoke(*cmd, rc=1)["cause"], "local_commits")
        self.assertEqual(self.git(self.control, "rev-parse", "HEAD"), local)
        self.assertEqual(read(approvals), original)

    def test_reference(self):
        self.spec["goal_path"] = "goal.md"
        self.setup_home()
        self.save(rc=1)
        self.goal.write_text("## してはいけないこと\nexample")
        self.save()
        self.assertEqual(self.project()["goal"], "missing")
        goal = self.root / "goal.md"
        goal.write_text("original")
        self.commit(self.root)
        self.assertEqual(self.project()["goal"], "unapproved")
        self.invoke("approve", "a", self.invoke("diff", "a")["to"], "--quote", "ok")
        self.assertEqual(self.project()["goal"], "ok")
        self.file.write_text("next")
        self.invoke("approve", "a", "--next", "--file", self.file, "--quote", "ok")
        goal.write_text("different")
        self.commit(self.root)
        self.assertEqual(self.project()["goal"], "changed")
        goal.write_text("next")
        self.commit(self.root)
        self.assertEqual(self.project()["goal"], "ok")


class TestSupervisorHandoff(Sandbox):
    def launch_start(self, *, timeout=None, me="t1"):
        self.registry = self.state / "current.json"
        command = [TOOLS / "mgr-sup"]
        if timeout is not None:
            command = [sys.executable, "-c", "import sys, mgr_supervisor as s; "
                       f"s.hc.DECISION = {timeout}; sys.exit(s.cli(sys.argv[1:]))"]
        proc = subprocess.Popen([*command, "handoff", "start", "--file", self.file],
                                cwd=self.control, env=dict(self.env, HC_TERMINAL_ID=me, PYTHONPATH=str(TOOLS)),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop_offer, proc)
        return proc

    def start_offer(self, **options):
        proc = self.launch_start(**options)
        limit = time.monotonic() + 10
        while time.monotonic() < limit:
            if proc.poll() is not None:
                self.fail(proc.communicate())
            offer = read(self.registry).get("handoff", {})
            if offer.get("state") == "offered":
                self.new = offer["successor_ref"].split("@")[0]
                return proc
            time.sleep(.03)
        self.fail("missing offer")

    def stop_offer(self, proc):
        if proc.poll() is None:
            proc.terminate()
        proc.communicate(timeout=5)

    def settled(self, proc, rc):
        out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, rc, (out, err))
        result = json.loads(out)
        self.assertEqual(result["state"], read(self.registry)["handoff"]["state"])
        return result

    def test_transfer(self):
        key = self.accepted()
        q = self.ask(key)["question_id"]
        self.put(app=True, names={"work": "group"})
        self.file.write_text("private text")
        proc = self.start_offer()
        self.assertEqual(self.invoke("handoff", "show", rc=1)["cause"], "not_successor")
        shown = self.invoke("handoff", "show", me=self.new)
        self.assertEqual(shown["body"], "private text")
        self.assertFalse(shown["you_are_supervisor"])
        self.assertEqual((self.state / "handoff.json").stat().st_mode & 0o777, 0o600)
        run = self.calls("hc", "run")[-1]
        self.assertNotIn("private text", str(run))
        self.assertEqual(run[-2:], ["claude", "/mgr-supervisor 引き継いで開始"])
        self.assertIn("herdr.space=work", run)
        before = read(self.state / "watch.json")
        item = self.mgr("show", key)
        for cause in ("offered", "not_supervisor"):
            self.assertEqual(self.assign(rc=1)["cause"], cause)
            self.assertEqual(self.answer(q, rc=1)["cause"], cause)
            self.assertEqual(self.invoke("save", rc=1)["cause"], cause)
            self.assertEqual(self.invoke("watch", rc=1)["cause"], cause)
            self.assertEqual(read(self.state / "watch.json"), before)
            self.assertEqual(self.mgr("show", key), item)
            if cause == "offered":
                accepted = self.invoke("handoff", "accept", me=self.new)
        self.assertTrue(accepted["you_are_supervisor"])
        self.assertEqual(accepted, self.invoke("handoff", "accept", me=self.new))
        self.assertEqual(self.invoke("handoff", "show", me=self.new)["body"], shown["body"])
        result = self.settled(proc, 0)
        self.assertEqual(result["state"], "accepted")
        self.assertEqual(result["successor_name"], "mgr-supervisor-g2")
        self.assertIn("group", result["location"])
        self.assertIn(result["successor_name"], result["location"])
        self.assertFalse(result["you_are_supervisor"])
        self.assertFalse(self.calls("herdr-app", "do", "space.rename"))
        registry = read(self.registry)
        self.assertEqual(registry["ref"], shown["successor_ref"])
        self.assertEqual(registry["refs"], ["t1@1", shown["successor_ref"]])
        self.assertTrue(self.mgr("show", key)["verified"])
        put(self.file, dict(CHOICE, choice="a", rev=1, text="ok"))
        self.answer(q, me=self.new)
        self.assertEqual(self.receive()["event"], "answer")
        self.mgr("receive", q)
        self.assertNotIn("answers_waiting", self.mgr("list"))
        self.assertEqual(self.mgr("wait", "--collect")["event"], "none")

    def failed_offer(self, reason):
        self.boot()
        if reason in ("blocked", "error"):
            self.put(status=dict(state=reason, app="claude-code"))
        elif reason == "exited":
            self.put(state="finished")
        elif reason == "timeout":
            self.put(offline_after_launch="t3")
        proc = self.start_offer(timeout=1 if reason == "timeout" else None)
        if reason == "missing":
            self.invoke("handoff", "reject", "--reason", reason, me=self.new)
        result = self.settled(proc, 1)
        self.assertEqual(result["reason"], reason)
        self.assertEqual(result["state"], "rejected" if reason == "missing" else "cancelled")
        self.assertEqual(read(self.registry)["ref"], "t1@1")
        self.assertTrue(result["you_are_supervisor"])
        if reason == "timeout":
            self.assertGreaterEqual(len(self.calls("hc", "get", self.new)), 2)
        self.put(offline=None)
        self.edit(self.new, state="live")
        self.assertEqual(self.invoke("handoff", "accept", me=self.new, rc=1)["state"], result["state"])
        self.assertFalse(self.invoke("status")["handoff"]["due"])
        self.assign()

    def test_reject(self):
        self.failed_offer("missing")

    def test_exit(self):
        self.failed_offer("exited")

    def test_blocked(self):
        self.failed_offer("blocked")

    def test_error(self):
        self.failed_offer("error")

    def test_timeout(self):
        self.failed_offer("timeout")

    def test_start_lock_timeout(self):
        self.setup_home()
        with terms.hc.file_lock(self.state / "updates.lock"):
            proc = self.launch_start(timeout=1)
            out, err = proc.communicate(timeout=4)
        self.assertEqual(proc.returncode, 1, (out, err))
        self.assertEqual(json.loads(out)["cause"], "timeout")
        self.assertFalse(self.calls("hc", "run"))

    def test_interrupted_before_offer(self):
        self.setup_home()
        put(self.state / "context.json", dict(ref="t1@1", at=portfolio.stamp(), used_percentage=75))
        with patch.object(self, "cli", TOOLS / "mgr-sup"), patch.object(self, "root", self.control):
            with fixtures.Commands.paused(self, "hc get t3", "handoff", "start", "--file", self.file):
                self.assertTrue(self.calls("hc", "run"))
        self.assertEqual(self.invoke("handoff", "show", me="t3", rc=1)["cause"], "no_handoff")
        self.assertIs(self.invoke("status")["handoff"]["due"], False)

    def test_accept_crosses_deadline(self):
        self.setup_home()
        proc = self.start_offer(timeout=3)
        self.env["PAUSE"] = "hc label " + self.new
        with ThreadPoolExecutor(1) as pool:
            accept = pool.submit(self.invoke, "handoff", "accept", me=self.new, rc=1)
            limit = time.monotonic() + 5
            while not (self.home / "paused").exists():
                self.assertLess(time.monotonic(), limit)
                time.sleep(.02)
            try:
                result = accept.result(timeout=5)
            finally:
                (self.home / "release").touch()
        self.assertEqual((result["state"], result["reason"]), ("cancelled", "timeout"))
        self.assertEqual(self.settled(proc, 1)["reason"], "timeout")
        self.assertEqual(read(self.registry)["refs"], ["t1@1"])
        self.assertEqual(read(self.registry)["ref"], "t1@1")

    def test_accept_after_interrupted_timeout(self):
        self.setup_home()
        self.stop_offer(self.start_offer(timeout=2))
        time.sleep(2)
        result = self.invoke("handoff", "accept", me=self.new, rc=1)
        self.assertEqual((result["cause"], result["reason"]), ("cancelled", "timeout"))
        self.assertEqual(read(self.registry)["ref"], "t1@1")
        self.assertEqual(self.invoke("handoff", "status")["state"], "cancelled")

    def test_tab_rename_timeout(self):
        self.setup_home()
        self.put(app=True)
        self.env["PAUSE"] = "herdr-app do tab.rename"
        proc = self.start_offer(timeout=2)
        try:
            proc.wait(timeout=4)
        finally:
            (self.home / "release").touch()
        self.assertTrue((self.home / "paused").exists())
        self.assertEqual(self.settled(proc, 1)["reason"], "timeout")
        self.assertEqual(self.invoke("handoff", "accept", me=self.new, rc=1)["cause"], "cancelled")

    def test_reopen_after_handoff(self):
        self.invoke("init", self.control)
        old = self.invoke("open")["address"]
        self.invoke("adopt", me=old)
        proc = self.start_offer(me=old)
        self.invoke("handoff", "accept", me=self.new)
        self.settled(proc, 0)
        self.edit(self.new, state="finished")
        self.assertEqual(self.term(old)["name"], "mgr-supervisor")
        reopened = self.invoke("open", "--cli", "codex")["address"]
        self.assertEqual(self.term(reopened)["name"], "mgr-supervisor-g2")
        self.invoke("adopt", me=reopened)

    def test_reopen_from_shell(self):
        self.setup_home()
        self.stop_offer(self.start_offer())
        self.edit("t1", foreground=dict(pid=self.term("t1")["pid"], name="sh"))
        self.assertEqual(self.invoke("adopt", me="t2", rc=1)["cause"], "offered")
        self.edit(self.new, state="finished")
        reopened = self.invoke("open")["address"]
        self.invoke("adopt", me=reopened)
        self.assertEqual(read(self.registry)["ref"].split("@")[0], reopened)
        self.assertNotIn("handoff", read(self.registry))

    def launch_failure(self, cause):
        self.setup_home()
        put(self.state / "context.json", dict(ref="t1@1", at=portfolio.stamp(), used_percentage=75))
        self.assertTrue(self.invoke("status")["handoff"]["due"])
        if cause == "offline":
            self.put(offline="t3")
        else:
            self.put(taken=True)
        result = self.invoke("handoff", "start", "--file", self.file, rc=1)
        self.assertEqual(result["cause"], cause)
        self.put(taken=False, offline=None)
        if cause == "offline":
            self.assertEqual(self.invoke("handoff", "show", me="t3", rc=1)["cause"], "no_handoff")
        self.invoke("adopt")
        summary = self.invoke("status")["handoff"]
        self.assertIsNone(summary["state"])
        self.assertIs(summary["due"], False)
        proc = self.start_offer()
        self.invoke("handoff", "accept", me=self.new)
        self.assertEqual(self.settled(proc, 0)["state"], "accepted")

    def test_failed_run(self):
        self.launch_failure("name_taken")

    def test_failed_get_after_run(self):
        self.launch_failure("offline")

    def test_race(self):
        self.setup_home()
        proc = self.start_offer()
        with ThreadPoolExecutor(2) as pool:
            accept = pool.submit(self.invoke, "handoff", "accept", me=self.new, rc=None)
            cancel = pool.submit(self.invoke, "handoff", "cancel", rc=None)
        a, c = accept.result(), cancel.result()
        self.assertEqual(sorted([a[0], c[0]]), [0, 1])
        state = "accepted" if a[0] == 0 else "cancelled"
        self.assertEqual(a[1]["state"], state)
        self.assertEqual(c[1]["state"], state)
        self.assertEqual(self.settled(proc, a[0])["state"], state)
        self.assertEqual(read(self.registry)["ref"], a[1]["successor_ref"] if not a[0] else "t1@1")

    def test_interrupt(self):
        self.setup_home()
        self.stop_offer(self.start_offer())
        self.assertEqual(self.invoke("handoff", "status")["state"], "offered")
        cancelled = self.invoke("handoff", "cancel")
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.invoke("handoff", "cancel"), cancelled)
        self.stop_offer(self.start_offer())
        result = self.invoke("handoff", "accept", me=self.new)
        self.assertEqual(result["successor_name"], "mgr-supervisor-g3")
        self.assertEqual(self.invoke("handoff", "cancel", rc=1)["state"], "accepted")

    def test_old_gone(self):
        self.setup_home()
        self.stop_offer(self.start_offer())
        for me in ("t1", self.new, "t2"):
            self.assertEqual(self.invoke("adopt", me=me, rc=1)["cause"], "offered")
        self.edit("t1", state="finished")
        self.assertEqual(self.invoke("adopt", me="t2", rc=1)["cause"], "offered")
        self.assertEqual(self.invoke("handoff", "accept", me=self.new, cwd=self.root, rc=1)["cause"], "wrong_home")
        self.assertTrue(self.invoke("handoff", "accept", me=self.new)["you_are_supervisor"])

    def test_invalid(self):
        self.setup_home()
        self.file.write_text("  ")
        self.assertEqual(self.invoke("handoff", "start", "--file", self.file, rc=1)["cause"], "invalid")
        self.file.write_text("body")
        self.edit("t1", status=dict(state="idle", app="codex"))
        self.assertEqual(self.invoke("handoff", "start", "--file", self.file, rc=1)["cause"], "unsupported_cli")
        self.assertFalse(self.calls("hc", "run"))
        self.edit("t1", status=dict(state="idle", app="claude-code"))
        self.put(taken=True)
        self.assertEqual(self.invoke("handoff", "start", "--file", self.file, rc=1)["cause"], "name_taken")
        self.assertNotIn("handoff", read(self.state / "current.json"))

    def test_context(self):
        self.setup_home()
        self.assertNotIn("handoff", read(self.state / "current.json"))
        self.assertIsNone(self.invoke("status")["handoff"]["due"])
        for me, used, due in (("t2", 80, None), ("t1", None, None), ("t1", 69, False), ("t1", 70, True)):
            data = dict(context_window=dict(used_percentage=used),
                        rate_limits=dict(five_hour=dict(used_percentage=12, resets_at=time.time()+600)))
            output = subprocess.check_output([sys.executable, TOOLS / "mgr_usage.py"], text=True,
                                             input=json.dumps(data), env=dict(self.env, HC_TERMINAL_ID=me))
            self.assertEqual(output.strip(), "300m 12%")
            summary = self.invoke("status")
            self.assertIs(summary["handoff"]["due"], due)
            self.assertEqual(summary["usage"]["claude"]["windows"][0]["used_percent"], 12)
        context = self.state / "context.json"
        sample = read(context)
        put(context, dict(sample, at=portfolio.stamp(0)))
        self.assertIsNone(self.invoke("status")["handoff"]["due"])
        put(context, sample)
        self.stop_offer(self.start_offer())
        self.invoke("handoff", "cancel")
        self.assertIs(self.invoke("status")["handoff"]["due"], False)


class TestTerminals(Sandbox):
    def test_wrong_home(self):
        self.invoke("init", self.control)
        before = self.term("t1")
        result = self.invoke("adopt", cwd=self.root, rc=1)
        self.assertEqual((result["cause"], result["home"]), ("wrong_home", str(self.control)))
        self.assertEqual(self.term("t1"), before)
        self.assertFalse((self.state / "current.json").exists())
        for folder in (self.root, self.control):
            self.assertFalse((folder / ".claude").exists())

    def test_update_usage_settings(self):
        self.invoke("init", self.control)
        other = dict(permissions=dict(allow=["Read"]), enabled=False)
        old = dict(type="command", command="python3 'old path/mgr_usage.py'", padding=2)
        put(self.settings, dict(other, statusLine=old))
        self.assertEqual(self.invoke("adopt")["usage_settings"], "ready")
        command = shlex.join(["python3", str(TOOLS / "mgr_usage.py")])
        self.assertEqual(read(self.settings), dict(other, statusLine=dict(old, command=command)))

        def snapshot():
            return [(p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns) for p in (self.settings, self.exclude)]

        before = snapshot()
        self.assertEqual(self.invoke("adopt")["usage_settings"], "ready")
        self.assertEqual(snapshot(), before)

    def test_readable_usage_settings(self):
        self.invoke("init", self.control)
        put(self.settings, dict(env={"LANGUAGE_HINT": "日本語"}))
        self.settings.chmod(0o644)
        self.assertEqual(self.invoke("adopt")["usage_settings"], "ready")
        data = read(self.settings)
        self.assertEqual(data["env"]["LANGUAGE_HINT"], "日本語")
        self.assertEqual(self.settings.read_text(), json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o644)

    def test_existing_ignore(self):
        self.invoke("init", self.control)
        (self.control / ".gitignore").write_text(".claude/\n")
        before = self.exclude.read_bytes()
        self.assertEqual(self.invoke("adopt")["usage_settings"], "ready")
        self.assertEqual(self.exclude.read_bytes(), before)

    def test_custom_status_line(self):
        self.invoke("init", self.control)
        put(self.settings, dict(statusLine=dict(type="command", command="python3 custom.py")))
        before = self.settings.read_bytes()
        self.assertEqual(self.invoke("adopt")["usage_settings"], "kept")
        self.assertEqual(self.settings.read_bytes(), before)

    def assert_settings_failed(self):
        before = self.settings.read_bytes()
        result = self.invoke("adopt")
        self.assertEqual(result["usage_settings"], "failed")
        self.assertEqual(read(self.state / "current.json")["ref"], result["ref"])
        self.assertEqual(self.settings.read_bytes(), before)

    def test_invalid_or_tracked_settings(self):
        self.invoke("init", self.control)
        self.settings.parent.mkdir()
        for data in ("{", "[]", "null"):
            self.settings.write_text(data)
            self.assert_settings_failed()
        self.settings.write_text("{}")
        self.git(self.control, "add", "-f", ".claude/settings.local.json")
        self.assert_settings_failed()

    def test_symlink_settings(self):
        self.invoke("init", self.control)
        target = self.home / self.settings.name
        put(target, {})
        self.settings.parent.symlink_to(self.home)
        self.assert_settings_failed()
        self.settings.parent.unlink()
        self.settings.parent.mkdir()
        self.settings.symlink_to(target)
        self.assert_settings_failed()
        self.assertTrue(self.settings.is_symlink())

    def test_linked_settings(self):
        linked = self.home / "linked"
        self.git(self.control, "checkout", "-b", "other")
        self.git(self.control, "worktree", "add", str(linked), "main")
        self.control = linked
        self.settings = linked / ".claude/settings.local.json"
        self.invoke("init", linked)
        put(self.settings, {})
        self.assert_settings_failed()

    def test_ignore_overridden(self):
        self.invoke("init", self.control)
        (self.control / ".gitignore").write_text("!/.claude/settings.local.json\n")
        put(self.settings, {})
        self.assert_settings_failed()
        self.assert_settings_failed()
        self.assertEqual(self.exclude.read_text().splitlines().count("/.claude/settings.local.json"), 1)

    def test_claude_code_supervisor(self):
        self.env["CODEX_THREAD_ID"] = "inherited"
        self.invoke("init", self.control)
        self.edit("t1", status=dict(app="claude-code", state="working"))
        self.assertEqual(self.invoke("adopt")["usage_settings"], "ready")
        self.assertEqual(self.invoke("open", "--cli", "codex")["cli"], "claude")

    def test_adopt(self):
        self.invoke("init", self.control)
        self.invoke("adopt", me="", rc=1)
        self.edit("t2", labels={"mgr.kind": "persona"})
        self.invoke("adopt", me="t2", rc=1)
        self.edit("t2", labels={}, parent="t1")
        self.invoke("adopt", me="t2", rc=1)
        self.invoke("adopt")
        self.edit("t2", parent=None)
        self.assertEqual(self.invoke("adopt", me="t2", rc=1)["cause"], "exists")
        self.edit("t1", state="finished")
        self.invoke("adopt", me="t2")

    def test_read_input(self):
        self.boot()
        for screen in ("body", "❯ x\n────", SCREEN.format("x\ny"), SCREEN.format("x\t"),
                       SCREEN.format("").replace("❯ ", "❯x")):
            self.put(screen=screen)
            self.assertEqual(self.invoke("read", "a")["input"], "unknown")
        self.assertFalse(self.calls("hc", "attach"))
        for frame, expected in [
                ("   ", "empty"),
                ("abc", "draft"), ("\033[2mabc", "suggestion"), ("\033[90mabc", "suggestion"),
                ("\033[38;5;8mabc", "suggestion"), ("\033[38;5;244mabc", "suggestion"),
                ("\033[38;5;59mabc", "suggestion"), ("\033[38;5;196mabc", "draft"),
                ("\033[38;2;95;95;95mabc", "suggestion"), ("\033[2ma\033[22mbc", "draft"),
                ("\033[7ma\033[27;90mbc", "suggestion"), ("\033[7ma", "draft"),
                ("\033[90ma\n  bc", "suggestion"), ("\033[90ma\n  \033[0mbc", "draft"),
                ("\033[90ma\033[Kbc", "unknown")]:
            with self.subTest(frame=frame):
                plain = re.sub(r"\033\[[0-9;]*[mK]", "", frame)
                self.put(screen=SCREEN.format(plain), frame=paint(SCREEN.format(frame)))
                self.assertEqual(self.invoke("read", "a")["input"], expected)
        self.put(screen=SCREEN.format("abc"), frame=paint(SCREEN.format("\033[90mxyz")))
        self.assertEqual(self.invoke("read", "a")["input"], "unknown")
        self.put(frame=paint(SCREEN.format("\033[90mabc")), exit_code=1)
        self.assertEqual(self.invoke("read", "a")["input"], "unknown")
        self.put(stream=True, exit_code=0)
        self.assertEqual(self.invoke("read", "a")["input"], "unknown")
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.home / "observer").read_text()), 0)

    def prepare_wake(self):
        self.boot()
        self.lease.unlink()
        self.edit("t2", status={"state": "done", "app": "claude-code"})
        self.project()
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        return ("wake", "a", "--turn", "1")

    def test_wake_multiline_rules(self):
        wake = self.prepare_wake()
        for middle, expected in [("  ───", "draft"), ("───", "unknown"),
                                 ("  ────────", "draft"), ("────────", "unknown")]:
            with self.subTest(middle=middle):
                draft = f"body\n────────\n❯\n{middle}\n  unfinished\n────────\nfooter"
                self.put(screen=draft, frame=draft + TAIL)
                self.assertEqual(self.invoke("read", "a")["input"], expected)
                self.assertEqual(self.invoke(*wake, rc=1)["cause"], "input_" + expected)
        self.put(screen="body\n────────\n❯\n  ───\nfooter")
        self.assertEqual(self.invoke("read", "a")["input"], "unknown")
        self.assertEqual(self.invoke(*wake, rc=1)["cause"], "input_unknown")
        self.assertFalse(self.calls("hc", "send"))
        self.assertNotIn("sent", read(self.observed))

    def test_wake_nested_prompt(self):
        wake = self.prepare_wake()
        for text in (" unfinished\n  ───\n  ❯\n  ───",
                     "\n  ───\n  ❯\n  ───\n  unfinished",
                     " look at this\n  ─────\n  ❯\n  ─────\n  my real draft"):
            screen = f"body\n────────\n❯{text}\n────────\nfooter"
            self.put(screen=screen, frame=screen + TAIL)
            self.assertEqual(self.invoke("read", "a")["input"], "draft")
            self.assertEqual(self.invoke(*wake, rc=1)["cause"], "input_draft")
        self.assertFalse(self.calls("hc", "send"))
        self.assertNotIn("sent", read(self.observed))

    def test_multiline_combinations(self):
        with patch.object(terms, "observe") as observe:
            for size in range(1, 4):
                for lines in product(("  ───", "  ❯", "  text", ""), repeat=size):
                    for first in ("", "draft"):
                        screen = SCREEN.format("\n".join((first, *lines)))
                        observe.return_value = paint(screen)
                        self.assertIn(terms.input_state(screen, "t2"), ("draft", "unknown"), screen)

    def test_wake_invalid_bounds_and_cursor(self):
        wake = self.prepare_wake()
        empty = SCREEN.format("")
        gray = SCREEN.format("\033[90mabc")
        for screen, frame in [
                (empty, paint(empty) + "\033[3;4H"),
                (SCREEN.format("abc"), paint(gray) + "\033[4;3H"),
                (empty, paint(empty).replace("\033[3;3H", "")),
                (SCREEN.format(" \n  "), paint(SCREEN.format(" \n  "))),
                (empty + "\nfooter\n────────", paint(empty + "\nfooter\n────────")),
                (empty + "─", paint(empty + "─")),
                (SCREEN.format("\ntext"), paint(SCREEN.format("\ntext")))]:
            with self.subTest(screen=screen, frame=frame):
                self.put(screen=screen, frame=frame)
                self.assertEqual(self.invoke("read", "a")["input"], "unknown")
                self.assertEqual(self.invoke(*wake, rc=1)["cause"], "input_unknown")
        self.assertFalse(self.calls("hc", "send"))
        self.assertNotIn("sent", read(self.observed))

    def test_wake_empty(self):
        wake = self.prepare_wake()
        screen = SCREEN.format("").replace("❯ ", "❯\xa0")
        self.put(screen=screen, frame=paint(screen))
        self.assertEqual(self.invoke("read", "a")["input"], "empty")
        self.assertTrue(self.calls("hc", "attach"))
        self.invoke(*wake)
        self.assertEqual([row[-1] for row in self.calls("hc", "send")], [terms.WAKE])

    def test_cursor_restore_controls(self):
        screen = SCREEN.format("")
        tail = ("\033[?25l\033[?2026h\033[>1u\033[<1u\033[2 q\033[1;1H"
                "\033]2;title\007\033[3;3H\033[?25h\033[?2026l")
        with patch.object(terms, "observe", return_value=screen + tail):
            self.assertEqual(terms.input_state(screen, "t2"), "empty")

    def test_wake_after_prompt_in_history(self):
        wake = self.prepare_wake()
        history = "───\n❯\n───\n"
        screen = history + SCREEN.format("abc")
        frame = paint(history + SCREEN.format("\033[90mabc")).replace("\033[3;3H", "\033[6;3H")
        self.put(screen=screen, frame=frame)
        self.assertEqual(self.invoke("read", "a")["input"], "suggestion")
        self.invoke(*wake)
        self.assertEqual([row[-1] for row in self.calls("hc", "send")], [terms.WAKE])

    def test_wake_partial_repaint(self):
        wake = self.prepare_wake()
        suggestion = paint(SCREEN.format("\033[90mabc\033[0m"))
        for overwrite in ("\033[3;3H\033[0mabc", "\033[3;3H\033[0mxyz", "\033[K", "\033[A",
                          "\033[?1049l", "\033(0", "\033]2;unfinished", " ", "\n"):
            with self.subTest(overwrite=overwrite):
                self.put(screen=SCREEN.format("abc") + "\nfooter", frame=suggestion)
                self.assertEqual(self.invoke("read", "a")["input"], "suggestion")
                self.put(frame=suggestion + overwrite)
                self.assertEqual(self.invoke(*wake, rc=1)["cause"], "input_unknown")
                self.assertEqual(self.invoke("read", "a")["input"], "unknown")
        self.assertFalse(self.calls("hc", "send"))
        self.assertNotIn("sent", read(self.observed))

    def test_wake_rechecks_input(self):
        wake = self.prepare_wake()
        screen = SCREEN.format("abc")
        self.put(screen=screen)
        for frame, expected in [(paint(screen), "draft"), ("", "unknown")]:
            self.put(frame=frame)
            self.assertEqual(self.invoke("read", "a")["input"], expected)
            self.assertEqual(self.invoke(*wake, rc=1)["cause"], "input_" + expected)
        self.put(frame=paint(SCREEN.format("\033[90mabc")))
        self.assertEqual(self.invoke("read", "a")["input"], "suggestion")
        self.put(frame=paint(screen))
        self.assertEqual(self.invoke(*wake, rc=1)["cause"], "input_draft")
        self.assertFalse(self.calls("hc", "send"))
        self.assertNotIn("sent", read(self.observed))
        self.put(frame=paint(SCREEN.format("\033[90mabc")))
        self.invoke("read", "a")
        self.invoke(*wake)
        self.assertEqual([row[-1] for row in self.calls("hc", "send")], [terms.WAKE])

    def test_state_and_wake(self):
        self.setup_home()
        self.save()
        self.assertEqual(self.project()["state"], "absent")
        me = self.invoke("start", "a")["ref"].split("@")[0]
        self.assertEqual(self.term(me)["argv"], ["claude", "/mgr"])
        self.assertEqual(self.term(me)["status"]["app"], "claude-code")
        self.setup_manager(me)
        self.ready(me)
        self.assertEqual(self.project()["cli"], "claude")
        self.assertEqual(self.project()["state"], "ready")
        self.invoke("wake", "a", "--turn", "1", rc=1)
        put(self.lease, dict(read(self.lease), at=portfolio.stamp(time.time()-91)))
        self.assertEqual(self.project()["state"], "busy")
        self.edit(me, status={"state": "done", "app": "claude-code"})
        self.assertEqual(self.project()["state"], "busy")
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        self.assertEqual(self.project()["state"], "lapsed")
        self.invoke("wake", "a", "--turn", "1", rc=1)
        self.invoke("read", "a")
        self.invoke("wake", "a", "--turn", "1", me="", rc=1)
        self.invoke("wake", "a", "--turn", "2", rc=1)
        self.invoke("wake", "a", "--turn", "1")
        self.invoke("read", "a")
        self.invoke("wake", "a", "--turn", "1", rc=1)
        self.assertEqual([row[-1] for row in self.calls("hc", "send")], [terms.WAKE])
        self.edit(me, turn=2)
        self.assertEqual(self.project()["state"], "busy")
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        project = self.project()
        self.assertTrue(project["wake_failed"])
        self.assertFalse(project["wake_allowed"])
        self.invoke("read", "a")
        self.invoke("wake", "a", "--turn", "2", rc=1)
        self.assertEqual(len(self.calls("hc", "send")), 1)
        self.lease.unlink()
        p = self.waiting(me)
        self.await_lease()
        self.mgr("stop", me=me)
        self.assertEqual(json.loads(p.communicate(timeout=5)[0])["event"], "stopped")
        self.assertEqual(self.project()["state"], "busy")
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        self.assertTrue(self.project()["wake_allowed"])
        self.invoke("read", "a")
        self.invoke("wake", "a", "--turn", "2")
        self.assertEqual(len(self.calls("hc", "send")), 2)
        self.record.write_text("invalid")
        self.assertEqual(self.project()["state"], "unknown")

    def await_lease(self):
        deadline = time.monotonic()+8
        while not self.lease.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.1)

    def test_wake_delivery_and_watch(self):
        key = self.accepted()
        q = self.ask(key)["question_id"]
        put(self.file, dict(CHOICE, choice="a", rev=1, text="yes"))
        self.answer(q)
        self.edit("t2", status={"state": "done", "app": "claude-code"})
        self.assertEqual(self.project()["state"], "in_progress")
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        first = self.invoke("watch")
        self.assertIn("wake_allowed", {change["kind"] for change in first["changes"]})
        wake = ("wake", "a", "--turn", "1")
        self.invoke("read", "a")
        self.put(screen=SCREEN.format("").replace("body", "different"))
        self.assertEqual(self.invoke(*wake, rc=1)["cause"], "screen_changed")
        self.assertFalse(self.calls("hc", "send"))
        for reason, result in (("blocked", "not_sent"), ("not_found", "rejected")):
            self.put(send=reason)
            self.invoke("read", "a")
            self.assertEqual(self.invoke(*wake, rc=1)["result"], result)
            self.assertTrue(self.project()["wake_allowed"])
            self.invoke(*wake, rc=1)
        self.put(send="broken")
        self.invoke("read", "a")
        self.invoke(*wake, rc=3)
        self.edit("t2", turn=2)
        self.assertFalse(self.project()["wake_allowed"])
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        failed = self.invoke("watch")
        self.assertIn("wake_failed", {change["kind"] for change in failed["changes"]})
        self.assertEqual(failed["projects"][0]["state"], "in_progress")
        self.invoke("read", "a")
        self.invoke("wake", "a", "--turn", "2", rc=1)
        self.assertEqual(len(self.calls("hc", "send")), 3)

    def test_wait_config_removed(self):
        self.boot()
        self.lease.unlink()
        p = self.waiting()
        self.await_lease()
        config = self.home / "config/mgr/supervisor.json"
        config.write_text("invalid")
        self.assertTrue(self.invoke("status")["policy_error"])
        time.sleep(2)
        self.assertIsNone(p.poll())
        config.unlink()
        out, err = p.communicate(timeout=8)
        self.assertEqual(p.returncode, 1, (out, err))
        self.assertEqual(json.loads(out)["cause"], "not_enrolled")
        self.assertFalse(self.lease.exists())
        self.assertFalse(self.mgr("list")["enrolled"])

    def test_wait_stop(self):
        self.boot()
        self.lease.unlink()
        p = self.waiting()
        deadline = time.monotonic()+8
        while not self.lease.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.1)
        self.mgr("wait", rc=1)
        self.mgr("stop")
        self.assertEqual(json.loads(p.communicate(timeout=4)[0])["event"], "stopped")
        self.assertFalse(self.lease.exists())

    def test_transfer_and_expiry(self):
        self.boot()
        self.plain("t3", labels=self.term("t2")["labels"])
        item = self.assign()
        path = self.state / "directives" / (item["id"] + ".json")
        handoff = dict(old_ref="t2@2", successor_ref="t3@3", state="offered")
        put(self.record, dict(manager_ref="t2@2", handoff=handoff))
        self.assertEqual(self.project()["state"], "handoff")
        self.lease.unlink()
        p = self.waiting()
        time.sleep(1)
        self.assertIsNone(p.poll())
        self.assertEqual(read(path)["state"], "sent")
        put(self.record, dict(manager_ref="t3@3"))
        self.assertEqual(json.loads(p.communicate(timeout=6)[0])["event"], "stopped")
        self.assertEqual(self.receive("t3")["event"], "directive")
        self.assertEqual(read(path)["receiver_ref"], "t3@3")
        self.mgr("show", item["id"], rc=1)
        self.mgr("update", item["id"], "--state", "declined", "--note", "duplicate", me="t3")
        self.ready("t3")
        item = self.assign()
        item["history"][0]["at"] = portfolio.stamp(time.time()-601)
        put(self.state / "directives" / (item["id"] + ".json"), item)
        self.assertEqual(self.mgr("show", item["id"], me="t3")["state"], "expired")

    def test_priority(self):
        t = dict(status=dict(state="working"))
        def state(offered=False, others=(), work=(), ready=True):
            return terms.classify(t, offered, others, [dict(state=k) for k in work], ready, False)
        self.assertEqual(state(True, ["blocked"]), "handoff")
        self.assertEqual(state(False, ["error"], ["question"]), "attention")
        self.assertEqual(state(work=["accepted", "question"]), "question")
        self.assertEqual(state(work=["sent"]), "in_progress")
        self.assertEqual(state(others=["working"]), "busy")
        self.assertEqual(state(), "ready")
        self.assertEqual(state(ready=False), "busy")
        with patch("mgr_portfolio.time.time", return_value=100):
            self.assertTrue(terms.fresh(dict(ref="t", at=portfolio.stamp(10)), "t"))
            self.assertFalse(terms.fresh(dict(ref="t", at=portfolio.stamp(9)), "t"))

    def test_watch_and_usage(self):
        summary = dict(home={}, report=dict(due=False), paused=False, directives=[], projects=[])
        with patch.object(sup, "WATCH", self.home / "watch.json"):
            self.assertTrue(sup.changes(summary))
            self.assertFalse(sup.changes(summary))
            summary["report"]["due"] = True
            self.assertEqual(sup.changes(summary)[0]["kind"], "report")
            self.assertFalse(sup.changes(summary))
        observed = portfolio.stamp(1)
        data = usage.windows({"five_hour": dict(used_percentage=10, resets_at=2)}, observed)
        self.assertEqual((data["state"], data["observed_at"]), ("unknown", observed))

    def test_scenes(self):
        rules = (TOOLS.parent / "skills/mgr/references/core/autonomy.md").read_text()
        rows = rules.split("| 調整可能なキー |")[1].split("\n\n対象や")[0]
        keys = set(re.findall(r"^\| \x60(\w+)\x60 \|", rows, re.M))
        self.assertEqual(keys, portfolio.SCENES | portfolio.FIXED)


class TestCard(unittest.TestCase):
    def errors(self, card, **kwargs):
        with self.assertRaises(terms.hc.Failure) as failure:
            cards.validate(json.dumps(card), "other", **kwargs)
        return " ".join(failure.exception.data["errors"])

    def test_all_errors(self):
        with self.assertRaises(terms.hc.Failure) as failure:
            cards.validate("plain", "other")
        self.assertIn("options", failure.exception.data["hint"])
        invalid = dict(kind="decision", blocks="task", title="x"*41, background="前のメッセージ",
                       if_ignored="a"*40, options=[dict(label="1. 選ぶ", good="C-" + "0"*3)])
        errors = self.errors(invalid)
        for name in ("case", "now", "title", "background", "if_ignored", "options:", "options.0.result",
                     "options.0.good", "options.0.bad", "options.0.label", "recommend", "blocked"):
            self.assertIn(name, errors)
        for label in ("a.", "(1)", "2a", "Q3", "１．"):
            self.assertIn("label", self.errors(dict(CARD, options=[dict(OPTION, label=label), CARD["options"][1]])))
        self.assertIn("blocked", self.errors(dict(CARD, blocks="none")))
        self.assertIn("lapse", self.errors(dict(CARD, lapse=dict(on="2030-01-01", what="終了"))))
        self.assertIn("due", self.errors(dict(ACTION, due=portfolio.stamp())))
        self.assertIn("lapse.on", self.errors(dict(ACTION, lapse=dict(on="2030-02-30", what="終了"))))
        self.assertIn("1200", self.errors(dict(ACTION, steps=["あ"*200]*8)))
        self.assertIn("900", self.errors(dict(CARD, case="あ"*150, now="い"*120, background="う"*250,
                                              options=[dict(label="選ぶ", result="え"*80, good="お"*80,
                                                            bad="か"*80)]*2)))
        steps = ["`" + "x"*198 + "`"]*8
        cards.validate(json.dumps(dict(ACTION, steps=steps, effects="あ"*200)), "other")
        self.assertIn("steps.0", self.errors(dict(ACTION, steps=["あ"*201])))

    def test_label_prefixes(self):
        invalid = ("①短くする|⑴短くする|ⓐ短くする|Ⅰ短く|【a】短くする|[a] 短く|(1)短く|（ａ）短く|a|1|ア|a. 短く|"
                   "A 短く|a短く|a-短く|a、短く|e. 短く|1. 短く|1.短く|１）短く|1a 短く|2a|1a短く|2a短く|Q8 短く|"
                   "b：短く|ア. 短く|一、短く|案1 短く|案A|A案で進める|第1案で進める|選択肢2|パターン1|プランA|"
                   "案一で進める|案一|選択肢あ|選択肢二 短く|プラン一|パターンいで進める|案ア|案(1) 短く|"
                   "プラン（ａ）で進める|第一案で進める|ア案で進める|い案|"
                   "案1スタート|案2バックアップ|案Aテスト|選択肢１ー短く|プランＢー長く")
        valid = ("3D表示にする|2.0系に上げる|3 日待つ|3日待つ|A4で印刷する|AI に任せる|B社に頼む|CI を待つ|"
                 "a11y を直す|1:1で比べる|10%だけ試す|API を変える|「A」列を消す|案内を出す|プラン変更を待つ|"
                 "a-z順に並べる|24時間待つ|1 短くする|アプリを直す|一部だけ直す|2段階で出す|案一覧を出す|"
                 "プラン一式を渡す|案一つに絞る|選択肢を増やす|案を出す|案の見直しをする|案ありで進める|"
                 "プランに従う|プランニングを省く|パターンマッチで探す|お案内を送る|アイデア案を集める|"
                 "プラン（3日）を使う|一案として残す")
        for label in invalid.split("|"):
            with self.subTest(label=label):
                card = dict(CARD, background="", options=[dict(OPTION, label=label), CARD["options"][1]])
                errors = self.errors(card)
                self.assertIn("label", errors)
                self.assertIn("background", errors)
        for label in valid.split("|"):
            with self.subTest(label=label):
                card = dict(CARD, background="ABC-1234 HTTPC-500", options=[dict(OPTION, label=label), CARD["options"][1]])
                cards.validate(json.dumps(card), "other")

    def test_due_and_length(self):
        for due in (portfolio.stamp(), "公開の前まで", dict(before="公開の前まで"), dict(at=portfolio.stamp()),
                    dict(at=portfolio.stamp(), reason="x"*61)):
            self.assertIn("reason", self.errors(dict(CARD, due=due)))
        for due in (dict(at=portfolio.stamp(), reason="確認"), dict(before="公開の前まで", reason="確認")):
            card = cards.validate(json.dumps(dict(CARD, due=due)), "other")
            q = dict(card, scene="other", at=portfolio.stamp(), answer=None, number="Q1")
            row = cards.describe(q, "a", "担当", "窓口", "waiting", time.time())
            self.assertIn("（確認）", row["deadline"])
            self.assertIn("どの選択肢でもなければ、Q1", row["reply"])
        steps = ["https://example.com/" + "あ"*160]*8
        self.assertIn("1200", self.errors(dict(ACTION, steps=steps)))
        self.assertIn("この操作", cards.priority(dict(ACTION, blocks="none"), time.time())[2])

    def test_answer_number_fallback(self):
        waiting = [dict(id="old"), dict(id="new", number="Q5")]
        with patch.object(cards, "load", return_value={"old": "Q3"}):
            self.assertEqual(cards.answer_numbers(waiting, lookup=True), ["Q3", "Q5"])
        with patch.object(cards, "load", side_effect=OSError):
            self.assertEqual(cards.answer_numbers(waiting, lookup=True), ["old", "Q5"])

    def test_display_names(self):
        for reason, message in cards.END_REASONS.items():
            row = dict(state="closed", reason=reason, title="確認")
            self.assertIn(message, cards.summary(row))
        self.assertIn("しない", cards.summary(dict(state="done", answer=dict(choice="skip"), title="確認")))
        for choice, message in cards.CHOICES.items():
            self.assertIn(message, cards.summary(dict(state="done", answer=dict(choice=choice), title="確認")))
        self.assertIn("前提が変わったため", cards.summary(dict(state="closed", reason="unknown", title="確認")))
        self.assertIn("理由", cards.summary(dict(state="withdrawn", reason="理由", title="確認")))

    def test_answer_sections(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        cases = [
            ("a", None, "Q8 a|Ｑ８　Ａ|Q 8 a|Q8a|8a|8 a|Q8 の a|Q8「a」|Q8 aで|Q8 a CI が通ったら|"
             "Q8 a、PR の題名は直して|Q8 a Q7 b|Q7 は b、Q8 は a|Q8 と Q7 は a|Q7、Q8 a|Q8 マージして|"
             "それでいい|a|a でお願い|v2 で a|Q8 a https://example.com/b|Q8 a `Q7 b`"),
            ("a", "quote_mismatch", "Q8 b|Q8b|Q8 の b|Q8のb|Q8. b|Q8。b|Q8=b|Q8-b|Q8→b|Q8(b)|Q8「b」|"
             "Q8でb|Q8 案b|Q8、やっぱりb|8 b|8b|8のb|b|b で|Q8 bCIを直してほしい|Q8 build が落ちる|"
             "Q8 CIが通ったらマージして|Q8 a じゃなくて b|Q8 a。b は遅れるので|Q7 a|2a|2 a|1. a 2. b|"
             "Q8 じゃなくて Q7 a|Q8 はマージして、Q7 は b"),
            ("a", "not_an_answer", "Q8 ? 本番は|Q8？|Q8、? 理由|Q8 a？"),
            ("b", None, "Q8 b CIを直してほしい|Q8 b、2か所直して|Q8 は b"),
            ("b", "quote_mismatch", "Q8 bCIを直してほしい|Q8 b2か所直して"),
            ("other", None, "Q8 来週まで待って|Q8 a と b の両方|Q7 は b、Q8 は任せる"),
            ("other", "quote_mismatch", "Q7 任せる"),
            ("a", None, "`Q8 a`|Q8 `a`|`Q8` a|Q8 a `make test` が通ったら|Q8 a（https://example.com/b）"),
            ("a", "quote_mismatch", "`Q8 b`|Q8 `b`|`Q8` b|`b`|`Q7 a`|`8 b`|Q8 a `Q8 b`|Q8 a、`b` の文言も使って|"
             "Q8（https://example.com/120）b|Q8 https://example.com/120,b"),
            ("a", "not_an_answer", "`Q8 ? 何`|Q8 `? 何`"),
            ("done", None, "Q9 済んだ|Q9「済んだ」|Q9 終わりました|9 済んだ|済んだ|Q9 済んだ。鍵は保存していない|"
             "Q8 a、Q9 済んだ|Q9 OK|Q9 完了しました|Q9 済んだから次へ進んで|Q9 済んだ。コピーはできなかった|"
             "`Q9 済んだ`|Q9 `済んだ`"),
            ("done", "quote_mismatch", "Q9 しない|Q9「しない」|Q9 はしない|Q9、やっぱりしない|Q9 まだ済んだとは言えない|"
             "Q9 終わっていない|Q9 未完了|Q9 a|6 済んだ|Q8 済んだ|Q9 と言ったけど Q8 a|"
             "Q9 しません|Q9 やりません|Q9 完了していない|Q9 完了していません|Q9 完了しない|Q9 完了できません|"
             "Q9 終わったとは言えない|Q9 終わったわけではない|Q9 終わりません|Q9 終わらなかった|"
             "Q9 済んだか分からない|Q9 済んでいません|Q9 できなかった|`Q9 しない`|Q9 `しない`"),
            ("done", "not_an_answer", "Q9 ? タブがない"),
            ("skip", None, "Q9 しない|Q9 はしない|Q9、やらない|しない|Q8 a、Q7 は b、Q9 はしない|"
             "Q9 しません|Q9 やりません|`Q9 しない`"),
            ("skip", "quote_mismatch", "Q9 済んだ|Q9 完了|Q9 まだやっていない|Q9 完了していない|Q9 できなかった|`Q9 済んだ`"),
        ]
        for choice, cause, quotes in cases:
            for quote, manager in product(quotes.split("|"), (None, "manager")):
                with self.subTest(choice=choice, quote=quote, manager=manager), patch.object(sup.directives, "save") as save:
                    action = choice in ("done", "skip")
                    q = dict(ACTION if action else CARD, number="Q9" if action else "Q8", rev=1,
                             scene="other", id="question", answer=None)
                    item = dict(id="item", questions=[q], state="question", history=[])
                    args = SimpleNamespace(by="user", file=Mock())
                    args.file.read_text.return_value = json.dumps(dict(quote=quote, rev=1, choice=choice, text="回答"))
                    if cause:
                        before = json.dumps(item)
                        with self.assertRaises(terms.hc.Failure) as failure:
                            sup.directives.answer(item, q, args, {}, manager)
                        self.assertEqual(failure.exception.data["cause"], cause)
                        self.assertEqual(json.dumps(item), before)
                        save.assert_not_called()
                    else:
                        result = sup.directives.answer(item, q, args, {}, manager)
                        self.assertEqual(result["answer"]["quote"], quote)
                        save.assert_called_once_with(item)

    def test_quotes(self):
        q = dict(CARD, number="Q8", rev=1)
        for quote in ("Ｑ８　Ａ", "8a", "Q8 a Q2 b", "それでいい", "Q8は、A"):
            cards.match_quote(q, quote, "a")
        for quote in ("Q9 a", "Q8 b", "Q81 a", "2a", "b", "Ｑ８：ｂ", "Q8 a Q8 b"):
            with self.assertRaises(terms.hc.Failure) as failure:
                cards.match_quote(q, quote, "a")
            self.assertEqual(failure.exception.data["cause"], "quote_mismatch")
        with self.assertRaises(terms.hc.Failure):
            cards.match_quote(dict(number="Q8"), "Q9 a", None)
        cards.match_quote(dict(number="Q8"), "2a", None)
        for choice, quote in (("done", "Q8 しない"), ("skip", "Q8 は済んだ")):
            with self.assertRaises(terms.hc.Failure):
                cards.match_quote(dict(ACTION, number="Q8"), quote, choice)

    def test_time_order_and_lapse(self):
        now = time.time()
        at = portfolio.stamp(now)
        q = dict(ACTION, number="Q3", at=at, scene="other", answer=None)
        past = dict(q, number="Q4", lapse=dict(on="2000-01-01", what="表示が消える"))
        self.assertLess(cards.sort_key(past, now), cards.sort_key(q, now))
        self.assertEqual(cards.priority(past, now), cards.priority(q, now))
        row = cards.describe(past, "a", "担当", "窓口", "waiting", now)
        self.assertIn("2000年1月1日（土）に、表示が消える", cards.summary(row))
        self.assertEqual(row["deadline"], "締め切りはありませんが、2000年1月1日（土）に次のことが起きます: 表示が消える。")
        self.assertIn(ACTION["blocked"], row["urgency_reason"])
        self.assertIsNone(cards.deadline(past))
        due = dict(CARD, number="Q1", at=at, due=dict(at=portfolio.stamp(now+86400), reason="確認"))
        self.assertEqual(cards.priority(due, now)[0], 0)
        self.assertEqual(cards.priority(due, now-1)[0], 1)
        self.assertLess(cards.sort_key(due, now), cards.sort_key(dict(due, number="Q2"), now))
        before = dict(due, due="公開の前まで")
        self.assertIsNone(cards.deadline(before))
        self.assertEqual(cards.priority(before, now)[0], 1)

    def test_locations(self):
        shown = {"t1@1": ({"name": "main"}, {"name": "one"}), "t2@3": ({"name": "main"}, {"name": "two"})}
        q = dict(ACTION, number="Q1", at=portfolio.stamp(), scene="cli_prompt", terminals=["t1@1", "t2@2"],
                 answer=None)
        reply = cards.describe(q, "a", "担当", "窓口", "waiting", time.time(), shown)["reply"]
        self.assertIn("Herdr のタブのまとまり「main」にある「one」のタブ、確認画面の出ている端末", reply)
        self.assertNotIn("two", reply)

    def test_legacy_local_only(self):
        for q in (dict(scene="cli_prompt"), dict(scene="merge_approval", github_only=True)):
            row = cards.describe(dict(q, number="Q1", body="以前の内容", at=portfolio.stamp(), answer=None),
                                 "a", "担当", "窓口", "waiting", time.time())
            self.assertEqual(row["kind"], "action")
            self.assertNotIn("しない", row["reply"])
            self.assertIn("Q1 ?", row["reply"])


class TestAuthorInbox(Sandbox):
    def test_numbered_answers(self):
        key = self.accepted()
        first = self.ask(key, "other")
        self.assertEqual(dict(first, existing=True), self.ask(key, "other"))
        put(self.card, dict(CARD, options=CARD["options"][::-1], background="別の説明"))
        error = self.ask(key, "other", rc=1)
        self.assertEqual((error["cause"], error["number"]), ("content_changed", first["number"]))
        self.assertEqual(error["changed"], ["background", "options"])
        self.assertIn("withdraw", error["hint"])
        self.assertEqual(self.invoke("inbox", first["question_id"], "--json")["item"]["number"], first["number"])
        put(self.file, dict(rev=1, quote="ok"))
        self.assertIn("choice", self.answer(first["number"], "user", rc=1)["missing"])
        put(self.card, dict(CARD, title="色を変えますか", target="v1", blocks="project"))
        second = self.ask(key, "other")
        numbers = [second["number"], first["number"]]
        rows = self.invoke("inbox", "--json")["decisions"]
        self.assertEqual([r["number"] for r in rows], numbers)
        self.assertEqual([w["question"]["number"] for w in self.invoke("status")["waiting_user"]], numbers)
        self.assertEqual([q["number"] for q in self.mgr("show", key)["questions"]], numbers[::-1])
        quote = numbers[0] + " a、" + numbers[1] + " は b"
        for invalid, cause in ((dict(choice="a", rev=0), "changed"), (dict(choice="b"), "quote_mismatch"),
                               (dict(choice="d"), "invalid_choice"), (dict(choice="other"), "invalid_text"),
                               (dict(quote=numbers[1] + " a"), "quote_mismatch"),
                               (dict(quote=numbers[0] + " ? why"), "not_an_answer")):
            put(self.file, dict(dict(quote=quote, rev=1, choice="a"), **invalid))
            self.assertEqual(self.answer(numbers[0], "user", rc=1)["cause"], cause)
        put(self.file, dict(choice="a", rev=1, quote=quote))
        reply = self.answer(numbers[0], "user")["answer"]
        self.assertEqual(self.answer(numbers[0], "user", rc=1)["cause"], "answered")
        self.assertEqual(self.receive()["number"], numbers[0])
        self.assertEqual(self.mgr("show", key)["questions"][1]["answer"], reply)
        self.assertEqual([reply[k] for k in ("number", "rev", "title", "choice", "label", "quote")],
                         [numbers[0], 1, "色を変えますか", "a", CARD["options"][0]["label"], quote])
        self.assertIn("まだ受け取っていません", self.invoke("inbox"))
        self.mgr("receive", numbers[0])
        self.assertIn("実行待ち", self.invoke("inbox"))
        put(self.file, dict(choice="b", rev=1, quote=quote))
        direct = self.mgr("answer", numbers[1], "--file", self.file)["answer"]
        self.assertEqual(direct["label"], CARD["options"][1]["label"])
        self.assertEqual(direct["via"], "manager")
        self.assertEqual(direct["quote"], quote)
        self.mgr("update", key, "--state", "done", "--decisions", "[]", "--note", "done")
        result = self.invoke("inbox", "--json")
        self.assertFalse(result["unfinished"])
        self.assertEqual(self.mgr("withdraw", numbers[0], "--answered", "--reason", "late", rc=1)["cause"],
                         "transition")
        self.assertEqual(len(result["recent"]), 2)
        events = result["recent"][0]["events"]
        self.assertEqual([e["event"] for e in events], ["asked", "answered", "received", "updated"])
        self.invoke("report", "--done")
        self.assertEqual(self.invoke("inbox", "--json")["recent"][0]["events"], events)
        self.assertFalse(self.invoke("inbox", "--json", "--since", portfolio.stamp(time.time()+60))["recent"])

    def test_offline_and_legacy(self):
        key = self.accepted()
        number = self.ask(key)["number"]
        self.assertFalse(self.invoke("inbox", "--json")["decisions"])
        self.invoke("escalate", number)
        self.mgr("ask", key, "--scene", "other", "--file", self.action)
        path = self.state / "directives" / (key + ".json")
        d = read(path)
        q = d["questions"][0]
        d["questions"][0] = dict(id=q["id"], scene=q["scene"], answer=None, answerer="user",
                                 body="old question", at=q["at"], due=q["at"], escalated=q["escalated"])
        put(path, d)
        before = path.read_bytes()
        self.edit("t1", state="finished")
        result = self.invoke("inbox", "--json", me="")
        old = result["decisions"][0]["number"]
        self.assertNotEqual(old, result["actions"][0]["number"])
        self.assertEqual(result["decisions"][0]["deadline"], cards.date_text(q["at"]))
        self.assertNotIn("どの選択肢", result["decisions"][0]["reply"])
        self.assertIn("旧形式", self.invoke("inbox", old, me=""))
        self.assertIn("old question", self.invoke("inbox", old, me=""))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.mgr("list")["directives"][0]["questions"][0]["number"], old)
        put(self.file, dict(text="keep", quote="1a"))
        self.mgr("answer", old, "--file", self.file)
        self.assertNotIn("number", read(path)["questions"][0])

    def test_sections_and_detail(self):
        key = self.accepted()
        for i in range(6):
            card = dict(CARD, title=f"質問{i}")
            if i < 5:
                card.pop("blocked")
                card["blocks"] = "none"
            put(self.card, card)
            self.ask(key, "other")
        action = self.mgr("ask", key, "--scene", "other", "--file", self.action)["number"]
        task = self.root / "tasks" / "TASK-local" / "status.txt"
        task.parent.mkdir(parents=True)
        task.write_text("ユーザ判断待ち")
        short = self.invoke("inbox")
        self.assertIn("判断 6件", short)
        self.assertIn("ほか 1件", short)
        self.assertLess(short.index("質問5"), short.index("質問0"))
        self.assertNotIn("質問4", short)
        self.assertIn("質問4", self.invoke("inbox", "--all"))
        self.assertIn("直接頼んだ作業", short)
        self.assertNotIn(task.parent.name, short)
        detail = self.invoke("inbox", action)
        for expected in ("ありません。", "放置すると", "入力欄", action + " ?", "済んだ", "しない"):
            self.assertIn(expected, detail)
        self.assertRegex(detail, r"\d{4}年\d+月\d+日（.）\d\d:\d\d")
        self.mgr("withdraw", action, "--reason", "不要")
        self.assertIn("不要", self.invoke("inbox"))

    def test_pr_details(self):
        key = self.accepted()
        raw = json.loads(MERGE_CARD)
        put(self.card, raw)
        item = self.mgr("update", key, "--state", "pr", "--card", self.card, "--decisions", "[]",
                        "--pr", "https://github.com/example/project/pull/1",
                        "--sha", self.git(self.root, "rev-parse", "HEAD"))
        repeat = self.mgr("update", key, "--state", "pr", "--card", self.card, "--decisions", "[]",
                          "--pr", item["pr"], "--sha", item["sha"])
        self.assertTrue(repeat.pop("existing"))
        self.assertIn("--note", repeat.pop("hint"))
        self.assertEqual(item, repeat)
        for field in ("title", "background"):
            put(self.card, dict(raw, **{field: "差し替えますか"}))
            error = self.mgr("update", key, "--state", "pr", "--card", self.card, "--decisions", "[]",
                             "--pr", item["pr"], "--sha", item["sha"], rc=1)
            self.assertEqual((error["cause"], error["number"], error["changed"]),
                             ("content_changed", item["number"], [field]))
            self.assertIn("accepted", error["hint"])
        self.assertEqual(self.mgr("show", key)["questions"], item["questions"])
        row = self.invoke("inbox", item["number"], "--json")["item"]
        self.assertEqual(row["options"][0]["label"], "この版を取り入れる（マージする）")
        detail = self.invoke("inbox", item["number"])
        for expected in (item["pr"], item["sha"][:7], "ありません", "急ぎの度合い", "選ぶと"):
            self.assertIn(expected, detail)
        self.assertNotIn(item["sha"], detail)
        self.assertIn("あなたの操作は要りません", detail)
        self.assertTrue(row["reply"].endswith("内容が変わったら、改めて聞きます。"))
        put(self.home / "pr.json", dict(state="OPEN", headRefOid=item["sha"]))
        put(self.file, dict(choice="a", rev=1, quote=f'`{item["number"]} b`'))
        self.assertEqual(self.answer(item["number"], "user", rc=1)["cause"], "quote_mismatch")
        error = self.mgr("answer", item["number"], "--file", self.file, rc=1)
        self.assertEqual(error["cause"], "quote_mismatch")
        self.assertIn("条件は続けて書けます。どの選択肢でもなければ、", detail)
        self.assertIn(CARD["blocked"], detail)
        put(self.file, dict(choice="a", rev=1, quote=item["number"] + " a"))
        self.answer(item["number"], "user")


class TestDirectives(Sandbox):
    def register_pr(self, key):
        return self.mgr("update", key, "--state", "pr", "--card", MERGE_CARD,
                        "--pr", "https://github.com/example/project/pull/1",
                        "--sha", self.git(self.root, "rev-parse", "HEAD"), "--decisions", "[]")

    def test_withdraw(self):
        key = self.accepted()
        qid = self.ask(key)["question_id"]
        for state in ("pr", "done", "failed"):
            error = self.mgr("update", key, "--state", state, rc=1)
            self.assertEqual(error["cause"], "question_open")
            self.assertEqual(error["questions"][0]["id"], qid)
            self.assertIn("withdraw", error["hint"])
        self.mgr("withdraw", qid, "--reason", " ", rc=1)
        self.assertEqual(self.mgr("withdraw", qid, "--reason", "resolved")["state"], "accepted")
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "closed")
        pr = self.register_pr(key)
        old, current = pr["questions"]
        self.assertIsNone(old["answer"])
        self.assertEqual(old["reason"], "resolved")
        self.assertFalse(pr["decisions"])
        self.assertEqual(self.mgr("update", key, "--state", "done", rc=1)["cause"], "question_open")
        self.assertEqual(self.mgr("withdraw", current["id"], "--reason", "retry")["state"], "pr")

    def test_withdraw_race(self):
        key = self.accepted()
        qid = self.ask(key)["question_id"]
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(self.answer, qid, "user", rc=None)
            b = pool.submit(self.mgr, "withdraw", qid, "--reason", "resolved", rc=None)
            self.assertEqual(sorted([a.result()[0], b.result()[0]]), [0, 1])
        q = self.mgr("show", key)["questions"][0]
        self.assertNotEqual(bool(q["answer"]), bool(q.get("closed")))
        self.assertEqual(bool(q["answer"]), a.result()[0] == 0)

    def test_merge_requires_pr(self):
        key = self.accepted()
        url = "https://github.com/example/project/pull/1"
        target = url + " " + self.git(self.root, "rev-parse", "HEAD")
        for value in (url, target):
            error = self.mgr("ask", key, "--scene", "merge_approval", "--target", value,
                             "--file", self.file, rc=1)
            self.assertEqual(error["cause"], "use_pr")
        # Simulate a question recorded before PR registration was mandatory.
        qid = self.ask(key)["question_id"]
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        item["questions"][0].update(scene="merge_approval", target=target)
        put(path, item)
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.assertEqual(self.mgr("answer", qid, "--file", self.file, rc=1)["cause"], "use_pr")
        self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "use_pr")
        self.assertIsNone(self.mgr("show", key)["questions"][0]["answer"])
        self.mgr("withdraw", qid, "--reason", "replace")
        self.assertTrue(self.register_pr(key)["questions"][0]["closed"])

    def test_pr_changed_while_busy(self):
        key = self.accepted()
        pr = self.register_pr(key)
        qid = pr["questions"][0]["id"]
        self.ready()
        other = self.assign()
        self.guards.pop("t2").close()
        self.lease.unlink()
        put(self.home / "pr.json", dict(state="OPEN", headRefOid="0"*40))
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.assertEqual(self.mgr("answer", qid, "--file", self.file, rc=1)["cause"], "closed")
        self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "closed")
        self.assertEqual(self.receive()["reason"], "sha_changed")
        self.assertEqual(self.mgr("update", key, "--state", "accepted", "--task", "example", rc=1)["cause"], "busy")
        self.invoke("cancel", other["id"])
        self.mgr("update", key, "--state", "accepted", "--task", "example")
        self.assertNotEqual(self.register_pr(key)["questions"][-1]["id"], qid)

    def test_pr_late_answer(self):
        key = self.accepted()
        qid = self.register_pr(key)["questions"][0]["id"]
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        put(self.home / "pr.json", dict(state="OPEN"))
        self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "pr_unknown")
        (self.home / "pr.json").unlink()
        self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "closed")
        self.assertEqual(self.receive()["pr_state"], "merged")
        self.assertIsNone(self.mgr("show", key)["questions"][0]["answer"])


    def test_parallel(self):
        self.setup_home()
        other = self.repo("second")
        self.invoke("link", "b", other)
        put(self.portfolio, dict(projects=[self.spec, dict(id="b", repo="example/second")]))
        (self.goal.parent / "b.md").write_text(GOAL)
        self.save()
        self.setup_manager()
        self.ready()
        self.plain("t3")
        self.setup_manager("t3", other)
        self.ready("t3")
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: self.assign(rc=None)[0], range(2)))
        self.assertEqual(sorted(replies), [0, 1])
        self.assign("b")
        self.assertEqual(sum(len(p["directives"]) for p in self.invoke("status")["projects"]), 2)
        self.assertFalse(self.calls("hc", "send"))

    def test_supervisor_replacement(self):
        self.boot()
        item = self.assign()
        key = item["id"]
        self.edit("t1", state="finished")
        self.plain("t3")
        for _ in range(2):
            self.invoke("adopt", me="t3")
        registry = self.state / "current.json"
        self.assertEqual(read(registry)["refs"], ["t1@1", "t3@3"])
        self.edit("t1", state="live")
        self.invoke("cancel", key, me="t1", rc=1)
        self.lease.unlink()
        self.assertEqual(self.receive()["event"], "directive")
        self.assertTrue(self.mgr("show", key)["verified"])
        self.mgr("update", key, "--state", "accepted", "--task", "example")
        q = self.ask(key)["question_id"]
        put(self.file, dict(CHOICE, choice="a", rev=1, text="ok"))
        self.answer(q, me="t3")
        self.assertEqual(self.receive()["event"], "answer")
        result = self.mgr("show", key)
        self.assertTrue(result["verified"])
        self.assertEqual(result["supervisor_ref"], item["supervisor_ref"])
        self.mgr("receive", q)
        self.mgr("update", key, "--state", "done", "--note", "result and evidence", "--decisions", "[]")
        registry.write_text("invalid")
        self.assertFalse(self.mgr("show", key)["verified"])

    def test_answer_race_and_validation(self):
        key = self.accepted()
        self.ask(key, "unknown", rc=1)
        self.ask(key, "must_stop", rc=1)
        qid = self.mgr("ask", key, "--scene", "must_stop", "--target", "operation",
                       "--file", self.card)["question_id"]
        self.assertEqual(self.project()["state"], "question")
        put(self.file, dict(CHOICE, choice="a", rev=1, text="decision"))
        self.answer(qid, rc=1)
        self.answer(qid, "user", rc=1)
        put(self.file, dict(choice="a", rev=1, text="ok", quote="yes"))
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.answer, qid, "user", rc=None)
            b = pool.submit(self.mgr, "answer", qid, "--file", self.file, rc=None)
            self.assertEqual(sorted([a.result()[0], b.result()[0]]), [0, 1])
        self.assertEqual(self.mgr("show", key)["state"], "accepted")
        self.assertFalse(self.calls("hc", "send"))

    def test_status_preserves_decisions_file(self):
        self.boot()
        self.invoke("status")
        path = self.state / "decisions.json"
        os.utime(path, (1, 1))
        before = path.stat().st_mtime_ns
        self.invoke("status")
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_policy_report(self):
        key = self.accepted()
        q = self.ask(key)
        self.assertEqual(q["answerer"], "supervisor")
        put(self.policy, dict(supervisor_answers=[]))
        self.save()
        self.assertEqual(self.project()["questions"][0]["answerer"], "user")
        put(self.file, dict(CHOICE, choice="a", rev=1, text="decision"))
        self.answer(q["question_id"], rc=1)
        put(self.policy, {})
        self.save()
        self.answer(q["question_id"])
        self.assertEqual(self.receive()["event"], "answer")
        self.mgr("receive", q["question_id"])
        put(self.file, dict(CHOICE, project="a"))
        self.invoke("note", "--file", self.file)
        self.mgr("update", key, "--state", "done", "--note", "result: evidence",
                 "--decisions", json.dumps([CHOICE]))
        rows = self.invoke("report")["decisions"]
        self.assertEqual(len(rows), 3)
        self.invoke("report", "--done")
        self.assertEqual(self.invoke("report")["decisions"], [])

    def test_assign_condition(self):
        self.boot()
        self.file.write_text("## 達成条件\nexample")
        self.invoke("assign", "a", "--kind", "work", "--file", self.file, rc=2)
        for value in ("", " ", "one\ntwo", "one\r", "あ"*201):
            self.assign(condition=value, rc=1)
        self.assertFalse(self.project()["directives"])
        self.assertEqual(self.assign(condition="あ"*200)["condition"], "あ"*200)

    def test_missing_fields(self):
        key = self.accepted()
        done = ("update", key, "--state", "done", "--note", "proof")
        error = self.mgr(*done, rc=1)
        self.assertEqual(error["cause"], "invalid")
        self.assertEqual(error["missing"], ["decisions"])
        self.assertEqual(self.mgr("update", key, "--state", "pr", rc=1)["missing"],
                         ["pr", "sha", "decisions", "card"])
        for value in ("", " "):
            error = self.mgr("update", key, "--state", "pr", "--pr", value, "--decisions", "[]", rc=1)
            self.assertEqual(error["missing"], ["pr", "sha", "card"])
        data = [dict(CHOICE, why=" "), dict(CHOICE, impact="")]
        self.assertEqual(self.mgr(*done, "--decisions", json.dumps(data), rc=1)["missing"], ["why", "impact"])
        put(self.file, dict(choice="a", rev=1, text="yes"))
        self.assertEqual(self.invoke("note", "--file", self.file, rc=1)["missing"],
                         ["what", "why", "impact", "revert", "project"])
        q = self.ask(key)["question_id"]
        self.assertEqual(self.answer(q, rc=1)["missing"], ["why", "impact", "revert"])
        self.assertEqual(self.answer(q, "user", rc=1)["missing"], ["quote"])
        put(self.file, dict(choice="a", rev=1, text="yes", quote="ok"))
        self.answer(q, "user")
        self.receive()
        self.mgr("receive", q)
        self.assertEqual(self.mgr(*done, "--decisions", "[]")["state"], "done")

    def test_pause_ready(self):
        self.boot()
        self.assertEqual(self.project()["state"], "ready")
        self.invoke("pause")
        self.assertEqual(self.assign(rc=1)["cause"], "paused")
        self.assertEqual(self.invoke("start", "a", rc=1)["cause"], "paused")
        self.assertEqual(self.invoke("wake", "a", "--turn", "1", rc=1)["cause"], "paused")
        self.assertEqual(self.answer("example", rc=1)["cause"], "paused")
        self.invoke("resume")
        self.assertEqual(self.assign()["state"], "sent")

    def test_pause(self):
        key = self.accepted()
        q = self.ask(key)["question_id"]
        self.invoke("pause")
        self.assign(rc=1)
        self.invoke("start", "a", rc=1)
        self.invoke("wake", "a", "--turn", "1", rc=1)
        self.assertEqual(self.receive()["event"], "unattended")
        put(self.file, dict(CHOICE, choice="a", rev=1, text="ok", quote="yes"))
        self.assertEqual(self.answer(q, rc=1)["cause"], "paused")
        self.answer(q, "user")
        self.assertEqual(self.receive()["event"], "answer")
        self.invoke("resume")
        q = self.ask(key)["question_id"]
        self.edit("t1", state="finished")
        self.assertEqual(self.receive()["question_id"], q)
        self.edit("t1", state="live")
        self.answer(q, "user")
        self.receive()
        self.ask(key)
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        item["questions"][-1]["at"] = portfolio.stamp(time.time()-601)
        put(path, item)
        self.assertEqual(self.receive()["event"], "unattended")

    def test_invalid_update_and_pr(self):
        key = self.accepted()
        for state in ("received", "question", "pr", "done", "failed"):
            self.mgr("update", key, "--state", state, rc=1)
        pr = self.mgr("update", key, "--state", "pr", "--card", MERGE_CARD,
                      "--pr", "https://github.com/example/project/pull/1",
                      "--sha", self.git(self.root, "rev-parse", "HEAD"), "--decisions", "[]")
        question = pr["questions"][0]
        self.assertIn(self.git(self.root, "rev-parse", "HEAD"), question["target"])
        self.assertFalse(question["github_only"])
        put(self.file, dict(choice="a", rev=1, text="merge", quote="yes"))
        put(self.home / "pr.json", dict(state="OPEN", headRefOid=pr["sha"]))
        self.answer(question["id"], "user")
        (self.home / "pr.json").unlink()
        self.assertEqual(self.receive()["event"], "answer")
        self.assertEqual(self.receive()["pr_state"], "merged")
        path = self.state / "directives" / (key + ".json")
        put(path, dict(read(path), supervisor_ref="t5@5"))
        self.assertFalse(self.mgr("show", key)["verified"])
        put(path, dict(read(path), root=str(self.home)))
        self.mgr("show", key, rc=1)

    def test_error_and_cache(self):
        self.boot()
        (self.home / "fail-fetch").touch()
        self.mgr("list")
        self.assertEqual(self.project()["goal_error"], "fetch_failed")
        key = self.assign()["id"]
        self.lease.unlink()
        self.receive()
        self.mgr("update", key, "--state", "accepted", "--task", "task")
        q = self.ask(key)["question_id"]
        approvals = self.state / "approvals.json"
        data = read(approvals)
        data["home"]["sha"] = "0"*40
        put(approvals, data)
        self.assertTrue(self.invoke("status")["policy_error"])
        self.assertEqual(self.invoke("policy")["values"]["supervisor_answers"], [])
        put(self.file, dict(CHOICE, choice="a", rev=1, text="x"))
        self.answer(q, rc=1)
        self.assertEqual(self.mgr("show", key)["state"], "question")


class TestRecovery(Sandbox):
    def test_paused_receive_and_cancel(self):
        self.boot()
        item = self.assign()
        self.invoke("pause")
        self.lease.unlink()
        p = self.waiting()
        end = time.monotonic() + 10
        while not self.lease.exists():
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        self.assertEqual(self.mgr("show", item["id"])["state"], "sent")
        self.invoke("resume")
        self.assertEqual(json.loads(p.communicate(timeout=10)[0])["event"], "directive")
        self.invoke("cancel", item["id"], rc=1)
        self.mgr("update", item["id"], "--state", "accepted", rc=1)
        self.mgr("update", item["id"], "--state", "declined", "--note", "duplicate")
        self.ready()
        key = self.assign()["id"]
        self.goal.write_text(GOAL + "edit")
        self.save()
        self.assertEqual(self.mgr("show", key)["state"], "cancelled")

    def test_change_and_loss(self):
        self.spec["goal_path"] = "goal.md"
        self.setup_home()
        self.goal.write_text("## してはいけないこと\nexample")
        other = self.repo("second")
        self.invoke("link", "b", other)
        (self.goal.parent / "b.md").write_text(GOAL)
        put(self.portfolio, dict(projects=[self.spec, dict(id="b", repo="example/second")]))
        self.save()
        self.setup_manager()
        self.ready()
        self.assign(rc=1)
        (self.root / "goal.md").write_text("approved")
        self.commit(self.root)
        self.invoke("approve", "a", self.invoke("diff", "a")["to"], "--quote", "ok")
        item = self.assign()
        (self.root / "goal.md").write_text("changed")
        self.commit(self.root)
        result = self.invoke("status")
        self.assertEqual([p["goal"] for p in result["projects"]], ["changed", "ok"])
        self.assertEqual(self.mgr("show", item["id"])["state"], "cancelled")
        self.assign(rc=1)
        self.control.rename(self.home / "removed")
        self.control.mkdir()
        self.assertTrue(self.invoke("status")["policy_error"])
        self.assign(rc=1)

    def test_transfer_answer(self):
        key = self.accepted()
        q = self.ask(key)["question_id"]
        self.plain("t3", labels=self.term("t2")["labels"])
        put(self.record, dict(manager_ref="t3@3"))
        put(self.file, dict(CHOICE, choice="a", rev=1, text="chosen"))
        self.answer(q)
        self.assertEqual(self.receive()["event"], "stopped")
        self.assertEqual(self.receive("t3")["event"], "answer")

    def test_usage_and_settings(self):
        self.invoke("init", self.control)
        address = self.invoke("open")["address"]
        args = self.calls("hc", "run")[-1]
        self.assertEqual(args[args.index("--")+1:], ["claude", "/mgr-supervisor"])
        self.assertIn("--no-parent", args)
        self.assertNotIn("--settings", args)
        self.assertEqual(args[args.index("--cwd")+1], str(self.control))
        self.assertFalse((self.state / "claude-settings.json").exists())
        self.assertFalse(self.settings.exists())
        sid = terms.hc.identity(self.control)[1]
        labels = {"herdr.space": sid, "herdr.tab": sid + ".mgr-supervisor"}
        self.assertEqual(self.term(address)["labels"], labels)
        self.assertEqual(self.invoke("adopt", me=address)["usage_settings"], "ready")
        self.assertEqual(self.term(address)["labels"], {**labels, "mgr.kind": "supervisor"})
        limits = dict(five_hour=dict(used_percentage=12, resets_at=time.time()+600))
        subprocess.run([sys.executable, TOOLS / "mgr_usage.py"], env=self.env, check=True,
                       input=json.dumps(dict(rate_limits=limits)), text=True, capture_output=True)
        self.assertEqual(self.invoke("status", me=address)["usage"]["claude"]["windows"][0]["used_percent"], 12)
        self.assertEqual((self.state / "claude-usage.json").stat().st_mode & 0o777, 0o600)

    def test_unknown_goal_and_expiry_race(self):
        self.boot()
        item = self.assign()
        item["history"][0]["at"] = portfolio.stamp(time.time()-601)
        path = self.state / "directives" / (item["id"] + ".json")
        put(path, item)
        self.lease.unlink()
        p = self.waiting()
        self.invoke("status")
        end = time.monotonic()+10
        while not self.lease.exists():
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        self.assertEqual(read(path)["state"], "expired")
        self.mgr("stop")
        self.assertEqual(json.loads(p.communicate(timeout=6)[0])["event"], "stopped")


class TestReviewFixes(Sandbox):
    def await_condition(self, condition):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.05)

    def test_receive_and_expiry_contend(self):
        self.boot()
        item = self.assign()
        path = self.state / "directives" / (item["id"] + ".json")
        self.lease.unlink()
        # Hold both callers outside the state lock until the deadline has passed.
        fake = self.bin / "hc"
        fake.write_text(fake.read_text().replace('(home / "paused").touch()',
                        '(home / ("paused-" + os.environ["HC_TERMINAL_ID"])).touch()'))
        self.env["PAUSE"] = "hc ls --label"
        proc = self.waiting()
        with ThreadPoolExecutor(1) as pool:
            status = pool.submit(self.invoke, "status")
            try:
                self.await_condition(lambda: all((self.home / ("paused-" + me)).exists()
                                                 for me in ("t1", "t2")))
                self.assertEqual(read(path)["state"], "sent")
                item["history"][0]["at"] = portfolio.stamp(time.time()-601)
                put(path, item)
            finally:
                (self.home / "release").touch()
            self.assertEqual([(d["id"], d["state"]) for d in status.result()["finished"]],
                             [(item["id"], "expired")])
        self.mgr("stop")
        self.assertEqual(json.loads(proc.communicate(timeout=6)[0])["event"], "stopped")
        self.assertEqual([e["state"] for e in read(path)["history"]], ["sent", "expired"])

    def test_stop_during_first_terminal_lookup(self):
        self.boot()
        self.lease.unlink()
        self.env["PAUSE"] = "hc get t2"
        proc = self.waiting()
        del self.env["PAUSE"]
        marker = self.lease.parent / f"t2.{proc.pid}.starting"
        self.await_condition((self.home / "paused").exists)
        self.mgr("stop", me="t1", rc=1)
        self.assertEqual(marker.read_text(), "")
        with ThreadPoolExecutor(1) as pool:
            stop = pool.submit(self.mgr, "stop")
            try:
                self.await_condition(lambda: stop.done() or (marker.exists() and marker.read_text()))
                self.assertFalse(stop.done())
                self.assertEqual(marker.read_text().strip(), read(self.record)["manager_ref"])
            finally:
                (self.home / "release").touch()
            self.assertEqual(stop.result()["event"], "stopped")
        self.assertEqual(proc.poll(), 0)
        self.assertEqual(json.loads(proc.communicate()[0])["event"], "stopped")
        self.assertFalse(marker.exists())
        self.assertFalse(self.lease.exists())
        self.ready()
        self.assertEqual(self.assign()["id"], self.receive()["id"])

    def test_stop_covers_registered_and_starting_waiters(self):
        self.boot()
        self.lease.unlink()
        active = self.waiting()
        self.await_condition(lambda: portfolio.load(self.lease, {}).get("at"))
        self.env["PAUSE"] = "hc get t2"
        pending = self.waiting()
        del self.env["PAUSE"]
        self.await_condition((self.home / "paused").exists)
        with ThreadPoolExecutor(1) as pool:
            stop = pool.submit(self.mgr, "stop")
            try:
                self.await_condition(lambda: active.poll() is not None)
                self.assertFalse(stop.done())
            finally:
                (self.home / "release").touch()
            self.assertEqual(stop.result()["event"], "stopped")
        for proc in (active, pending):
            self.assertEqual(proc.poll(), 0)
            self.assertEqual(json.loads(proc.communicate()[0])["event"], "stopped")

    def test_watch_retries_initial_manager_record(self):
        self.boot()
        self.lease.unlink()
        record = read(self.record)
        self.record.unlink()
        # The manager is visible but its record has not been published yet.
        self.env["PAUSE"] = "hc ls --json"
        with ThreadPoolExecutor(1) as pool:
            watch = pool.submit(self.invoke, "watch")
            try:
                self.await_condition((self.home / "paused").exists)
                put(self.record, record)
            finally:
                (self.home / "release").touch()
            result = watch.result()
        self.assertEqual(result["projects"][0]["state"], "busy")
        self.assertFalse(any(c["to"] == "unknown" for c in result["changes"]))

    def test_status_retries_reused_address_after_record_read(self):
        self.boot()
        tool = self.bin / "hc"
        tool.write_text(fixtures.FAKE.replace('pause = os.getenv("PAUSE")', '''
pause = None
if args[:2] == ["get", "t2"]:
    if (home / "first").exists():
        pause = "hc get t2"
    (home / "first").touch()'''))
        with ThreadPoolExecutor(1) as pool:
            status = pool.submit(self.project)
            try:
                self.await_condition((self.home / "paused").exists)
                created = self.term("t2")["created_ms"] + 100
                self.edit("t2", created_ms=created)
                self.guards.pop("t2").close()
                self.ready()
                put(self.record, dict(manager_ref=f"t2@{created}"))
            finally:
                (self.home / "release").touch()
            self.assertEqual(status.result()["state"], "ready")
        self.edit("t2", created_ms=created + 1)
        self.assertEqual(self.project()["state"], "unknown")

    def hold_startup(self, command="remote"):
        self.lease.unlink()
        tool = self.bin / "git"
        tool.write_text(GIT.replace('for arg in "$@"; do', '''
if test "$3" = COMMAND && mkdir "$HOME/reading" 2>/dev/null; then
    while ! test -e "$HOME/release"; do sleep .05; done
fi
for arg in "$@"; do'''.replace("COMMAND", command)))
        proc = self.waiting()
        self.addCleanup((self.home / "release").touch)
        self.await_condition((self.home / "reading").exists)
        return proc

    def test_stop_during_startup(self):
        self.boot()
        put(self.observed, dict(sent="old", idle_at="old"))
        proc = self.hold_startup()
        with ThreadPoolExecutor(1) as pool:
            stop = pool.submit(self.mgr, "stop")
            try:
                self.await_condition(lambda: stop.done() or portfolio.load(self.lease, {}).get("stop"))
                self.assertFalse(stop.done())
                self.assertNotEqual(self.project()["state"], "ready")
            finally:
                (self.home / "release").touch()
            self.assertEqual(stop.result()["event"], "stopped")
        self.assertFalse(self.lease.exists())
        self.assertEqual(proc.poll(), 0)
        self.assertEqual(json.loads(proc.communicate(timeout=5)[0])["event"], "stopped")
        self.assertNotIn("sent", read(self.observed))
        self.assertIsNone(read(self.observed)["idle_at"])
        self.assertEqual(self.mgr("wait", "--collect")["event"], "stopped")

    def test_stop_timeout_during_identity_only_stops_original_wait(self):
        self.boot()
        proc = self.hold_startup("rev-parse")
        try:
            self.assertEqual(self.mgr("stop", rc=3)["cause"], "stop_timeout")
            self.assertTrue(read(self.lease)["stop"])
        finally:
            (self.home / "release").touch()
        self.assertEqual(json.loads(proc.communicate(timeout=8)[0])["event"], "stopped")
        self.assertEqual(self.mgr("stop")["event"], "stopped")
        self.ready()
        key = self.assign()["id"]
        self.assertEqual(self.receive()["id"], key)

    def test_wait_retries_link_during_refresh(self):
        self.boot()
        other = self.repo("other")
        key = self.assign()["id"]
        proc = self.hold_startup()
        self.invoke("link", "other", other)
        (self.home / "release").touch()
        out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, (out, err))
        self.assertEqual(json.loads(out)["id"], key)

    def test_status_retries_replaced_record(self):
        self.boot()
        self.env["PAUSE"] = "hc ls --label"
        with ThreadPoolExecutor(1) as pool:
            status = pool.submit(self.project)
            try:
                self.await_condition((self.home / "paused").exists)
                replacement = self.record.with_suffix(".new")
                replacement.write_bytes(self.record.read_bytes())
                replacement.replace(self.record)
            finally:
                (self.home / "release").touch()
            self.assertEqual(status.result()["state"], "ready")

    def test_receiver_probe_does_not_own_guard(self):
        self.boot()
        guard = Path(self.guards["t2"].name)
        self.guards.pop("t2").close()
        self.lease.unlink()
        with sup.hc.file_lock(self.state / "state.lock"), guard.open() as probe:
            fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with patch.object(terms, "guard_path", return_value=guard):
                self.assertFalse(terms.waiter_alive(None, None))
            proc = self.waiting()
        self.await_condition(self.lease.exists)
        self.mgr("stop")
        self.assertEqual(json.loads(proc.communicate(timeout=5)[0])["event"], "stopped")

    def test_watch_question_keeps_original_from(self):
        key = self.accepted()
        q = self.ask(key)["question_id"]
        self.invoke("watch")
        path = self.state / "watch.json"
        previous = read(path)
        old = previous["a"][q]
        old.insert(1, "extra")
        put(path, previous)
        with patch.object(sup, "WATCH", path):
            changes = sup.changes(self.invoke("status"))
        self.assertEqual(next(c["from"] for c in changes if c["kind"] == q), old)

    def test_dead_receiver(self):
        self.boot()
        self.lease.unlink()
        proc = self.waiting()
        end = time.monotonic() + 10
        while not self.lease.exists():
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        proc.terminate()
        proc.communicate(timeout=5)
        self.assertNotEqual(self.project()["state"], "ready")
        self.assertEqual(self.mgr("stop")["event"], "stopped")
        self.assertFalse(self.lease.exists())
        self.assertEqual(self.mgr("stop")["event"], "stopped")

    def test_manager_identity_and_handoff(self):
        key = self.accepted()
        qid = self.mgr("ask", key, "--scene", "must_stop", "--target", "example",
                       "--file", self.card)["question_id"]
        put(self.file, dict(choice="a", rev=1, text="ok", quote="ok"))
        self.edit("t2", pid=-1)
        self.mgr("answer", qid, "--file", self.file, rc=1)
        self.assertIsNone(self.project()["questions"][0]["answer"])
        self.plain("t3", labels=self.term("t2")["labels"])
        self.edit("t2", state="finished")
        pending = dict(manager_ref="t2@2", handoff=dict(old_ref="t2@2", successor_ref="t3@3",
                                                       state="offered"))
        put(self.record, pending)
        self.invoke("start", "a", rc=1)
        self.assertEqual(read(self.record), pending)
        self.assertFalse(self.calls("hc", "run"))
        self.assertEqual(self.project()["state"], "handoff")
        self.edit("t3", state="finished")
        self.assertEqual(self.project()["state"], "absent")
        self.invoke("start", "a")

    def test_reopen_busy(self):
        key = self.accepted()
        self.mgr("update", key, "--state", "pr", "--card", MERGE_CARD,
                 "--pr", "https://github.com/example/project/pull/5",
                 "--sha", self.git(self.root, "rev-parse", "HEAD"), "--decisions", "[]")
        self.ready()
        other = self.assign()
        self.mgr("update", key, "--state", "accepted", "--task", "example", rc=1)
        self.assertEqual(self.mgr("show", key)["state"], "pr")
        self.invoke("cancel", other["id"])
        self.mgr("update", key, "--state", "accepted", "--task", "example")
        # A pre-existing inconsistent inbox must not start another task.
        from mgr_directives import Inbox
        inbox = object.__new__(Inbox)
        inbox.portfolio = portfolio.Portfolio.__new__(portfolio.Portfolio)
        inbox.portfolio.error = None
        self.assertIsNone(inbox.poll([dict(state="accepted", questions=[]), other], None, True, True, {}))

    def test_unused_link(self):
        self.setup_home()
        old = self.repo("old")
        self.invoke("link", "old", old)
        old.rename(self.home / "moved")
        self.invoke("link", "next", self.repo("next"))
        self.invoke("link", "duplicate", self.root, rc=1)

    def test_watch_own_actions(self):
        self.boot()
        self.invoke("watch")
        path = self.state / "watch.json"
        def pending():
            with patch.object(sup, "WATCH", path):
                return sup.changes(self.invoke("status"))
        first = self.assign()
        self.assertFalse(pending())
        self.invoke("cancel", first["id"])
        self.assertFalse(pending())
        key = self.assign()["id"]
        self.lease.unlink()
        self.receive()
        self.mgr("update", key, "--state", "accepted", "--task", "example")
        q = self.ask(key)["question_id"]
        self.assertTrue(pending())
        self.invoke("escalate", q)
        self.assertFalse(pending())
        put(self.file, dict(choice="a", rev=1, text="ok", quote="ok"))
        self.answer(q, "user")
        self.assertFalse(pending())

    def test_limit_reset_once(self):
        sample = dict(used_percent=99, resets_at=portfolio.stamp(20))
        summary = dict(home={}, report=dict(due=False), paused=False, directives=[], projects=[],
                       usage={"claude": dict(windows=[sample])})
        with patch.object(sup, "WATCH", self.home / "watch"), patch("mgr_portfolio.time.time") as clock:
            clock.return_value = 10
            sup.changes(summary)
            sample.update(used_percent=100)
            self.assertFalse(sup.changes(summary))
            sample.update(used_percent=None)
            self.assertFalse(sup.changes(summary))
            clock.return_value = 20
            self.assertEqual([c["kind"] for c in sup.changes(summary)], ["usage"])
            self.assertFalse(sup.changes(summary))

    def test_fetch_does_not_hold_locks(self):
        self.boot()
        tool = self.bin / "git"
        tool.write_text(tool.read_text().replace('echo "$*" >> "$HOME/network"', '''
            touch "$HOME/fetching"
            while ! test -e "$HOME/release"; do sleep .1; done'''))
        with ThreadPoolExecutor(3) as pool:
            future = pool.submit(self.mgr, "list")
            try:
                deadline = time.monotonic() + 10
                while not (self.home / "fetching").exists():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.1)
                self.assertTrue(pool.submit(self.invoke, "pause").result(timeout=4)["paused"])
                self.assertEqual(pool.submit(self.project).result(timeout=6)["state"], "ready")
                self.assertFalse(future.done())
            finally:
                (self.home / "release").touch()
            self.assertTrue(future.result()["enrolled"])


    def test_slow_pr_discards_stale_result(self):
        key = self.accepted()
        self.mgr("update", key, "--state", "pr", "--card", MERGE_CARD,
                 "--pr", "https://github.com/example/project/pull/5",
                 "--sha", self.git(self.root, "rev-parse", "HEAD"), "--decisions", "[]")
        tool = self.bin / "gh"
        tool.write_text(tool.read_text().replace('then echo', '''then
touch "$HOME/checking"
while ! test -e "$HOME/release"; do sleep .1; done
echo'''))
        proc = self.waiting()
        try:
            end = time.monotonic() + 10
            while not (self.home / "checking").exists():
                self.assertLess(time.monotonic(), end)
                time.sleep(.1)
            self.mgr("update", key, "--state", "accepted", "--task", "example")
        finally:
            (self.home / "release").touch()
        end = time.monotonic()+10
        while not self.lease.exists():
            self.assertIsNone(proc.poll())
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        self.mgr("stop")
        self.assertEqual(json.loads(proc.communicate(timeout=6)[0])["event"], "stopped")
        self.assertNotIn("pr_state", self.mgr("show", key))


class TestApprovalAndLifecycle(Sandbox):
    def test_reused_supervisor_address(self):
        self.boot()
        self.edit("t1", created_ms=99, labels={})
        self.invoke("resume", rc=1)
        self.assertNotEqual(self.invoke("open")["address"], "t1")
        self.plain("t4")
        self.invoke("adopt", me="t4")
        self.assertEqual(read(self.state / "current.json")["refs"], ["t1@1", "t4@4"])
        self.edit("t2", created_ms=100)
        self.assertEqual(self.project()["state"], "unknown")

    def test_save_preserves_index_only_version(self):
        self.setup_home()
        head = self.save()["approved"]
        self.goal.write_text(GOAL + "draft")
        tree = self.invoke("diff", "--draft")["to"]
        self.goal.write_text(GOAL + "staged")
        self.git(self.control, "add", "goals/a.md")
        self.goal.write_text(GOAL + "draft")
        approvals = read(self.state / "approvals.json")
        for args in (("diff", "--draft"), ("save", tree, "--quote", "ok")):
            self.assertEqual(self.invoke(*args, rc=1)["cause"], "local_changes")
            self.assertEqual(self.git(self.control, "show", ":goals/a.md"), GOAL + "staged")
            self.assertEqual(self.goal.read_text(), GOAL + "draft")
            self.assertEqual(self.git(self.control, "rev-parse", "HEAD"), head)
            self.assertEqual(read(self.state / "approvals.json"), approvals)

    def test_exact_draft_and_retry(self):
        self.setup_home()
        draft = self.invoke("diff", "--draft")
        self.assertIn("goals/a.md", draft["diff"])
        self.goal.write_text(GOAL + "new")
        original = self.git(self.control, "rev-parse", "HEAD")
        self.assertEqual(self.invoke("save", draft["to"], "--quote", "yes", rc=1)["cause"], "changed")
        self.assertEqual(self.git(self.control, "rev-parse", "HEAD"), original)
        self.assertFalse(read(self.state / "approvals.json"))
        (self.home / "fail-push").touch()
        accepted = self.save()["approved"]
        (self.home / "fail-push").unlink()
        self.goal.write_text(GOAL + "draft")
        (self.home / "public").touch()
        self.invoke("save", "--retry", rc=1)
        (self.home / "public").unlink()
        self.assertTrue(self.invoke("save", "--retry")["pushed"])
        self.assertEqual(self.git(self.control, "rev-parse", "HEAD"), accepted)
        self.assertEqual(self.git(self.home / "remotes/control", "rev-parse", "main"), accepted)
        self.assertEqual(self.goal.read_text(), GOAL + "draft")
        self.assertEqual(self.git(self.control, "show", "HEAD:goals/a.md"), GOAL + "new")

    def test_source_binding(self):
        self.spec["goal_path"] = "goal.md"
        self.setup_home()
        self.goal.write_text("## してはいけないこと\nexample")
        self.save()
        (self.root / "goal.md").write_text("A")
        (self.root / "other.md").write_text("B")
        self.commit(self.root)
        first = self.invoke("diff", "a")["to"]
        (self.root / "goal.md").write_text("B")
        self.commit(self.root)
        self.assertEqual(self.invoke("approve", "a", first, "--quote", "ok", rc=1)["cause"], "changed")
        second = self.invoke("diff", "a")["to"]
        put(self.portfolio, dict(projects=[dict(self.spec, goal_path="other.md")]))
        self.save()
        self.assertEqual(self.invoke("approve", "a", second, "--quote", "ok", rc=1)["cause"], "changed")
        self.assertNotIn("a", read(self.state / "approvals.json"))
        self.assertEqual(self.invoke("link", "D-20260101-001", self.root, rc=1)["cause"], "invalid")

    def test_removal_cancels_sent(self):
        self.boot()
        key = self.assign()["id"]
        put(self.portfolio, dict(projects=[]))
        self.save()
        self.assertEqual(self.invoke("show", key)["state"], "cancelled")
        self.assertEqual(self.assign(rc=1)["cause"], "not_enrolled")

    def test_closing_and_seen(self):
        key = self.accepted()
        put(self.portfolio, dict(projects=[]))
        self.save()
        self.assertTrue(self.project()["closing"])
        self.assertTrue(self.mgr("list")["closing"])
        self.assign(rc=1)
        q = self.ask(key)
        self.assertEqual(q["answerer"], "user")
        self.assertEqual(self.invoke("status")["waiting_user"][0]["question"]["id"], q["question_id"])
        put(self.file, dict(CHOICE, choice="a", rev=1, text="ok", quote="ok"))
        self.answer(q["question_id"], rc=1)
        self.answer(q["question_id"], "user")
        self.assertEqual(self.receive()["event"], "answer")
        self.mgr("receive", q["question_id"])
        self.mgr("update", key, "--state", "done", "--note", "proof", "--decisions", "[]")
        self.assertEqual(self.mgr("wait", rc=1)["cause"], "not_enrolled")
        result = self.invoke("status")
        self.assertEqual(result["projects"], [])
        self.assertEqual(result["finished"][0]["id"], key)
        self.assertNotIn("body", result["finished"][0])
        self.invoke("seen", key)
        self.assertFalse(self.invoke("status")["finished"])
        self.assertEqual(self.invoke("show", key)["state"], "done")

    def test_relink_with_open_work(self):
        key = self.accepted()
        other = self.home / "alternate"
        self.git(self.home, "clone", str(self.home / "remotes/project"), str(other))
        self.git(other, "remote", "set-url", "origin", "https://github.com/example/project")
        self.invoke("link", "a", other)
        self.assertEqual(self.project()["root"], str(self.root))
        self.assertTrue(self.mgr("list")["closing"])
        self.mgr("update", key, "--state", "done", "--note", "proof", "--decisions", "[]")
        self.assertEqual(self.project()["root"], str(other))
        self.assertFalse(self.mgr("list")["enrolled"])

    def test_closing_question_and_missing_clone(self):
        key = self.accepted()
        self.ask(key)
        put(self.portfolio, dict(projects=[]))
        sha = self.commit(self.control)
        self.invoke("approve", "home", sha, "--quote", "ok")
        self.assertEqual(self.project()["questions"][0]["answerer"], "user")
        self.invoke("cancel", key, "--quote", "stop", rc=1)
        self.root.rename(self.home / "removed")
        self.invoke("cancel", key, rc=1)
        cancelled = self.invoke("cancel", key, "--quote", "stop")
        self.assertEqual(cancelled["state"], "failed")
        self.assertEqual([e["state"] for e in cancelled["history"][-2:]], ["question", "failed"])
        q = cancelled["questions"][0]
        self.assertEqual((q["closed_by"], q["reason"]), ("supervisor", "stop"))
        self.assertIsNone(q["answer"])

    def test_summary_size_and_reopen(self):
        key = self.accepted()
        item = self.invoke("show", key)
        self.assertEqual(self.invoke("show", "a")["goal_text"], GOAL)
        self.assertNotIn("body", self.project()["directives"][0])
        self.assertNotIn("goal_text", self.project())
        self.assertNotIn("directives", self.invoke("status"))
        self.mgr("update", key, "--state", "failed", "--note", "why", "--decisions", "[]")
        self.edit("t1", state="finished")
        self.plain("t3")
        self.invoke("adopt", me="t3")
        self.assertEqual(self.invoke("status")["finished"][0]["id"], key)
        self.invoke("seen", key, me="t3")
        for i in range(100):
            uid = f"D-20000101-{i+1:03d}"
            put(self.state / "directives" / (uid + ".json"),
                dict(item, id=uid, state="done", seen=portfolio.stamp(), body="secret"*100))
        for result in (self.invoke("status"), self.invoke("watch", me="t3")):
            self.assertFalse(result["finished"])
            self.assertNotIn("D-20000101-", json.dumps(result))
            self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(len(self.invoke("show", "a", me="t3")["directives"]), 101)

    def test_github_only_and_issue(self):
        key = self.accepted()
        args = ("update", key, "--state", "pr", "--card", json.dumps(ACTION),
                "--pr", "https://github.com/example/project/pull/3",
                "--decisions", "[]")
        self.mgr(*args, "--sha", "0"*40, rc=1)
        settings = self.root / "mgr_prompts/settings.yaml"
        settings.parent.mkdir()
        settings.write_text("auto_scope: pr")
        self.git(self.root, "add", ".")
        self.git(self.root, "commit", "-m", "settings")
        sha = self.git(self.root, "rev-parse", "HEAD")
        issue = "https://github.com/example/project/issues/2"
        self.mgr(*args, "--sha", sha, "--issue", issue.replace("project", "other"), rc=1)
        d = self.mgr(*args, "--sha", sha, "--issue", issue)
        self.assertEqual(d["issue"], issue)
        q = d["questions"][0]
        self.assertTrue(q["github_only"])
        put(self.file, dict(choice="done", rev=1, quote="済んだ"))
        self.assertEqual(self.answer(q["id"], "user", rc=1)["cause"], "github_only")
        self.assertEqual(self.mgr("answer", q["id"], "--file", self.file, rc=1)["cause"], "github_only")
        put(self.home / "pr.json", dict(state="OPEN", headRefOid=sha))
        put(self.file, dict(choice="skip", rev=1, quote=q["number"] + " しない"))
        self.assertEqual(self.answer(q["number"], "user")["answer"]["choice"], "skip")
        self.mgr("receive", q["number"])
        (self.home / "pr.json").unlink()
        put(self.portfolio, dict(projects=[]))
        self.save()
        self.assertTrue(self.mgr("list")["closing"])
        self.assertEqual(self.receive()["pr_state"], "merged")
        self.mgr("update", key, "--state", "done", "--note", "proof", "--decisions", "[]")

    def test_escalation_does_not_notify_again(self):
        key = self.accepted()
        q = self.ask(key)["question_id"]
        self.invoke("escalate", q)
        self.invoke("pause")
        self.edit("t1", state="finished")
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        item["questions"][0]["at"] = portfolio.stamp(time.time()-700)
        put(path, item)
        p = self.waiting()
        end = time.monotonic() + 10
        while not self.lease.exists():
            self.assertIsNone(p.poll())
            self.assertLess(time.monotonic(), end)
            time.sleep(.1)
        self.mgr("stop")
        self.assertEqual(json.loads(p.communicate(timeout=6)[0])["event"], "stopped")
        self.assertNotIn("unattended", read(path)["questions"][0])


class TestCodex(Sandbox):
    def setUp(self):
        super().setUp()
        self.env["CODEX_THREAD_ID"] = "private-thread"
        self.edit("t1", status=dict(app="codex", state="done"))
        self.edit("t2", status=dict(app="codex", state="done"))
        notice = self.bin / "mgr-notify"
        notice.write_text(fixtures.FAKE)
        notice.chmod(0o755)

    def test_launch(self):
        before = self.exclude.read_bytes()
        self.setup_home()
        self.assertEqual(self.invoke("adopt")["usage_settings"], "not_applicable")
        self.assertEqual(self.exclude.read_bytes(), before)
        self.assertFalse(self.settings.parent.exists())
        existing = self.invoke("open", "--cli", "claude")
        self.assertEqual(existing["cli"], "codex")
        self.assertIn("hint", existing)
        self.edit("t1", status=dict(state="idle"))
        unknown = self.invoke("open", "--cli", "codex")
        self.assertEqual((unknown["address"], unknown["cli"]), ("t1", "unknown"))
        self.assertNotIn("hint", unknown)
        self.edit("t1", status=dict(app="codex", state="done"))
        self.assertFalse(self.calls("hc", "run"))
        self.save()
        self.assertEqual(self.invoke("status")["manager_launch"]["cli"], "codex")
        launch = self.invoke("start", "a")
        argv = ["codex", "--no-daemon", "-c", "check_for_update_on_startup=false"]
        self.assertEqual(self.term(launch["ref"].split("@")[0])["argv"], argv + ["$mgr"])
        self.edit("t1", state="finished")
        address = self.invoke("open", "--cli", "codex")["address"]
        self.assertEqual(self.term(address)["argv"], argv + ["$mgr-supervisor"])

    def test_watch(self):
        self.setup_home()
        self.save()
        path = self.state / "watch.json"
        before = read(path) if path.exists() else None
        first = self.invoke("watch", "--wake")
        self.assertTrue(first["changes"])
        after = read(path)
        for change in first["changes"]:
            key = change["project"] or ""
            kind = change["kind"]
            self.assertEqual(after.get(key, {}).get(kind), (before or {}).get(key, {}).get(kind))
        self.assertIn("limits", after[""])
        self.assertCountEqual(self.invoke("watch", "--collect")["changes"], first["changes"])
        self.assertFalse(self.invoke("watch", "--collect")["changes"])
        self.assertGreater(read(self.state / "wake/t1@1.cooldown"), time.time()+55)
        self.assertEqual(len(self.calls("codex", "queue")), 1)
        self.edit("t1", status=dict(app="claude-code", state="done"))
        self.assertEqual(self.invoke("watch", "--wake", rc=1)["cause"], "not_codex")
        self.edit("t1", status=dict(app="codex", state="done"))
        del self.env["CODEX_THREAD_ID"]
        self.assertEqual(self.invoke("watch", "--wake", rc=1)["cause"], "no_thread")

    def test_receive(self):
        self.boot()
        self.file.write_text("private request")
        key = self.assign()["id"]
        self.guards.pop("t2").close()
        self.lease.unlink()
        self.put(queue_error=True)
        self.assertEqual(self.mgr("wait", "--wake", rc=3)["result"], "wake_failed")
        self.assertFalse(self.calls("mgr-notify"))
        self.assertFalse(self.lease.exists())
        self.put(queue_error=False)
        self.assertEqual(self.mgr("wait", "--wake")["event"], "directive")
        self.assertEqual(self.mgr("show", key)["state"], "sent")
        self.assertEqual(self.mgr("wait", "--collect")["event"], "directive")
        self.assertEqual(self.mgr("list")["directives"][0]["state"], "received")
        self.assertEqual(self.mgr("wait", "--collect"), dict(event="none"))
        self.assertFalse(self.lease.exists())
        calls = self.calls("codex", "queue")
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(call[:-1], ["codex", "queue", "--thread", "private-thread", "--message"])
            self.assertTrue(call[-1].startswith("[mgr-wake]"))
            self.assertNotIn("private request", call[-1])
            self.assertIn("mgr-hc directive wait --collect", call[-1])

    def test_sent_recovery(self):
        self.boot()
        key = self.assign()["id"]
        self.guards.pop("t2").close()
        self.lease.unlink()
        self.put(queue_error=True)
        self.mgr("wait", "--wake", rc=3)
        self.assertFalse(self.project()["wake_allowed"])
        self.put(queue_error=False, queue_target="t2")
        for turn in (1, 2):
            self.edit("t2", status=dict(app="codex", state="done"), turn=turn)
            self.assertEqual(self.project()["state"], "in_progress")
            put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
            project = self.project()
            self.assertEqual(project["wake_allowed"], turn == 1)
            self.assertEqual(project["wake_failed"], turn == 2)
            self.invoke("read", "a")
            self.invoke("wake", "a", "--turn", str(turn), rc=0 if turn == 1 else 1)
        self.assertEqual(len(self.calls("codex", "queue")), 2)
        self.assertEqual(self.mgr("show", key)["state"], "sent")
        self.assertEqual(self.mgr("wait", "--wake")["id"], key)
        self.assertEqual(self.mgr("wait", "--collect")["event"], "directive")
        self.assertEqual(self.mgr("wait", "--collect")["event"], "none")

    def test_claude_sent(self):
        self.edit("t2", status=dict(app="claude-code", state="done"))
        self.boot()
        self.assign()
        self.edit("t2", status=dict(app="claude-code", state="done"))
        self.assertFalse(self.project()["wake_allowed"])
        self.guards.pop("t2").close()
        self.lease.unlink()
        self.project()
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        self.assertTrue(self.project()["wake_allowed"])
        labels = dict(self.term("t2")["labels"], **{"mgr.kind": "persona"})
        self.plain("t3", labels=labels, status=dict(app="codex", state="working"))
        self.assertFalse(self.project()["wake_allowed"])
        self.edit("t3", state="finished")
        self.invoke("read", "a")
        self.invoke("pause")
        self.assertEqual(self.invoke("wake", "a", "--turn", "1", rc=1)["cause"], "paused")
        self.assertFalse(self.calls("hc", "send"))

    def test_stop_late_queue(self):
        self.boot()
        key = self.assign()["id"]
        self.guards.pop("t2").close()
        self.assertEqual(self.mgr("wait", "--wake")["id"], key)
        self.assertFalse(self.lease.exists())
        self.mgr("stop")
        self.mgr("list")
        self.assertEqual(self.mgr("wait", "--collect")["event"], "stopped")
        self.assertEqual(self.mgr("show", key)["state"], "sent")
        self.assertFalse((self.state / "wake/t2@2.cooldown").exists())
        self.assertEqual(self.mgr("wait", "--wake")["id"], key)
        self.assertEqual(self.mgr("wait", "--collect")["id"], key)
        self.mgr("stop")
        self.plain("t3", labels=self.term("t2")["labels"], status=dict(state="done", app="codex"))
        put(self.record, dict(manager_ref="t3@3"))
        self.assertEqual(self.mgr("wait", "--collect", me="t3")["event"], "none")

    def test_unattended_notice(self):
        key = self.accepted()
        self.ask(key)
        self.invoke("pause")
        self.put(queue_error=True)
        self.assertEqual(self.mgr("wait", "--wake", rc=3)["result"], "wake_failed")
        self.assertEqual(len(self.calls("mgr-notify")), 1)
        self.mgr("stop")
        self.assertEqual(self.mgr("wait", "--collect")["event"], "stopped")
        self.assertFalse(self.mgr("show", key)["questions"][0].get("unattended"))

    def test_retry_without_shared_locks(self):
        self.boot()
        key = self.assign()["id"]
        self.guards.pop("t2").close()
        self.lease.unlink()
        fake = self.bin / "hc"
        fake.write_text(fake.read_text().replace('cmd = args[0]', """cmd = args[0]
if os.getenv("FAIL_BEFORE_QUEUE"):
    marker = home / "lookup"
    if cmd == "ls":
        marker.touch()
    if cmd == "get" and args[1] == "t2" and marker.exists():
        if marker.stat().st_size:
            (home / "retrying").touch()
            fail("offline")
        marker.write_text("sampled")
"""))
        with ThreadPoolExecutor(1) as pool:
            self.env["FAIL_BEFORE_QUEUE"] = "1"
            wait = pool.submit(self.mgr, "wait", "--wake", rc=None)
            TestReviewFixes.await_condition(self, (self.home / "retrying").exists)
            self.env.pop("FAIL_BEFORE_QUEUE")
            self.assertEqual(self.project()["state"], "in_progress")
            self.assertEqual(self.mgr("stop")["event"], "stopped")
            self.assertEqual(wait.result()[1]["event"], "stopped")
        self.assertFalse(self.calls("codex"))
        self.assertEqual(self.mgr("show", key)["state"], "sent")

    def test_startup_lock(self):
        self.setup_home()
        self.save()
        self.setup_manager()
        with (self.state / "state.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with ThreadPoolExecutor(1) as pool:
                before = len(self.calls("hc", "get", "t2"))
                wait = pool.submit(self.mgr, "wait", "--wake", rc=None)
                TestReviewFixes.await_condition(self, lambda: len(self.calls("hc", "get", "t2")) > before)
                self.edit("t2", state="finished")
                self.assertEqual(wait.result(timeout=20)[1]["result"], "terminal_gone")
        self.assertFalse(self.calls("codex"))

    def test_failure_delivery(self):
        self.setup_home()
        self.save()
        self.setup_manager()
        path = self.state / "watch.json"
        path.write_text("not JSON")
        self.invoke("watch", "--wake", rc=3)
        self.assertIn("watch --collect", self.calls("codex")[-1][-1])
        self.edit("t1", state="finished")
        self.put(queue_error=True)
        self.put(ls_error=True)
        self.assertEqual(self.mgr("wait", "--wake", rc=3)["result"], "wake_failed")
        self.assertIn("directive wait --collect", self.calls("codex")[-1][-1])
        self.assertEqual(len(self.calls("codex")), 2)
        self.assertEqual(len(self.calls("mgr-notify")), 1)

    def test_remote_wake(self):
        self.boot()
        self.guards.pop("t2").close()
        self.lease.unlink()
        self.edit("t2", status=dict(app="codex", state="done"))
        self.assertEqual(self.project()["cli"], "codex")
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        self.assertEqual(self.invoke("read", "a")["input"], "not_needed")
        args = ("wake", "a", "--turn", "1")
        self.assertEqual(self.invoke(*args, rc=1)["cause"], "no_thread")
        self.mgr("list")
        self.put(queue_target="t2")
        self.invoke("wake", "a", "--turn", "9", rc=1)
        self.invoke("pause")
        self.assertEqual(self.invoke(*args, rc=1)["cause"], "paused")
        self.invoke("resume")
        self.assertEqual(self.invoke(*args)["result"], "started")
        self.assertEqual(len(self.calls("codex", "queue")), 1)
        self.assertFalse(self.calls("hc", "send"))
        self.assertFalse(self.calls("hc", "attach"))

    def test_pause_events(self):
        key = self.accepted()
        q = self.ask(key)["question_id"]
        self.invoke("pause")
        put(self.file, dict(CHOICE, choice="a", rev=1, text="chosen", quote="yes"))
        for event in ("unattended", "answer"):
            if event == "answer":
                self.answer(q, "user")
            before = self.mgr("show", key)
            self.assertEqual(self.mgr("wait", "--wake")["event"], event)
            self.assertEqual(self.mgr("show", key), before)
            self.assertEqual(self.mgr("wait", "--collect")["event"], event)
        self.assertTrue(self.mgr("list")["directives"][0]["questions"][0]["delivered"])
        self.assertEqual(self.mgr("wait", "--collect")["event"], "none")

    def prompt(self, key):
        args = ["ask", key, "--scene", "cli_prompt", "--file", self.action]
        self.mgr(*args, rc=1)
        for address, status in (("t3", None), ("t4", dict(state="blocked"))):
            labels = dict(self.term("t2")["labels"], **{"mgr.kind": "persona"})
            self.plain(address, labels=labels, status=status, turn=0)
            args.extend(["--terminal", terms.hc.ref(self.term(address))])
        return self.mgr(*args)["question_id"]

    def collect(self):
        return self.mgr("wait", "--collect")

    def test_prompt_registration(self):
        key = self.accepted()
        labels = dict(self.term("t2")["labels"], **{"mgr.kind": "persona"})
        for a in ("t3", "t4", "t5"):
            self.plain(a, labels=labels, status=dict(state="blocked"), turn=0)

        def register(*addresses, rc=0, **fields):
            put(self.action, dict(ACTION, terminals=[terms.hc.ref(self.term(a)) for a in addresses], **fields))
            return self.mgr("ask", key, "--scene", "cli_prompt", "--file", self.action, rc=rc)

        first = register("t3")
        second = register("t4", "t5")
        self.assertNotEqual(first["number"], second["number"])
        before = self.mgr("show", key)
        self.assertEqual(register("t5", "t4"), dict(second, existing=True))
        error = register("t3", rc=1, effects="設定を保存")
        self.assertEqual((error["cause"], error["changed"]), ("content_changed", ["effects"]))
        for error in (register("t5", rc=1), register("t4", "t5", rc=1, title="設定を確認してください")):
            self.assertEqual((error["cause"], error["number"]), ("terminal_registered", second["number"]))
            self.assertIn(terms.hc.ref(self.term("t5")), error["terminals"])
        self.assertEqual(self.mgr("show", key), before)
        self.edit("t3", turn=1)
        self.edit("t4", state="finished")
        self.edit("t5", turn=1)
        replacement = register("t3")
        self.assertNotIn(replacement["number"], [first["number"], second["number"]])
        rows = self.mgr("show", key)["questions"]
        self.assertEqual([q.get("reason") for q in rows], ["cli_prompt", "cli_prompt", None])
        self.assertEqual(self.collect()["question_id"], first["question_id"])

    def test_partial_prompt_registration(self):
        key = self.accepted()
        first = self.prompt(key)
        tabs = [dict(name="tab-" + a, terminals=[dict(terminal=a)]) for a in ("t3", "t4")]
        self.put(app=True, spaces=[dict(name="group", tabs=tabs)])
        refs = [terms.hc.ref(self.term(a)) for a in ("t3", "t4")]

        def register(*addresses, rc=0):
            put(self.action, dict(ACTION, terminals=list(addresses)))
            return self.mgr("ask", key, "--scene", "cli_prompt", "--file", self.action, rc=rc)

        self.edit("t3", turn=1, status=dict(state="blocked"))
        new = register(refs[0])
        error = register(*refs, rc=1)
        self.assertEqual((error["cause"], error["terminals"]), ("terminal_registered", refs[1:]))
        remaining = register(refs[1])
        self.assertTrue(remaining["existing"])
        self.assertEqual(remaining["question_id"], first)
        self.assertNotEqual(new["number"], remaining["number"])
        old = self.invoke("inbox", first, "--json")["item"]
        self.assertCountEqual(old["terminals"], refs)
        self.assertIn("tab-t4", old["reply"])
        self.assertNotIn("tab-t3", old["reply"])
        self.edit("t4", turn=1)
        self.assertEqual(self.collect()["question_id"], first)
        old, current = self.mgr("show", key)["questions"]
        self.assertEqual(old["reason"], "cli_prompt")
        self.assertEqual(current["number"], new["number"])
        self.assertFalse(current.get("closed"))
        actions = self.invoke("inbox", "--json")["actions"]
        self.assertEqual([row["number"] for row in actions], [new["number"]])
        self.assertIn("tab-t3", actions[0]["reply"])

    def test_live_tab_lookup(self):
        key = self.accepted()
        self.prompt(key)
        number = self.project()["questions"][0]["number"]
        # ls reports addresses but no creation times. Only get identifies an incarnation.
        fake = self.bin / "hc"
        fake.write_text(fake.read_text().replace('row = {k:t[k] for k in ("address","state","name","turn")}',
                        'row = {k:t.get(k) for k in ("address","agent","cwd","state","status","turn","where")}'))
        tabs = [dict(name="tab-" + a, terminals=[dict(terminal=a)]) for a in ("t1", "t2", "t3", "t4")]
        self.put(app=True, spaces=[dict(name="group", tabs=tabs)])
        detail = self.invoke("inbox", number, me="")
        for tab in tabs:
            self.assertIn(f'Herdr のタブのまとまり「group」にある「{tab["name"]}」のタブ', detail)
        self.edit("t3", created_ms=300)
        self.edit("t4", created_ms=400)
        detail = self.invoke("inbox", number, me="")
        self.assertNotIn("tab-t3", detail)
        self.assertNotIn("tab-t4", detail)
        self.assertIn("tab-t2", detail)
        self.assertEqual(detail.count("確認画面の出ている端末"), 1)

    def test_prompt_skip(self):
        key = self.accepted()
        self.prompt(key)
        number = self.project()["questions"][0]["number"]
        put(self.file, dict(choice="done", rev=1, quote=number + " 済んだ"))
        self.assertEqual(self.answer(number, "user", rc=1)["cause"], "local_only")
        put(self.file, dict(choice="skip", rev=1, quote=number + " しない"))
        result = self.mgr("answer", number, "--file", self.file)
        self.assertEqual(result["answer"]["label"], "しない")
        self.assertIn("しない　済み", self.invoke("inbox"))
        self.assertFalse(self.invoke("inbox", "--json")["unfinished"])

    def test_prompt_then_merge(self):
        key = self.accepted()
        qid = self.prompt(key)
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.assertEqual(self.mgr("answer", qid, "--file", self.file, rc=1)["cause"], "local_only")
        self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "local_only")
        self.edit("t3", turn=1)
        self.assertEqual(self.collect()["event"], "none")
        for state in ("idle", "working", "idle"):
            self.edit("t4", status=dict(state=state))
            self.assertEqual(self.collect()["event"], "none")
            self.assertEqual(self.mgr("show", key)["state"], "question")
        # The last empty collection starts a 60-second wake cooldown.
        put(self.state / "wake" / (terms.hc.ref(self.term("t2")) + ".cooldown"), 0)
        self.assertEqual(self.mgr("wait", "--wake")["event"], "closed")
        self.assertEqual(self.collect()["question_id"], qid)
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "closed")
        pr = self.mgr("update", key, "--state", "pr", "--card", MERGE_CARD,
                      "--pr", "https://github.com/example/project/pull/1",
                      "--sha", self.git(self.root, "rev-parse", "HEAD"), "--decisions", "[]")
        self.assertIsNone(pr["questions"][0]["answer"])
        put(self.home / "pr.json", dict(state="OPEN", headRefOid=pr["sha"]))
        fresh = pr["questions"][-1]["id"]
        self.assertEqual(self.answer(fresh, "user")["answer"]["quote"], "yes")
        self.assertEqual(self.collect()["event"], "answer")

    def test_prompt_unknown(self):
        key = self.accepted()
        qid = self.prompt(key)
        self.edit("t3", state="finished")
        self.edit("t4", created_ms=999, turn=10)
        event = self.collect()
        self.assertEqual((event["event"], event["reason"]), ("recheck", "unknown"))
        self.assertEqual(self.collect()["event"], "none")
        self.assertIn("recheck", self.project()["questions"][0])
        self.mgr("keep", qid)
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.mgr("show", key)["state"], "question")

    def test_prompt_removed(self):
        key = self.accepted()
        qid = self.prompt(key)
        terms_left = self.world()["terms"]
        del terms_left["t3"]
        self.put(terms=terms_left, offline="t4")
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.collect()["reason"], "unknown")
        del terms_left["t4"]
        self.put(terms=terms_left, offline=None)
        event = self.collect()
        self.assertEqual((event["event"], event["question_id"]), ("closed", qid))
        item = self.mgr("show", key)
        self.assertEqual(item["state"], "accepted")
        self.assertIsNone(item["questions"][0]["answer"])

    def test_keep_after_recovery(self):
        key = self.accepted()
        qid = self.prompt(key)
        self.put(offline="t4")
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.collect()["reason"], "unknown")
        self.put(offline=None)
        self.assertEqual(self.collect()["event"], "none")
        self.mgr("keep", qid)
        self.put(offline="t4")
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.collect()["reason"], "unknown")
        self.assertEqual(self.collect()["event"], "none")

    def test_prompt_recheck_reasons(self):
        key = self.accepted()
        qid = self.prompt(key)
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        item["questions"][0]["due"] = portfolio.stamp(time.time()-60)
        put(path, item)
        self.assertEqual(self.collect()["reason"], "due")
        self.mgr("keep", qid)
        original = self.term("t4")["created_ms"]
        self.edit("t4", created_ms=999)
        self.assertEqual(self.collect()["reason"], "unknown")
        self.assertIn("recheck", self.project()["questions"][0])
        self.mgr("keep", qid)
        self.assertEqual(self.collect()["event"], "none")
        self.edit("t4", created_ms=original)
        self.assertEqual(self.collect()["event"], "none")
        self.edit("t4", created_ms=999)
        self.assertEqual(self.collect()["reason"], "unknown")
        item = read(path)
        item["questions"][0]["checks"][-1]["kept"] = portfolio.stamp(time.time()-86401)
        item["questions"][0].pop("due")
        put(path, item)
        self.assertEqual(self.collect()["reason"], "age")
        self.assertEqual(self.collect()["event"], "none")

    def test_due_and_age(self):
        key = self.accepted()
        args = ["ask", key, "--scene", "other", "--file", self.card]
        at = portfolio.stamp(time.time()-60)
        self.assertIn("reason", self.mgr(*args, "--due", at, rc=1)["hint"])
        self.assertFalse(self.mgr("show", key)["questions"])
        put(self.card, dict(CARD, due=dict(at=at, reason="確認日")))
        qid = self.mgr(*args)["number"]
        self.assertIn("（確認日）", self.invoke("inbox", qid))
        self.assertEqual(self.collect()["reason"], "due")
        self.mgr("keep", qid)
        self.assertEqual(self.collect()["event"], "none")
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        q = item["questions"][0]
        q.pop("due")
        q["checks"][-1]["kept"] = portfolio.stamp(time.time()-86401)
        put(path, item)
        self.assertEqual(self.collect()["reason"], "age")
        self.assertEqual(self.collect()["event"], "none")
        self.assertIsNone(self.mgr("show", key)["questions"][0]["answer"])

    def open_pr(self, key):
        sha = self.git(self.root, "rev-parse", "HEAD")
        put(self.home / "pr.json", dict(state="OPEN", headRefOid=sha))
        pr = self.mgr("update", key, "--state", "pr", "--card", MERGE_CARD,
                      "--pr", "https://github.com/example/project/pull/1",
                      "--sha", sha, "--decisions", "[]")
        return pr["questions"][-1]["id"]

    def backdate_stop(self, seconds):
        self.assertIsNone(self.project()["unasked"])
        path = self.state / "unasked" / self.record.name
        put(path, dict(read(path), since=portfolio.stamp(time.time()-seconds)))

    def test_queued_unasked_before_other_pr(self):
        first = self.accepted()
        qid = self.open_pr(first)
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.mgr("answer", qid, "--file", self.file)
        self.ready()
        second = self.assign()["id"]
        self.assertEqual(self.receive()["id"], second)
        self.mgr("update", second, "--state", "accepted", "--task", "other")
        self.edit("t2", status=dict(app="codex", state="done"))
        self.backdate_stop(301)
        self.assertEqual(self.mgr("wait", "--wake")["event"], "unasked")
        put(self.home / "pr.json", dict(state="MERGED"))
        self.assertEqual(self.collect(), dict(event="unasked", id=second, question_id=None))
        self.assertEqual(self.collect(), dict(event="pr", id=first, pr_state="merged", question_id=None))
        self.assertEqual(self.collect()["event"], "none")

    def test_receipt_before_exit_or_replacement(self):
        key = self.accepted()
        qid = self.open_pr(key)
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.answer(qid, "user")
        put(self.home / "pr.json", dict(state="CLOSED"))
        self.assertEqual(self.collect()["pr_state"], "closed")
        startup = fixtures.Commands.invoke(self, me="t2", exe=TOOLS / "mgr-hc")
        self.assertEqual(startup["answers_waiting"], ["Q1"])
        for state in ("done", "failed", "accepted"):
            error = self.mgr("update", key, "--state", state, "--task", "other", "--note", "result",
                             "--decisions", "[]", rc=1)
            self.assertEqual(error["cause"], "answers_waiting")
            self.assertEqual(error["question_ids"], ["Q1"])
            self.assertEqual(self.mgr("list")["answers_waiting"], ["Q1"])
        self.mgr("receive", qid)
        self.mgr("update", key, "--state", "accepted", "--task", "other")
        self.plain("t3", labels=self.term("t2")["labels"])
        put(self.record, dict(manager_ref="t3@3"))
        self.assertFalse(self.mgr("list", me="t3")["directives"][0]["carry_over"])

    def test_update_prevents_withdrawal(self):
        key = self.accepted()
        first = self.ask(key, "other")
        put(self.file, dict(choice="b", rev=1, quote=first["number"] + " b"))
        original = self.mgr("answer", first["number"], "--file", self.file)["answer"]
        pending = self.open_pr(key)
        error = self.mgr("withdraw", first["number"], "--answered", "--reason", "方針を変更", rc=1)
        self.assertEqual(error["cause"], "transition")
        row = self.invoke("inbox", "--json")["recent"][0]
        self.assertEqual(row["state"], "done")
        self.assertEqual(row["answer"], original)
        pr = self.invoke("inbox", pending, "--json")["item"]
        put(self.file, dict(choice="c", rev=1, quote=pr["number"] + " c"))
        answer = self.answer(pending, "user")["answer"]
        self.assertEqual((answer["number"], answer["title"], answer["label"]),
                         (pr["number"], pr["title"], pr["options"][2]["label"]))
        self.assertEqual(answer["choice"], "c")
        self.assertEqual(self.mgr("show", key)["state"], "pr")

    def test_withdraw_after_merged_pr(self):
        key = self.accepted()
        self.open_pr(key)
        put(self.home / "pr.json", dict(state="MERGED"))
        self.assertEqual(self.collect()["pr_state"], "merged")
        self.mgr("update", key, "--state", "accepted", "--task", "other")
        for received in (False, True):
            qid = self.mgr("ask", key, "--scene", "must_stop", "--target", "change",
                           "--file", self.card)["question_id"]
            put(self.file, dict(choice="a", rev=1, text="yes", quote="original"))
            self.answer(qid, "user")
            if received:
                self.mgr("receive", qid)
            self.mgr("withdraw", qid, "--answered", "--reason", "changed")
        self.plain("t3", labels=self.term("t2")["labels"])
        put(self.record, dict(manager_ref="t3@3"))
        item = self.mgr("list", me="t3")["directives"][0]
        self.assertFalse(item["carry_over"])
        self.assertTrue(all(q["closed"] for q in item["questions"][-2:]))

    def test_unasked_collect_and_register(self):
        key = self.accepted()
        self.edit("t2", status=dict(app="codex", state="done"))
        self.backdate_stop(301)
        self.assertEqual(self.mgr("wait", "--wake")["event"], "unasked")
        self.assertEqual(self.term("t2")["status"]["state"], "working")
        self.assertEqual(self.collect(), dict(event="unasked", id=key, question_id=None))
        self.assertEqual(self.collect()["event"], "none")
        self.edit("t2", status=dict(app="codex", state="done"))
        self.backdate_stop(601)
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.project()["unasked"]["id"], key)
        self.assertFalse(self.invoke("status")["waiting_user"])
        view = self.invoke("inbox", "--json")
        self.assertEqual(len(view["unasked"]), 1)
        self.assertFalse(view["decisions"] or view["actions"])
        self.assertNotIn(key, self.invoke("inbox"))
        qid = self.ask(key, "other")["question_id"]
        status = self.invoke("status")
        self.assertIsNone(status["projects"][0]["unasked"])
        self.assertEqual([w["question"]["id"] for w in status["waiting_user"]], [qid])

    def test_unasked_remote(self):
        key = self.accepted()
        self.edit("t2", status=dict(app="codex", state="done"))
        self.backdate_stop(601)
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        for option, count in (("--wake", 1), ("--collect", 1), ("--collect", 0)):
            data = self.invoke("watch", option)
            self.assertEqual([c["to"] for c in data["changes"] if c["kind"] == "unasked"], [key]*count)
            self.assertTrue(data["projects"][0]["wake_allowed"])
            path = self.state / "unasked" / self.record.name
            put(path, dict(read(path), last=portfolio.stamp(time.time()-95)))
        self.assertEqual(self.project()["unasked"]["id"], key)
        self.invoke("read", "a")
        self.invoke("pause")
        args = ("wake", "a", "--turn", "1")
        self.assertEqual(self.invoke(*args, rc=1)["cause"], "paused")
        self.invoke("resume")
        self.put(queue_target="t2")
        self.invoke(*args)
        self.invoke(*args, rc=1)
        self.assertEqual(sum(terms.WAKE in call[-1] for call in self.calls("codex")), 1)
        self.assertEqual(self.mgr("show", key)["questions"], [])

    def test_unasked_claude_and_multiple_questions(self):
        key = self.accepted()
        self.edit("t2", status=dict(app="claude-code", state="working", msg="2 shells still running"))
        self.backdate_stop(301)
        self.edit("t1", state="finished")
        self.assertEqual(self.receive(), dict(event="unasked", id=key, question_id=None))
        self.edit("t1", state="live")
        first = self.ask(key)["question_id"]
        second = self.ask(key, "other")["question_id"]
        put(self.file, dict(choice="a", rev=1, text="ok", quote="original"))
        self.answer(first, "user")
        self.assertEqual(self.mgr("show", key)["state"], "question")
        self.assertEqual(self.mgr("withdraw", second, "--reason", "resolved")["state"], "accepted")
        self.mgr("receive", first)
        prompt = self.prompt(key)
        extra = self.ask(key)["question_id"]
        for ref in ("t3", "t4"):
            self.edit(ref, turn=1)
        self.assertEqual(self.collect()["question_id"], prompt)
        self.assertEqual(self.mgr("show", key)["state"], "question")
        self.mgr("answer", extra, "--file", self.file)
        self.assertEqual(self.mgr("show", key)["state"], "accepted")

    def test_receipt_survives_other_questions(self):
        key = self.accepted()
        approval = self.mgr("ask", key, "--scene", "must_stop", "--target", "change",
                            "--file", self.card)["question_id"]
        put(self.file, dict(choice="a", rev=1, text="yes", quote="original"))
        self.answer(approval, "user")
        self.mgr("receive", approval)
        self.plain("t3", labels=self.term("t2")["labels"])
        put(self.record, dict(manager_ref="t3@3"))

        def check(expected=True):
            item = self.mgr("list", me="t3")["directives"][0]
            self.assertEqual(item["carry_over"], expected)
            return item

        other = self.ask(key, me="t3")["question_id"]
        check()
        self.mgr("answer", other, "--file", self.file, me="t3")
        check()
        other = self.ask(key, me="t3")["question_id"]
        self.mgr("withdraw", other, "--reason", "resolved", me="t3")
        check()
        other = self.ask(key, me="t3")["question_id"]
        self.mgr("withdraw", approval, "--answered", "--reason", "changed", me="t3")
        item = check(False)
        self.assertEqual(item["state"], "question")
        self.assertEqual(item["questions"][-1]["id"], other)
        self.assertFalse(item["questions"][-1].get("closed"))

    def test_receipt_across_handoffs(self):
        key = self.accepted()
        qid = self.open_pr(key)
        self.assertEqual(self.mgr("receive", qid, rc=1)["cause"], "unanswered")
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.assertEqual(self.answer(qid, "user")["answer"]["via"], "supervisor")
        self.assertEqual(self.collect()["answers_waiting"], ["Q1"])
        self.assertEqual(self.collect()["event"], "none")
        self.plain("t3", labels=self.term("t2")["labels"])
        put(self.record, dict(manager_ref="t3@3"))
        self.assertEqual(self.mgr("receive", qid, rc=1)["result"], "not_manager")
        self.assertEqual(self.mgr("list", me="t3")["answers_waiting"], ["Q1"])
        self.assertEqual(self.mgr("wait", "--collect", me="t3")["event"], "answer")
        receipt = self.mgr("receive", qid, me="t3")
        self.assertEqual(receipt["received_by"], "t3@3")
        self.assertEqual(receipt, self.mgr("receive", qid, me="t3"))
        self.assertNotIn("answers_waiting", self.mgr("list", me="t3"))
        put(self.record, dict(manager_ref="t2@2"))
        self.assertTrue(self.mgr("list")["directives"][0]["carry_over"])
        self.assertEqual(self.collect()["event"], "none")
        self.mgr("update", key, "--state", "accepted", "--task", "example")
        self.assertFalse(self.mgr("list")["directives"][0]["carry_over"])
        self.assertEqual(self.mgr("withdraw", qid, "--answered", "--reason", "late", rc=1)["cause"], "transition")

    def test_direct_and_withdrawn(self):
        key = self.accepted()
        qid = self.open_pr(key)
        args = ("withdraw", qid, "--reason", "changed")
        self.assertEqual(self.mgr(*args, "--answered", rc=1)["cause"], "unanswered")
        put(self.file, dict(choice="a", rev=1, text="yes", quote="original"))
        self.assertEqual(self.mgr("answer", qid, "--file", self.file)["answer"]["via"], "manager")
        q = self.mgr("show", key)["questions"][-1]
        self.assertEqual(q["received_by"], "t2@2")
        self.assertEqual(self.mgr("receive", qid)["received_at"], q["received_at"])
        self.assertEqual(self.mgr(*args, rc=1)["cause"], "answered")
        self.mgr(*args, "--answered")
        q = self.mgr("show", key)["questions"][-1]
        self.assertTrue(q["closed"])
        self.assertEqual(q["answer"]["quote"], "original")
        self.assertEqual(self.mgr("receive", qid, rc=1)["cause"], "closed")
        self.assertEqual(self.collect()["event"], "none")

    def test_answers_only(self):
        key = self.accepted()
        qid = self.open_pr(key)
        proc = self.waiting("t2", "--answers")
        TestReviewFixes.await_condition(self, lambda: portfolio.load(self.lease, {}).get("at"))
        self.assertNotEqual(self.project()["state"], "ready")
        self.assertEqual(self.assign(rc=1)["cause"], "not_ready")
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.answer(qid, "user")
        out, err = proc.communicate(timeout=12)
        self.assertEqual(json.loads(out)["event"], "answer", err)
        self.mgr("receive", qid)
        self.ready()
        new = self.assign()["id"]
        self.guards.pop("t2").close()
        self.lease.unlink()
        self.assertEqual(self.mgr("wait", "--answers", "--collect")["event"], "none")
        self.assertEqual(self.mgr("show", new)["state"], "sent")
        self.assertEqual(self.collect()["id"], new)

    def test_busy_answer_after_transfer(self):
        key = self.accepted()
        qid = self.open_pr(key)
        self.plain("t3", labels=self.term("t2")["labels"], status=dict(app="codex", state="done"))
        put(self.record, dict(manager_ref="t3@3"))
        self.ready("t3")
        other = self.assign()["id"]
        self.assertEqual(self.receive("t3")["id"], other)
        self.mgr("update", other, "--state", "accepted", "--task", "other", me="t3")
        labels = dict(self.term("t3")["labels"], **{"mgr.kind": "persona"})
        self.plain("t4", labels=labels, status=dict(app="codex", state="working"))
        put(self.file, dict(choice="a", rev=1, text="private", quote="original"))
        self.answer(qid, "user")
        self.assertFalse(self.project()["wake_allowed"])
        self.assertEqual(self.mgr("wait", "--answers", "--wake", me="t3")["event"], "answer")
        self.assertIn("wait --collect --answers", self.calls("codex")[-1][-1])
        self.assertEqual(self.mgr("wait", "--answers", "--collect", me="t3")["question_id"], qid)
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        self.assertFalse(any(c["kind"] == "answer_waiting" for c in self.invoke("watch", "--collect")["changes"]))
        item["questions"][-1]["answer"]["at"] = portfolio.stamp(time.time()-301)
        put(path, item)
        for option, count in (("--wake", 1), ("--collect", 1), ("--collect", 0)):
            changes = self.invoke("watch", option)["changes"]
            self.assertEqual([(c["to"], c["number"]) for c in changes if c["kind"] == "answer_waiting"],
                             [(qid, "Q1")]*count)
        self.assertEqual(self.mgr("receive", qid, me="t3")["received_by"], "t3@3")
        self.assertEqual(self.mgr("show", other, me="t3")["state"], "accepted")

    def test_codex_persona_wait_and_remote_wake(self):
        key = self.accepted()
        qid = self.open_pr(key)
        labels = dict(self.term("t2")["labels"], **{"mgr.kind": "persona"})
        self.plain("t3", labels=labels, status=dict(app="codex", state="working"))
        self.edit("t2", status=dict(app="codex", state="done"))
        self.put(queue_target="t2", events=["done"])
        self.project()
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        self.assertFalse(self.project()["wake_allowed"])
        self.cli = TOOLS / "mgr-hc"
        with fixtures.Commands.paused(self, "hc wait", "wait", "t3@3", "--wake", me="t2") as proc:
            put(self.file, dict(choice="a", rev=1, text="secret", quote="original"))
            self.answer(qid, "user")
            self.assertTrue(self.project()["wake_allowed"])
            self.invoke("read", "a")
            self.invoke("pause")
            wake = ("wake", "a", "--turn", "1")
            self.assertEqual(self.invoke(*wake, rc=1)["cause"], "paused")
            self.invoke("resume")
            self.assertEqual(self.invoke(*wake)["result"], "started")
            self.assertEqual(self.collect()["question_id"], qid)
            self.assertIsNone(proc.poll())
            (self.home / "release").touch()
            out, err = proc.communicate(timeout=10)
            self.assertEqual(json.loads(out)["result"], "stopped", err)
        messages = [call[-1] for call in self.calls("codex", "queue")]
        self.assertEqual(len(messages), 2)
        self.assertIn("directive list", messages[0])
        self.assertIn("mgr-hc read t3@3", messages[1])
        self.assertNotIn("secret", str(messages))
        self.assertNotIn("original", str(messages))
        def screen():
            return fixtures.Commands.invoke(self, "read", "t3@3", raw=True, me="t2")
        self.assertEqual(json.loads(screen().splitlines()[-1]), dict(answers_waiting=["Q1"]))
        self.mgr("receive", qid)
        original = screen()
        (self.state / "directives" / "broken.json").write_text("{")
        self.assertEqual(screen(), original)

    def test_held_answer_after_handoff(self):
        key = self.accepted()
        qid = self.open_pr(key)
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.answer(qid, "user")
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        item["questions"][-1]["answer"]["at"] = portfolio.stamp(time.time()-301)
        put(path, item)
        put(self.home / "pr.json", dict(state="CLOSED"))
        self.assertEqual(self.mgr("wait", "--wake")["pr_state"], "closed")
        offline = self.home / "no-gh"
        offline.touch()
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.collect()["reason"], "answer_held")
        self.plain("t3", labels=self.term("t2")["labels"])
        put(self.record, dict(manager_ref="t3@3"))
        self.assertEqual(self.mgr("wait", "--collect", me="t3")["reason"], "answer_held")
        self.assertEqual(self.mgr("wait", "--collect", me="t3")["event"], "none")
        labels = dict(self.term("t3")["labels"], **{"mgr.kind": "persona"})
        self.plain("t4", labels=labels, status=dict(app="codex", state="working"))
        self.project()
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        for option, count in (("--wake", 1), ("--collect", 1), ("--collect", 0)):
            data = self.invoke("watch", option)
            project = data["projects"][0]
            self.assertEqual(project["answers_waiting"], ["Q1"])
            self.assertEqual(project["answers_held"], ["Q1"])
            self.assertTrue(project["wake_allowed"])
            alerts = [c for c in data["changes"] if c["kind"] == "answer_waiting"]
            self.assertEqual([(c["to"], c["held"]) for c in alerts], [(qid, True)] * count)
        self.assertEqual(self.mgr("receive", qid, me="t3", rc=1)["cause"], "answer_held")
        self.invoke("read", "a")
        self.invoke("wake", "a", "--turn", "1")
        self.assertEqual(len(self.calls("hc", "send")), 1)
        offline.unlink()
        self.assertEqual(self.mgr("wait", "--collect", me="t3")["pr_state"], "closed")
        data = self.invoke("watch", "--collect")
        self.assertEqual(data["projects"][0]["answers_held"], [])
        self.assertFalse(any(c["kind"] == "answer_waiting" for c in data["changes"]))
        self.assertEqual(self.mgr("receive", qid, me="t3")["question_id"], qid)

    def test_reopened_before_answer(self):
        key = self.accepted()
        qid = self.open_pr(key)
        put(self.file, dict(choice="a", rev=1, text="yes", quote="yes"))
        self.answer(qid, "user")
        put(self.home / "pr.json", dict(state="CLOSED"))
        self.assertEqual(self.mgr("wait", "--wake")["pr_state"], "closed")
        offline = self.home / "no-gh"
        offline.touch()
        self.assertEqual(self.collect()["event"], "none")
        held = self.collect()
        self.assertEqual((held["event"], held["reason"], held["question_id"]), ("recheck", "answer_held", qid))
        self.assertEqual(self.mgr("receive", qid, rc=1)["cause"], "answer_held")
        self.assertEqual(self.collect()["event"], "none")
        offline.unlink()
        put(self.home / "pr.json", dict(state="OPEN", headRefOid=self.git(self.root, "rev-parse", "HEAD")))
        event = self.collect()
        self.assertEqual((event["event"], event["reason"], event["question_id"]),
                         ("recheck", "reopened", None))
        self.assertEqual(self.mgr("keep", qid, rc=1)["cause"], "answered")
        reply = self.collect()
        self.assertEqual(reply["event"], "answer")
        q = self.mgr("show", key)["questions"][-1]
        self.assertEqual(reply["pr_closed_at"], q["pr_closed_at"])
        self.assertEqual(q["answer"]["quote"], "yes")
        self.assertEqual(self.collect()["event"], "none")

    def test_pr_reopened(self):
        key = self.accepted()
        qid = self.open_pr(key)
        for head in (self.git(self.root, "rev-parse", "HEAD"), "0"*40):
            put(self.home / "pr.json", dict(state="CLOSED"))
            self.assertEqual(self.mgr("wait", "--wake")["pr_state"], "closed")
            put(self.home / "pr.json", dict(state="OPEN", headRefOid=head))
            event = self.collect()
            self.assertEqual((event["event"], event["reason"], event["question_id"]),
                             ("recheck", "reopened", None))
            self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "closed")
            self.assertIsNone(self.mgr("show", key).get("pr_state"))
        put(self.home / "pr.json", dict(state="MERGED"))
        self.assertEqual(self.collect()["pr_state"], "merged")
        self.assertEqual(self.collect()["event"], "none")

    def test_pr_close_revalidation(self):
        key = self.accepted()
        self.open_pr(key)
        put(self.home / "pr.json", dict(state="CLOSED"))
        self.assertEqual(self.mgr("wait", "--wake")["pr_state"], "closed")
        offline = self.home / "no-gh"
        offline.touch()
        self.assertEqual(self.collect()["event"], "none")
        self.assertIsNone(self.mgr("show", key).get("pr_state"))
        offline.unlink()
        self.assertEqual(self.collect()["pr_state"], "closed")
        self.assertEqual(self.collect()["event"], "none")
        put(self.home / "pr.json", dict(state="OPEN", headRefOid=self.git(self.root, "rev-parse", "HEAD")))
        self.assertEqual(self.collect()["reason"], "reopened")
        self.assertEqual(self.collect()["event"], "none")
        put(self.home / "pr.json", dict(state="MERGED"))
        self.assertEqual(self.collect()["pr_state"], "merged")

    def test_pr_replaced_before_collect(self):
        key = self.accepted()
        qid = self.open_pr(key)
        put(self.file, dict(choice="a", rev=1, quote="yes"))
        put(self.home / "pr.json", dict(state="OPEN", headRefOid="0"*40))
        self.assertEqual(self.answer(qid, "user", rc=1)["cause"], "closed")
        self.mgr("update", key, "--state", "accepted", "--task", "example")
        fresh = self.open_pr(key)
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.project()["questions"][0]["id"], fresh)

    def test_pr_unknown_and_due(self):
        key = self.accepted()
        self.open_pr(key)
        offline = self.home / "no-gh"
        offline.touch()
        self.assertEqual(self.collect()["event"], "none")
        offline.unlink()
        self.assertEqual(self.collect()["event"], "none")
        offline.touch()
        self.assertEqual(self.collect()["event"], "none")
        self.assertEqual(self.collect()["reason"], "unknown")
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        item["questions"][0]["due"] = portfolio.stamp(time.time()-60)
        put(path, item)
        self.assertEqual(self.collect()["reason"], "due")
        self.assertEqual(self.collect()["event"], "none")

    def test_pr_recheck(self):
        key = self.accepted()
        self.mgr("update", key, "--state", "pr", "--card", MERGE_CARD,
                 "--pr", "https://github.com/example/project/pull/1",
                 "--sha", self.git(self.root, "rev-parse", "HEAD"), "--decisions", "[]")
        self.assertEqual(self.mgr("wait", "--wake")["pr_state"], "merged")
        self.assertFalse(self.mgr("show", key).get("pr_state"))
        (self.bin / "gh").write_text(GH.replace("MERGED", "CLOSED"))
        self.assertEqual(self.mgr("wait", "--collect")["pr_state"], "closed")
        item = self.mgr("list")["directives"][0]
        self.assertEqual(item["pr_state"], "closed")
        self.assertEqual(self.answer(item["questions"][0]["id"], "user", rc=1)["cause"], "closed")
        self.assertEqual(self.mgr("wait", "--collect")["event"], "none")

    def test_stop_and_reopen(self):
        self.setup_home()
        self.save()
        self.setup_manager()
        for cause in ("stop", "shell"):
            self.edit("t2", foreground=None)
            with ThreadPoolExecutor(1) as pool:
                wait = pool.submit(self.mgr, "wait", "--wake", rc=None)
                TestReviewFixes.await_condition(self, lambda: portfolio.load(self.lease, {}).get("at"))
                if cause == "stop":
                    self.assertEqual(self.mgr("stop")["event"], "stopped")
                    self.assertEqual(wait.result()[1]["event"], "stopped")
                else:
                    lost = time.monotonic()
                    self.edit("t2", foreground=dict(name="zsh", pid=os.getpid()))
                    self.assertEqual(wait.result(timeout=30)[1]["result"], "terminal_gone")
                    self.assertLess(time.monotonic() - lost, 30)
            self.assertFalse(self.lease.exists())
        self.assertFalse(self.calls("codex"))
        self.assertFalse(self.calls("mgr-notify"))

        self.edit("t2", foreground=None)
        self.ready()
        key = self.assign()["id"]
        self.guards.pop("t2").close()
        self.lease.unlink()
        self.env["PAUSE"] = "hc ls --label"
        with ThreadPoolExecutor(1) as pool:
            wait = pool.submit(self.mgr, "wait", "--wake", rc=None)
            try:
                TestReviewFixes.await_condition(self, (self.home / "paused").exists)
                lost = time.monotonic()
                self.edit("t2", foreground=dict(name="zsh", pid=os.getpid()))
            finally:
                (self.home / "release").touch()
                self.env.pop("PAUSE")
            self.assertEqual(wait.result(timeout=30)[1]["result"], "terminal_gone")
            self.assertLess(time.monotonic() - lost, 30)
        self.assertFalse(self.lease.exists())
        self.assertFalse(self.calls("codex"))
        self.assertFalse(self.calls("mgr-notify"))
        self.edit("t2", foreground=None)
        self.assertEqual(self.mgr("show", key)["state"], "sent")
        self.assertEqual(self.mgr("wait", "--wake")["id"], key)
        self.assertEqual(self.mgr("wait", "--collect")["id"], key)
        self.assertEqual(len(self.calls("codex", "queue")), 1)

    def test_start_reload(self):
        clone = self.home / "clone"
        tools = clone / "tools"
        tools.mkdir(parents=True)
        for tool in [TOOLS / "mgr-sup", TOOLS / "mgr-hc", *TOOLS.glob("mgr_*.py")]:
            shutil.copy2(tool, tools)
        shutil.copytree(TOOLS.parent / "skills", clone / "skills")
        config = clone / "skills/mgr/references/persona-llm-map.yaml"
        with patch.object(sys.modules[__name__], "TOOLS", tools):
            self.setup_home()
            self.save()
            config.write_text("manager:\n  model: not-a-cli")
            self.assertEqual(self.invoke("status")["manager_launch"]["cause"], "bad_llm_config")
            self.assertEqual(self.invoke("start", "a", rc=1)["key"], "model")
            self.assertFalse(self.calls("hc", "run"))
            self.edit("t1", status=dict(state="idle"))
            config.write_text("manager: {}")
            self.assertEqual(self.invoke("start", "a", rc=1)["cause"], "unknown_cli")
            config.write_text("manager:\n  model: claude-code\n  effort: medium")
            launch = self.invoke("start", "a")
            me = launch["ref"].split("@")[0]
            self.assertEqual(self.term(me)["argv"], ["claude", "--effort", "medium", "/mgr"])
            self.assertEqual(launch["effort"], "medium")
            config.unlink()
            self.setup_manager(me)
            self.ready(me)
            key = self.assign()["id"]
            self.lease.unlink()
            self.assertEqual(self.receive(me)["id"], key)
            self.mgr("update", key, "--state", "accepted", "--task", "example", me=me)
            question = self.ask(key, me=me)["question_id"]
            put(self.file, dict(CHOICE, choice="a", rev=1, text="chosen"))
            self.answer(question)
            self.assertEqual(self.receive(me)["event"], "answer")

    def test_watch_exit_before_send(self):
        self.setup_home()
        self.save()
        path = self.state / "watch.json"
        before = portfolio.load(path)
        self.env["PAUSE"] = "hc ls --json"
        with ThreadPoolExecutor(1) as pool:
            watch = pool.submit(self.invoke, "watch", "--wake", rc=None)
            try:
                TestReviewFixes.await_condition(self, (self.home / "paused").exists)
                lost = time.monotonic()
                self.edit("t1", pid=-1)
            finally:
                (self.home / "release").touch()
            self.assertEqual(watch.result(timeout=12)[1]["result"], "terminal_gone")
        self.assertEqual(portfolio.load(path), before)
        self.assertFalse(self.calls("codex"))
        self.assertFalse(self.calls("mgr-notify"))
        self.assertLess(time.monotonic() - lost, 30)
        self.env.pop("PAUSE")
        self.edit("t1", pid=os.getpid())
        self.assertTrue(self.invoke("watch", "--wake")["changes"])
        self.assertTrue(self.invoke("watch", "--collect")["changes"])
        self.assertEqual(len(self.calls("codex", "queue")), 1)

    def test_watch_owner_and_lock(self):
        self.setup_home()
        self.save()
        self.put(queue_stall=True)
        with ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(self.invoke, "watch", "--wake", rc=None)
            TestReviewFixes.await_condition(self, lambda: self.calls("codex", "queue"))
            self.assertTrue(self.invoke("watch", "--collect")["changes"])
            # The first sender is still waiting for a turn. A new watch can acquire the lock.
            import mgr_wake as wake
            with patch.object(wake, "STATE", self.state), wake.exclusive("t1@1"):
                self.assertEqual(self.invoke("watch", "--wake", rc=1)["cause"], "already_waiting")
            self.edit("t1", state="finished")
            self.assertEqual(waiting.result(timeout=10)[1]["result"], "terminal_gone")
        self.assertFalse(self.calls("mgr-notify"))

    def test_new_thread(self):
        self.setup_home()
        self.save()
        self.setup_manager()
        self.mgr("list")
        path = self.lease.with_suffix(".thread.json")
        self.assertEqual(read(path)["ref"], "t2@2")
        self.plain("t3", labels=self.term("t2")["labels"], status=dict(state="done", app="codex"))
        put(self.record, dict(manager_ref="t3@3"))
        self.project()
        put(self.observed, dict(read(self.observed), idle_at=portfolio.stamp(time.time()-121)))
        self.invoke("read", "a")
        self.assertEqual(self.invoke("wake", "a", "--turn", "1", rc=1)["cause"], "no_thread")
        self.assertFalse(self.calls("codex"))
        self.env["CODEX_THREAD_ID"] = "replacement"
        self.env["CODEX_HOME"] = str(self.home / "replacement")
        self.mgr("list", me="t3")
        self.assertEqual(read(path), dict(ref="t3@3", thread="replacement", home=self.env["CODEX_HOME"]))

    def test_ownership(self):
        self.invoke("init", self.control)
        self.edit("t1", status={"state": "idle"})
        self.assertEqual(self.invoke("adopt", rc=1)["cause"], "unknown_cli")
        self.edit("t1", pid=-1)
        self.assertEqual(self.invoke("adopt", rc=1)["cause"], "outside")
        self.assertFalse((self.state / "current.json").exists())


class TestUnasked(unittest.TestCase):
    def setUp(self):
        import tempfile
        from types import SimpleNamespace
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(terms, "STATE", Path(stack.enter_context(tempfile.TemporaryDirectory()))))
        self.clock = stack.enter_context(patch.object(portfolio.time, "time"))
        self.space = SimpleNamespace(sid="sample")
        self.manager = dict(address="t1", created_ms=1, turn=1, status=dict(app="codex", state="idle"))
        self.worker = dict(address="t2", created_ms=2, labels={"mgr.kind": "persona"}, turn=1,
                           status=dict(state="done"))
        self.item = dict(id="work", state="received", questions=[], history=[])

    def observe(self, second, *, excluded=False, members=None, items=None):
        self.clock.return_value = second
        tracker = terms.Unasked(self.space)
        tracker.observe(items or [self.item], self.manager, [self.worker] if members is None else members,
                        excluded, 1)
        return tracker

    def test_thresholds_and_restarts(self):
        self.assertIsNone(self.observe(0).summary())
        self.assertIsNone(self.observe(59).summary())
        first = self.observe(60)
        self.assertEqual(first.summary(), dict(id="work", since=portfolio.stamp(0)))
        def local(tracker):
            return tracker.manager_event("t1@1", wake=False, collect=False)
        self.assertEqual(local(first)["event"], "unasked")
        self.assertIsNone(self.observe(119).supervisor_event("a", consume=True))
        self.assertEqual(self.observe(120).supervisor_event("a", consume=True)["to"], "work")
        resumed = self.observe(211)
        self.assertEqual(resumed.stage, 0)
        self.assertEqual(resumed.data["since"], portfolio.stamp(211))
        self.assertEqual(resumed.summary(), first.summary())
        self.assertIsNone(local(self.observe(271)))
        self.assertIsNone(self.observe(331).supervisor_event("a", consume=True))
        self.worker["turn"] += 1
        self.assertIsNone(self.observe(332).summary())
        self.assertEqual(local(self.observe(392))["id"], "work")

    def test_remote_alert_rechecks_stop(self):
        self.observe(0)
        self.observe(60)
        notice = self.observe(120).supervisor_event("a", consume=False)
        missing = self.observe(121)
        missing.interrupt(unknown=True)
        self.assertIsNone(missing.summary())
        self.assertIsNone(missing.supervisor_event("a", consume=True))
        self.assertEqual(self.observe(215).supervisor_event("a", consume=False), notice)
        self.manager["turn"] += 1
        changed = self.observe(216)
        self.assertIsNone(changed.summary())
        self.assertIsNone(changed.supervisor_event("a", consume=True))
        self.observe(276)
        self.assertEqual(self.observe(336).supervisor_event("a", consume=True), notice)
        self.assertIsNone(self.observe(431).supervisor_event("a", consume=True))

    def test_exclusions_and_gap(self):
        self.observe(0)
        self.assertIsNone(self.observe(91).summary())
        self.assertIsNone(self.observe(151, excluded=True).summary())
        self.assertIsNone(self.observe(211).summary())
        for state in ("working", "blocked", "error", None):
            self.worker["status"]["state"] = state
            self.assertIsNone(self.observe(271).summary())
        self.worker["status"]["state"] = "done"
        self.assertIsNone(self.observe(272).summary())
        self.observe(300).interrupt()
        self.assertIsNone(self.observe(340).summary())
        for msg in ("1 shell still running", "2 shells still running", "busy", "1 shell still running.",
                    "1 shell still running\n", None):
            for app in ("codex", "claude-code"):
                self.manager["status"] = dict(state="working", app=app, msg=msg)
                self.assertEqual(terms.finished_reply(self.manager),
                                 app == "claude-code" and msg in ("1 shell still running", "2 shells still running"))
        self.manager["status"] = dict(state="done")
        pr = dict(self.item, state="pr", id="other")
        self.assertIsNone(self.observe(400, items=[pr]).summary())
        for answer in (None, {"text": "reply"}):
            self.observe(400)
            pr["questions"] = [dict(answer=answer)]
            self.assertIsNone(self.observe(460, items=[self.item, pr]).summary())

    def test_held_wake_requires_stopped_receiver(self):
        self.item.update(state="pr", pr_notice="unverified_close", questions=[dict(answer=dict(text="reply"))])
        self.worker["status"]["state"] = "working"
        def sample(second):
            self.clock.return_value = second
            return terms.Observation(self.space, [self.item], 1, (self.manager, False, [self.worker]))
        with patch.object(terms, "waiter_alive", return_value=True) as alive:
            put(terms.receiver(self.space), dict(ref="t1@1", at=portfolio.stamp(0)))
            self.assertFalse(sample(0).can_wake)
            self.assertFalse(sample(100).can_wake)
            self.assertFalse(sample(221).can_wake)
            self.worker["status"]["state"] = "done"
            self.assertFalse(sample(222).can_wake)
            self.worker["status"]["state"] = "working"
            alive.return_value = False
            self.assertTrue(sample(223).can_wake)
            self.manager["status"]["state"] = "working"
            self.assertFalse(sample(224).can_wake)

    def test_handoff_and_answers_lease(self):
        def sample(second, offered=False):
            self.clock.return_value = second
            return terms.Observation(self.space, [self.item], 1, (self.manager, offered, [self.worker]))
        with patch.object(terms, "waiter_alive", return_value=True):
            sample(0)
            self.assertIsNone(sample(60, offered=True).unasked.summary())
            self.assertIsNone(sample(61).unasked.summary())
            put(terms.receiver(self.space), dict(ref="t1@1", at=portfolio.stamp(), answers=True))
            self.assertIsNone(sample(121).unasked.summary())
            put(terms.receiver(self.space), dict(ref="t1@1", at=portfolio.stamp(), answers=False))
            self.assertIsNone(sample(122).unasked.summary())
            self.assertEqual(sample(182).unasked.stage, 1)
            put(terms.receiver(self.space), dict(ref="t1@1", at=portfolio.stamp(), answers=False))
            second = sample(242)
            self.assertEqual(second.unasked.stage, 2)
            self.assertFalse(second.can_wake)
            self.manager["turn"] += 1
            self.assertIsNone(sample(243).unasked.summary())

    def test_queue_retry(self):
        self.observe(0)
        tracker = self.observe(60)
        self.assertTrue(tracker.manager_event("t1@1", wake=True, collect=False))
        tracker.cancel_queue()
        self.assertTrue(self.observe(61).manager_event("t1@1", wake=True, collect=False))
        self.assertIsNone(self.observe(62).manager_event("t1@1", wake=True, collect=False))
        self.manager["status"]["state"] = "working"
        self.assertTrue(self.observe(63).manager_event("t1@1", wake=False, collect=True))
        self.assertIsNone(self.observe(64).manager_event("t1@1", wake=False, collect=True))

    def test_saved_event_invalidation(self):
        for change in ("ask", "update"):
            self.observe(0)
            self.assertTrue(self.observe(60).manager_event("t1@1", wake=True, collect=False))
            if change == "ask":
                self.item["questions"].append(dict(answer=None, closed=True))
            else:
                self.item["state"] = "accepted"
            self.assertIsNone(self.observe(61).manager_event("t1@1", wake=False, collect=True))


class TestRecheckOrder(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.clock = stack.enter_context(patch.object(portfolio.time, "time"))
        stack.enter_context(patch.object(sup.directives, "save"))
        self.inbox = object.__new__(sup.directives.Inbox)
        self.keep_args = SimpleNamespace(op="keep")

    def start(self, due=None):
        self.clock.return_value = 0
        self.q = dict(id="question", at=portfolio.stamp(), scene="cli_prompt", answer=None,
                      escalated=True, terminals={"ref": dict(turn=0, status="blocked")})
        if due is not None:
            self.q["due"] = portfolio.stamp(due)
        self.item = dict(id="item", state="question", questions=[self.q], history=[])

    def poll(self, unknown=False, consume=True):
        readings = {}
        if unknown is not None:
            readings["question"] = {"ref": dict(identity_mismatch=True) if unknown else dict(status="blocked", turn=0)}
        return self.inbox.poll([self.item], None, False, True, {}, consume=consume, readings=readings)

    def keep(self):
        sup.directives.maintain(self.item, self.q, self.keep_args)

    def test_intermittent_terminal_reads(self):
        self.start()
        self.q["terminals"]["other"] = dict(turn=0, status="blocked")
        live = dict(turn=0, status="blocked")

        def read(first, other=live):
            readings = {"question": {"ref": first, "other": other}}
            return self.inbox.poll([self.item], None, False, True, {}, readings=readings)

        for _ in range(3):
            self.assertIsNone(read(None))
            self.assertIsNone(read(live))
        self.assertIsNone(read(None))
        self.assertIsNone(read(live, None))
        self.assertIsNone(self.poll(None))
        self.assertEqual(read(live, None)["reason"], "unknown")
        self.assertIsNone(read(live, None))
        self.assertIsNone(read(live))
        self.assertIsNone(read(live, None))
        self.assertEqual(read(live, None)["reason"], "unknown")
        self.assertIsNone(self.q["answer"])

    def test_update_hint_for_held_answer(self):
        from types import SimpleNamespace
        self.start()
        self.item.update(state="pr")
        self.q.update(answer=dict(at=portfolio.stamp()), received_at=None)
        for notice in ("unverified_close", "closed"):
            self.item["pr_notice"] = notice
            for state in ("done", "failed", "accepted"):
                with self.subTest(notice=notice, state=state), self.assertRaises(terms.hc.Failure) as error:
                    sup.directives.update(self.item, SimpleNamespace(state=state), {})
                data = error.exception.data
                self.assertEqual(data["cause"], "answers_waiting")
                self.assertEqual(data["question_ids"], [self.q["id"]])
                if notice == "unverified_close":
                    self.assertIn("保留中", data["hint"])
                    self.assertNotIn("receive", data["hint"])
                else:
                    self.assertEqual(data["hint"], "mgr-hc directive receive <質問ID>")

    def test_held_alert_threshold(self):
        from types import SimpleNamespace
        self.start()
        self.item.update(state="pr", project="a", pr_notice="unverified_close")
        self.inbox.items = [self.item]
        self.inbox.portfolio = SimpleNamespace(policy=dict(answer_wait_minutes=5))
        self.q.update(answer=dict(at=portfolio.stamp()), received_at=None)
        self.clock.return_value = 299
        self.assertFalse(list(sup.answer_alerts(self.inbox, consume=True)))
        self.clock.return_value = 300
        alert, = sup.answer_alerts(self.inbox, consume=True)
        self.assertEqual((alert["kind"], alert["to"], alert["held"]), ("answer_waiting", self.q["id"], True))
        self.clock.return_value = 3600
        self.assertFalse(list(sup.answer_alerts(self.inbox, consume=True)))
        self.item["pr_notice"] = "closed"
        self.assertFalse(list(sup.answer_alerts(self.inbox, consume=True)))

    def test_receipt_alert_threshold(self):
        from types import SimpleNamespace
        self.start()
        self.item.update(state="accepted", project="a")
        self.inbox.items = [self.item]
        self.inbox.portfolio = SimpleNamespace(policy=dict(answer_wait_minutes=5))
        self.q.update(answer=dict(at=portfolio.stamp()), delivered=True)
        self.clock.return_value = 300
        self.assertFalse(list(sup.answer_alerts(self.inbox, consume=True)))  # legacy delivery
        self.q["received_at"] = None
        self.clock.return_value = 299
        self.assertFalse(list(sup.answer_alerts(self.inbox, consume=True)))
        self.clock.return_value = 300
        expected = [{"project": "a", "kind": "answer_waiting", "from": None, "to": self.q["id"]}]
        self.assertEqual(list(sup.answer_alerts(self.inbox, consume=False)), expected)
        self.assertEqual(list(sup.answer_alerts(self.inbox, consume=True)), expected)
        self.assertFalse(list(sup.answer_alerts(self.inbox, consume=True)))

    def test_withdraw_before_receipt(self):
        from types import SimpleNamespace
        self.start()
        self.q.update(answer=dict(quote="original"), received_at=None)
        other = dict(self.q, id="other", answer=None)
        self.item["questions"].append(other)
        sup.directives.maintain(self.item, self.q, SimpleNamespace(op="withdraw", reason="changed"))
        self.assertEqual(self.item["state"], "question")
        self.assertEqual(sup.directives.pending(self.item), [other])
        self.assertFalse(sup.directives.outstanding([self.item]))
        self.assertEqual(self.q["answer"]["quote"], "original")
        self.assertIsNone(self.poll())

    def test_legacy_closed_answer(self):
        for state, delivered in product(("open", "sha_changed"), (False, True)):
            with self.subTest(state=state, delivered=delivered):
                self.start()
                self.item.update(state="pr", root="root", pr="url", sha="sha", pr_state="closed",
                                 history=[dict(at=portfolio.stamp())])
                self.q.update(scene="merge_approval", answer=dict(by="user", quote="yes"), delivered=delivered)
                version = sup.directives.pr_version(self.item)
                event = self.inbox.poll([self.item], None, False, True, {version: state})
                self.assertEqual(event["reason"], "reopened")
                self.assertNotIn("pr_state", self.item)
                self.assertNotIn("pr_notice", self.item)
                self.assertTrue(self.q["pr_closed_time_unknown"])
                self.assertNotIn("pr_closed_at", self.q)
                self.assertEqual(self.q["answer"]["quote"], "yes")
                if not delivered:
                    reply = self.inbox.poll([self.item], None, False, True, {version: state})
                    self.assertEqual(reply["event"], "answer")
                    self.assertTrue(reply["pr_closed_time_unknown"])
                    self.assertNotIn("pr_closed_at", reply)
                self.assertIsNone(self.poll())

    def test_all_trigger_orders(self):
        # Place the deadline before or after the age threshold, with a keep
        # in either gap, both gaps, or neither. The outage lasts to the end.
        for order in permutations(("unknown", "age", "due")):
            for keeps in product((False, True), repeat=2):
                with self.subTest(order=order, keeps=keeps):
                    times = {}
                    since = now = 0
                    for reason, keep in zip(order, (*keeps, False)):
                        now = since + 86400 if reason == "age" else now + 3600
                        times[reason] = now
                        if keep:
                            since = now
                    self.start(times["due"])
                    for reason, keep in zip(order, (*keeps, False)):
                        self.clock.return_value = times[reason]
                        unknown = times[reason] >= times["unknown"]
                        self.assertEqual(self.poll(unknown)["reasons"], [reason])
                        self.assertIsNone(self.poll(unknown))
                        if keep:
                            self.keep()
                    self.keep()
                    self.assertIsNone(self.poll(True))
                    self.clock.return_value += 86400
                    self.assertEqual(self.poll(True)["reasons"], ["age"])
                    self.assertIsNone(self.poll(True))

    def test_recovery_order(self):
        for sequence in ("keep-first", "recover-first", "no-keep"):
            with self.subTest(sequence=sequence):
                self.start()
                self.assertEqual(self.poll(True)["reason"], "unknown")
                if sequence == "keep-first":
                    self.keep()
                self.assertIsNone(self.poll(None))
                self.assertIsNone(self.poll(True))
                self.assertIsNone(self.poll(False))
                if sequence == "recover-first":
                    self.keep()
                self.assertEqual(self.poll(True)["reason"], "unknown")
                self.assertIsNone(self.poll(True))

    def test_deadline_supersedes_age(self):
        self.start(25 * 3600)
        self.clock.return_value = 24 * 3600 + 1
        self.assertEqual(self.poll()["reason"], "age")
        self.clock.return_value = 25 * 3600 + 1
        self.assertEqual(self.poll()["reason"], "due")
        self.assertEqual(self.q["superseded"][0]["reason"], "age")
        self.assertIsNone(self.poll())
        self.keep()
        self.assertIsNone(self.poll())

    def test_deadline_between_collect_and_keep(self):
        self.start(25 * 3600)
        self.clock.return_value = 24 * 3600 + 1
        self.assertEqual(self.poll()["reason"], "age")
        self.clock.return_value = 25 * 3600 + 1
        self.keep()
        self.assertEqual(self.poll()["reason"], "due")
        self.assertIsNone(self.poll())

    def test_combined_and_deferred(self):
        for wake in (False, True):
            with self.subTest(wake=wake):
                self.start(86400)
                if wake:
                    self.assertEqual(self.poll(True, consume=False)["reason"], "unknown")
                self.clock.return_value = 86400
                preview = self.poll(True, consume=False)
                self.assertEqual(preview["reason"], "due")
                self.assertEqual(preview["reasons"], ["due", "age", "unknown"])
                with self.assertRaises(sup.hc.Failure) as error:
                    self.keep()
                self.assertEqual(error.exception.data["cause"], "not_delivered")
                self.assertEqual(self.poll(True), preview)
                self.keep()
                self.assertIsNone(self.poll(True))

    def test_end_before_collection(self):
        self.start(0)
        self.assertEqual(self.poll(consume=False)["reason"], "due")
        result = self.inbox.poll([self.item], None, False, True, {},
                                 readings={"question": {"ref": dict(finished=True)}})
        self.assertEqual(result["event"], "closed")
        self.assertIsNone(self.poll())
        self.assertIsNone(self.q["answer"])

    def test_pr_outage_recovery(self):
        self.start()
        self.item.update(state="pr", root="root", pr="url", sha="sha", history=[dict(at=portfolio.stamp())])
        self.q.update(scene="merge_approval")
        version = sup.directives.pr_version(self.item)

        def poll(state):
            return self.inbox.poll([self.item], None, False, True, {version: state})

        self.assertIsNone(poll(None))
        self.assertEqual(poll(None)["reason"], "unknown")
        self.assertIsNone(self.poll(None))
        self.assertIsNone(poll(None))
        self.assertIsNone(poll("open"))
        self.keep()
        self.assertIsNone(poll(None))
        self.assertEqual(poll(None)["reason"], "unknown")
        self.assertEqual(poll("closed")["pr_state"], "closed")
        self.assertEqual(poll("open")["reason"], "reopened")
        self.assertIsNone(poll("open"))

    def test_close_before_answer(self):
        self.start()
        self.item.update(state="pr", root="root", pr="url", sha="sha", history=[dict(at=portfolio.stamp())])
        self.q.update(scene="merge_approval", answer=dict(by="user", quote="yes"))
        version = sup.directives.pr_version(self.item)
        result = self.inbox.poll([self.item], None, False, True, {version: "closed"})
        self.assertEqual(result["pr_state"], "closed")
        self.assertEqual(self.poll()["event"], "answer")
        self.assertIsNone(self.poll())


class TestWakeLogic(unittest.TestCase):
    def test_silent_changes(self):
        import tempfile
        def project(name, state):
            return dict(id=name, state=state, goal=None, goal_hash=None, goal_error=None,
                        wake_allowed=state == "lapsed", wake_failed=False, directives=[], questions=[])
        for state in ("ready", "lapsed"):
            sample = dict(used_percent=0, resets_at=portfolio.stamp(20))
            summary = dict(home={}, report=dict(due=True), paused=False,
                           projects=[project("a", state), project("b", "busy")],
                           usage={"claude": dict(windows=[sample])})
            with tempfile.TemporaryDirectory() as d, patch.object(sup, "WATCH", Path(d) / "watch"), \
                    patch("mgr_portfolio.time.time") as clock:
                clock.return_value = 10
                sup.changes(summary)
                summary["projects"] = [project("a", "busy"), project("b", "ready")]
                summary["report"]["due"] = False
                sample["used_percent"] = 100
                self.assertEqual([x["project"] for x in sup.changes(summary, consume=False)], ["b"])
                summary["projects"][0] = project("a", state)
                summary["report"]["due"] = True
                sample["used_percent"] = None
                clock.return_value = 21
                events = sup.changes(summary, consume=False)
                expected = ["state", "state", "report", "usage"]
                if state == "lapsed":
                    expected.append("wake_allowed")
                self.assertCountEqual([e["kind"] for e in events], expected)
                self.assertCountEqual(sup.changes(summary, consume=False), events)
                self.assertCountEqual(sup.changes(summary), events)
                self.assertEqual(sup.changes(summary), [])

    def test_turns(self):
        import mgr_wake as wake
        def term(state, turn):
            return dict(status=dict(app="codex", state=state), turn=turn)
        for state in ("idle", "done", "working"):
            before = term(state, 4)
            threshold = 5 if state == "working" else 4
            for after, turn in product(("working", "done", "idle"), (4, 5, 6)):
                expected = turn > threshold or (turn == threshold and after == "working")
                self.assertEqual(wake.started(before, term(after, turn)), expected)

    def test_config(self):
        import mgr_llm as llm
        from tempfile import TemporaryDirectory
        original = llm.CONFIG.read_bytes()
        self.assertEqual(llm.manager("codex")["cli"], "codex")
        with TemporaryDirectory() as d, patch.object(llm, "CONFIG", Path(d) / "mapping.yaml"):
            def rejected(cause="bad_llm_config"):
                with self.assertRaises(terms.hc.Failure) as exc:
                    llm.manager("codex")
                self.assertEqual(exc.exception.data["cause"], cause)
                self.assertIn("key", exc.exception.data)
            rejected()
            llm.CONFIG.write_bytes(b"\xff")
            rejected()
            for raw in ("", "manager:", "manager: {}", "manager:\n  inheritFromRuntime: true"):
                llm.CONFIG.write_text(raw)
                for cli in ("codex", "claude"):
                    self.assertEqual(llm.manager(cli)["cli"], cli)
                with self.assertRaises(terms.hc.Failure) as error:
                    llm.manager("unknown")
                self.assertEqual(error.exception.data["cause"], "unknown_cli")
            for entry in ("unknown: a", "model: bad", "model: codex\n  model: codex", "instances: []",
                          "inheritFromRuntime: false", "inheritFromRuntime: 'true'", "effort: 3",
                          "inheritFromRuntime: true\n  model: codex", "effort: -x", "effort: ''",
                          'concreteModel: "a b"', 'effort: "a\\n"', "concreteModel: a'b", "model: {}"):
                with self.subTest(entry=entry):
                    llm.CONFIG.write_text("manager:\n  " + entry)
                    rejected()
            for raw in ("  manager:", "{manager: {model: codex}}", "---", "? manager",
                        "<<: *other", "manager:\n- other", r'"manag\er":', "manager:\n  effort: 0x10",
                        "manager:\n  effort: 1_0", "manager:\n  effort: model+", "manager:\n  effort: a:"):
                llm.CONFIG.write_text(raw)
                rejected()
            llm.CONFIG.write_text("\ufeffother:\n- arbitrary\n'manager':\n  model: codex\n  effort: '0x10'")
            self.assertEqual(llm.manager("claude"), dict(cli="codex", effort="0x10", concreteModel=None))
            llm.CONFIG.write_text("manager:\n  model: agy")
            rejected("unsupported_cli")
            for model, cli in (("claude-code", "claude"), ("codex", "codex")):
                for concrete, effort in product((False, True), repeat=2):
                    raw = "other:\n  arbitrary: []\nmanager:\n  model: " + model + " # comment\n"
                    if concrete:
                        raw += "  concreteModel: 'sample'\n"
                    if effort:
                        raw += '  effort: "medium"\n'
                    llm.CONFIG.write_text(raw)
                    command = llm.command("mgr", **llm.manager("unknown"))
                    self.assertEqual(command[0], cli)
                    self.assertEqual("sample" in command, concrete)
                    self.assertEqual(("medium" if cli == "claude" else 'model_reasoning_effort="medium"')
                                     in command, effort)
        self.assertEqual(llm.CONFIG.read_bytes(), original)


class TestCliCombinations(Sandbox):
    def test_lifecycle(self):
        self.setup_home()
        self.save()
        self.setup_manager()
        self.env["CODEX_THREAD_ID"] = "local-manager"
        supervisor = "t1"
        for i, (app, manager) in enumerate(product(("claude-code", "codex"), repeat=2), 3):
            with self.subTest(supervisor=app, manager=manager):
                self.edit(supervisor, status=dict(app=app, state="done"))
                self.edit("t2", status=dict(app=manager, state="done"))
                self.ready()
                self.file.write_text("work")
                key = self.assign(me=supervisor)["id"]
                self.guards.pop("t2").close()
                self.lease.unlink()

                def receive():
                    if manager == "codex":
                        self.mgr("wait", "--wake")
                        return self.mgr("wait", "--collect")
                    return self.receive()

                self.assertEqual(receive()["event"], "directive")
                self.mgr("update", key, "--state", "accepted", "--task", "example")
                old = self.ask(key)["number"]
                self.mgr("withdraw", old, "--reason", "resolved")
                question = self.ask(key)["question_id"]
                self.edit(supervisor, state="finished")
                previous, supervisor = supervisor, f"t{i}"
                replacement = "claude-code" if app == "codex" else "codex"
                self.plain(supervisor, status=dict(state="idle", app=replacement))
                self.invoke("adopt", me=supervisor)
                self.assertEqual(self.invoke("status", me=supervisor)["projects"][0]["questions"][0]["id"],
                                 question)
                self.edit(previous, state="live")
                self.invoke("watch", "--collect", me=previous, rc=1)
                self.edit(previous, state="finished")
                put(self.file, dict(CHOICE, choice="a", rev=1, text="chosen"))
                number = self.mgr("show", key)["questions"][-1]["number"]
                self.answer(number, me=supervisor)
                self.assertEqual(receive()["number"], number)
                self.assertEqual(self.mgr("receive", question)["question_id"], question)
                self.mgr("withdraw", question, "--answered", "--reason", "changed")
                self.mgr("update", key, "--state", "done", "--note", "result", "--decisions", "[]")
                if replacement == "codex":
                    self.invoke("watch", "--wake", me=supervisor)
                self.assertEqual(self.invoke("watch", "--collect", me=supervisor)["finished"][0]["id"], key)
                self.invoke("seen", key, me=supervisor)
                self.assertFalse(self.invoke("status", me=supervisor)["finished"])


class TestWaitGuard(unittest.TestCase):
    def setUp(self):
        import mgr_wake as wake
        self.wake = wake
        import tempfile
        self.me = dict(address="t1", created_ms=1, state="live", pid=11,
                       status=dict(state="done", app="codex"), turn=1)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, HC_TERMINAL_ID="t1", CODEX_THREAD_ID="thread"))
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(wake, "STATE", self.base))
        self.get = stack.enter_context(patch.object(terms.hc, "get", return_value=self.me))
        self.inside = stack.enter_context(patch.object(terms.hc, "inside", return_value=True))
        self.queue = stack.enter_context(patch.object(wake, "queue", return_value=True))
        self.notice = stack.enter_context(patch.object(terms.hc, "execute"))
        stack.enter_context(patch.object(wake.time, "sleep"))

    def test_terminal_loss(self):
        for change in (dict(state="finished"), dict(created_ms=2), dict(pid=0),
                       dict(foreground=dict(name="zsh", pid=11)), None):
            for point in ("waiting", "sending", "notifying"):
                with self.subTest(change=change, point=point):
                    self.get.side_effect = None
                    self.inside.side_effect = lambda pid, strict: pid != 0
                    waiter = self.wake.Wait()
                    self.get.side_effect = [dict(self.me, **change) if change is not None
                                            else terms.hc.Failure(cause="not_found")]
                    with self.assertRaises(terms.hc.TerminalGone):
                        if point == "waiting":
                            waiter.next_check = 0
                            with waiter.monitor():
                                terms.hc.checkpoint()
                        elif point == "sending":
                            waiter.send("test")
                        else:
                            waiter.before = self.me
                            waiter.confirm()
        self.queue.assert_not_called()
        self.notice.assert_not_called()

    def test_retry_and_idle_timeout(self):
        waiter = self.wake.Wait()
        self.get.side_effect = [terms.hc.Failure(cause="offline"), self.me]
        waiter.send("test")
        self.queue.assert_called_once()
        self.get.side_effect = None
        with patch.object(self.wake.time, "monotonic", side_effect=range(200)):
            with self.assertRaises(terms.hc.Failure) as error:
                waiter.confirm()
        self.assertEqual(error.exception.rc, 3)
        self.assertEqual(error.exception.data["result"], "wake_failed")
        self.notice.assert_called_once()
        self.queue.assert_called_once()

    def test_identity_retry(self):
        waiter = self.wake.Wait()
        waiter.retryable = True
        self.inside.side_effect = [terms.hc.Failure(), True, True]
        with self.assertRaises(self.wake.Retry):
            waiter.send("test")
        self.queue.assert_not_called()
        self.assertTrue(waiter.retry())
        waiter.send("test")
        self.queue.assert_called_once()

    def test_unknown_cli_timeout(self):
        waiter = self.wake.Wait()
        self.get.return_value = dict(self.me, status=dict(state="done"))
        with patch.object(self.wake.time, "monotonic") as clock:
            for seconds in (0, 59):
                clock.return_value = seconds
                with self.assertRaises(self.wake.Retry):
                    waiter.send("test")
            clock.return_value = 60
            waiter.send("test")
            with self.assertRaises(terms.hc.Failure) as failure:
                waiter.confirm()
            self.assertEqual(failure.exception.data["result"], "wake_failed")
        self.get.return_value = dict(self.me, status=dict(state="done", app="claude-code"))
        with self.assertRaises(terms.hc.TerminalGone):
            waiter.check()
        self.queue.assert_not_called()
        self.notice.assert_called_once()

    def test_manager_replaced_during_pre_send_retry(self):
        from types import SimpleNamespace
        hc = terms.hc
        waiter = self.wake.Wait()
        space = hc.Space("project", "a", "title", waiter.ref)
        space.path = self.base / "manager.json"
        put(space.path, dict(manager_ref=waiter.ref))
        target = dict(self.me, address="t2", created_ms=2,
                      labels={"mgr.space": "a", "mgr.root": "project", "mgr.kind": "persona"})
        self.get.side_effect = [target, hc.Failure(cause="offline"), self.me]
        self.wake.time.sleep.side_effect = lambda _: put(space.path, dict(manager_ref="t3@3"))
        args = SimpleNamespace(op="wait", ref="t2@2", after=None)
        with self.assertRaises(hc.Failure) as error:
            self.wake.wait_for_target(args, space, waiter)
        self.assertEqual(error.exception.data["result"], "not_manager")
        self.queue.assert_not_called()
        self.notice.assert_not_called()

    def test_malformed_shell_pid(self):
        waiter = self.wake.Wait()
        malformed = dict(self.me, foreground=dict(name="zsh", pid=11.0))
        self.get.side_effect = [malformed, self.me]
        waiter.send("test")
        self.assertIs(waiter.before, self.me)
        self.queue.assert_called_once()
        self.get.side_effect = [malformed, dict(self.me, turn=2)]
        self.assertEqual(self.wake.remote_result(self.me)["result"], "started")
        self.notice.assert_not_called()

    def test_malformed_self_before_queue(self):
        from types import SimpleNamespace
        waiter = self.wake.Wait()
        self.get.side_effect = [dict(self.me, status=42), dict(self.me, turn="bad"), self.me]
        space = SimpleNamespace(me=waiter.ref, authorize=lambda: None)
        args = SimpleNamespace(op="wait", ref="t2@2")
        with patch.object(terms.hc, "dispatch", return_value=(0, dict(result="stopped"))):
            self.wake.wait_for_target(args, space, waiter)
        self.assertIs(waiter.before, self.me)
        self.queue.assert_called_once()
        self.notice.assert_not_called()

    def test_monitor_during_notification_lookup(self):
        waiter = self.wake.Wait(notify=sup.unattended)
        waiter.before = self.me

        def lookup():
            self.assertIs(terms.hc.MONITOR, waiter)
            self.get.return_value = dict(self.me, state="finished")
            waiter.next_check = 0
            terms.hc.checkpoint()

        with patch.object(terms, "supervisor", side_effect=lookup):
            with self.assertRaises(terms.hc.TerminalGone):
                waiter.confirm()
        self.assertIsNone(terms.hc.MONITOR)
        self.notice.assert_not_called()

    def test_registration_retry_releases_state(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        args = sup.arguments(["wait", "--wake"], True)
        waiter = args.waiter = self.wake.Wait()
        pending = self.base / "starting"
        pending.touch()
        held = []

        @contextmanager
        def state():
            held.append(True)
            try:
                yield
            finally:
                held.pop()

        @contextmanager
        def contention():
            self.assertTrue(held)
            self.assertTrue(waiter.retryable)
            waiter.next_check = 0
            self.get.side_effect = terms.hc.Failure(cause="offline")
            terms.hc.checkpoint()
            self.fail("registration proceeded offline")
            yield

        def retry():
            self.assertFalse(held)
            pending.write_text(waiter.ref)
            return False

        space = SimpleNamespace(me=waiter.ref, sid="a", space_lock=contention)
        with waiter.monitor(), patch.object(terms, "STATE", self.base), patch.object(sup, "state_lock", state), \
                patch.object(terms.hc.Space, "current", return_value=space), patch.object(waiter, "retry", retry):
            self.assertEqual(sup.manager_session(args, pending)["event"], "stopped")
        self.queue.assert_not_called()

    def test_remote_wake_respects_local_cooldown(self):
        from types import SimpleNamespace
        from contextlib import contextmanager
        ref = terms.hc.ref(self.me)
        args = SimpleNamespace(op="wake")
        obs = object.__new__(terms.Observation)
        obs.manager, obs.reference, obs.space = self.me, ref, None
        obs.path, obs.can_wake = self.base / "observation", True
        obs.data = dict(read=[None, None, "not_needed"])
        held = []

        @contextmanager
        def lock():
            held.append(True)
            try:
                yield
            finally:
                held.pop()

        with ExitStack() as stack:
            stack.enter_context(patch.object(sup, "state_lock", lock))
            stack.enter_context(patch.object(sup, "locked_command", lambda args: obs.wake(1)))
            stack.enter_context(patch.object(terms, "PAUSE", self.base / "pause"))
            stack.enter_context(patch.object(self.wake, "lookup", return_value={}))
            stack.enter_context(patch.object(self.wake, "remote_result", return_value="started"))
            clock = stack.enter_context(patch.object(self.wake.time, "time", return_value=100))

            def resume(seconds):
                self.assertFalse(held)
                self.assertNotIn("sent", obs.data)
                self.queue.assert_not_called()
                clock.return_value = 160

            self.wake.time.sleep.side_effect = resume
            self.wake.empty(ref)
            self.assertEqual(sup.command(args), "started")
            self.assertEqual(clock(), 160)
            self.queue.assert_called_once()

    def test_parallel_failure_cooldown(self):
        from threading import Event
        from types import SimpleNamespace
        space = SimpleNamespace(me="t1@1", authorize=lambda: None)
        entered, contended, finished = Event(), Event(), Event()
        sends = []
        with patch.object(self.wake.time, "time", return_value=100) as clock, \
                patch.object(terms.hc, "dispatch", side_effect=terms.hc.Failure("unknown")), \
                patch.object(self.wake.time, "sleep") as sleep, ThreadPoolExecutor(2) as pool:
            def queue(*args):
                sends.append(clock())
                entered.set()
                self.assertTrue(contended.wait(3))
                return True

            def retry(seconds):
                if not finished.is_set():
                    contended.set()
                    self.assertTrue(finished.wait(3))
                clock.return_value += seconds

            def run(ref):
                args = SimpleNamespace(op="wait", ref=ref)
                self.wake.wait_for_target(args, space, self.wake.Wait())

            sleep.side_effect = retry
            self.queue.side_effect = queue
            first = pool.submit(run, "t2@2")
            self.assertTrue(entered.wait(3))
            second = pool.submit(run, "t3@3")
            try:
                first.result(timeout=5)
            finally:
                finished.set()
            second.result(timeout=5)
        self.assertEqual(sends, [100, 160])

    def test_cooldown_dispatch(self):
        import tempfile
        from types import SimpleNamespace
        space = SimpleNamespace(me="t1@1", authorize=lambda: None)
        args = SimpleNamespace(op="wait", ref="t2@2")
        with tempfile.TemporaryDirectory() as d, patch.object(self.wake, "STATE", Path(d)), \
                patch.object(self.wake.time, "time", return_value=10) as clock, \
                patch.object(terms.hc, "dispatch", side_effect=terms.hc.Failure("unknown")), \
                patch.object(self.wake.time, "sleep") as sleep:
            sleep.side_effect = lambda seconds: setattr(clock, "return_value", clock()+seconds)
            sends = []
            self.queue.side_effect = lambda *args: sends.append(clock()) or True
            self.wake.empty(space.me)
            for _ in range(2):
                self.wake.wait_for_target(args, space, self.wake.Wait())
            self.assertEqual(sends, [70, 130])

    def test_deferred_pr(self):
        from types import SimpleNamespace
        import tempfile
        with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
            base = Path(d)
            for module in (self.wake, terms, sup):
                stack.enter_context(patch.object(module, "STATE", base))
            stack.enter_context(patch.object(sup, "CONFIG", base))
            stack.enter_context(patch.object(sup, "PAUSE", base / "pause"))
            stack.enter_context(patch.object(sup.directives, "records", return_value=[]))
            clock = stack.enter_context(patch.object(self.wake.time, "time"))
            space = SimpleNamespace(me="t1@1", sid="a", root="project", authorize=lambda: {})
            project = SimpleNamespace(projects={"a": {"root": space.root}}, policy=dict(unasked_minutes=5), error=None)
            stack.enter_context(patch.object(sup.directives, "save"))
            for state in ("merged", "closed"):
                item = dict(id="item", root=space.root, project="a", state="pr",
                            sha="abc", pr="url", history=[dict(at="now")], questions=[])
                stack.enter_context(patch.object(sup.directives, "records", return_value=[item]))
                args = sup.arguments(["wait", "--wake"], True)
                args.waiter = self.wake.Wait()
                clock.return_value = 100
                put(terms.receiver(space), dict(at=portfolio.stamp(), token="token"))
                self.wake.empty(space.me)
                sent = []
                self.queue.side_effect = lambda *args: sent.append(clock()) or True
                for second in (100, 159, 160):
                    clock.return_value = second
                    checks = {sup.directives.pr_version(item): state} if second == 100 else {}
                    result = sup.manager_command(args, space, "token", project, (True, [], checks, {}))
                    if second < 160:
                        self.assertIsNone(result)
                self.assertEqual(result["pr_state"], state)
                self.assertEqual(sent, [160])
                self.assertNotIn("pr_state", item)

    def test_busy_and_blocked_do_not_expire(self):
        for state in ("working", "blocked"):
            busy = dict(self.me, status=dict(state=state, app="codex"))
            if state == "blocked":
                busy["status"]["kind"] = "permission"
            self.get.return_value = busy
            waiter = self.wake.Wait()
            waiter.send("test")
            self.get.side_effect = [busy] * 130 + [dict(self.me, turn=3)]
            with patch.object(self.wake.time, "monotonic", side_effect=range(500)):
                waiter.confirm()
            self.get.side_effect = None
        self.notice.assert_not_called()
