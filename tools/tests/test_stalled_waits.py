"""Stalled directives and replacement of a live pre-update receiver."""
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_mgr_sup import Sandbox, portfolio, put, read, terms


class TestStall(Sandbox):
    def backdate(self, seconds=1801):
        self.project()
        data = read(self.observed)
        data["stall"]["since"] = portfolio.stamp(time.time()-seconds)
        put(self.observed, data)

    def kinds(self):
        return [(c["kind"], c["to"]) for c in self.invoke("watch", "--collect")["changes"]
                if c["kind"] in ("stalled", "note", "unasked")]

    def test_flow(self):
        key = self.accepted()
        self.edit("t2", status=dict(app="claude-code", state="working", msg="anything"))
        self.assertIsNone(self.project()["stalled"])
        before = self.mgr("show", key)
        self.assertEqual(self.mgr("update", key, "--state", "accepted", rc=1)["cause"], "invalid")
        self.mgr("update", key, "--state", "accepted", "--note", "remainder; resume at 09:00",
                 "--task", "ignored", "--issue", "ignored")
        after = self.mgr("show", key)
        for field in ("history", "task", "issue"):
            self.assertEqual(before[field], after[field])
        self.assertEqual(before["last_update_step"], after["last_update_step"])
        self.assertEqual(self.project()["directives"][0]["note"], "remainder; resume at 09:00")
        self.assertEqual(self.kinds(), [("note", key)])
        self.assertEqual(self.kinds(), [])
        self.backdate()
        self.assertEqual(self.kinds(), [("stalled", [key])])
        self.assertEqual(self.kinds(), [])
        status = self.invoke("status")
        self.assertEqual(status["projects"][0]["stalled"]["ids"], [key])
        self.assertEqual(status["waiting_user"], [])
        self.edit("t2", turn=9)
        self.assertEqual(self.kinds(), [])
        self.assertIsNotNone(self.project()["stalled"])
        self.mgr("update", key, "--state", "accepted", "--note", "more")
        q = self.ask(key)["question_id"]
        self.assertIsNone(self.project()["stalled"])
        self.assertEqual(self.kinds(), [])
        self.mgr("withdraw", q, "--reason", "x")
        self.assertIsNone(self.project()["stalled"])
        self.backdate()
        self.assertEqual(self.kinds(), [("stalled", [key])])
        self.mgr("update", key, "--state", "done", "--note", "ok", "--decisions", "[]")
        self.assertIsNone(self.project()["stalled"])

    def test_question_note_and_other_alerts(self):
        key = self.accepted()
        approval = self.mgr("ask", key, "--title", "確認", "--scene", "must_stop", "--target", "change",
                            "--account", "例", "--file", self.file)["question_id"]
        waiting = self.ask(key, "other")["question_id"]
        pending = self.ask(key, "other")["question_id"]
        put(self.file, dict(text="yes", quote="original"))
        self.answer(approval, "user")
        receipt = self.mgr("receive", approval)
        self.answer(waiting, "user")
        path = self.state / "directives" / (key + ".json")
        item = read(path)
        item["questions"][1]["answer"]["at"] = portfolio.stamp(time.time()-301)
        put(path, item)
        before = self.invoke("status")
        self.assertEqual([q["question"]["id"] for q in before["waiting_user"]], [pending])
        self.assertEqual(before["projects"][0]["answers_waiting"], [waiting])
        self.mgr("update", key, "--state", "accepted", "--note", "resume at 09:00")
        self.assertEqual(read(path), dict(item, note="resume at 09:00", note_unseen=True))
        after = self.invoke("status")
        self.assertEqual(after["waiting_user"], before["waiting_user"])
        for field in ("answers_waiting", "unasked", "stalled", "since", "state"):
            self.assertEqual(after["projects"][0][field], before["projects"][0][field])
        self.assertEqual(after["projects"][0]["state"], "question")
        self.edit("t2", status=dict(app="claude-code", state="blocked"))
        for count in (1, 0):
            changes = self.invoke("watch", "--collect")["changes"]
            alerts = [(c["kind"], c["to"]) for c in changes
                      if c["kind"] in ("note", "answer_waiting", "state", "stalled", "unasked")]
            self.assertCountEqual(alerts, [("note", key), ("answer_waiting", waiting), ("state", "attention")]*count)
        self.assertEqual(self.mgr("receive", approval), dict(receipt, answers_waiting=[waiting]))
        self.mgr("withdraw", approval, "--answered", "--reason", "changed")
        self.assertEqual(self.mgr("show", key)["state"], "question")

    def test_codex_wake(self):
        key = self.accepted()
        self.env["CODEX_THREAD_ID"] = "private-thread"
        self.edit("t1", status=dict(app="codex", state="working"))
        self.put(queue_target="t1")
        self.edit("t2", status=dict(app="claude-code", state="working", msg="anything"))
        self.backdate()
        for option, count in (("--wake", 1), ("--collect", 1), ("--collect", 0)):
            changes = self.invoke("watch", option)["changes"]
            self.assertEqual([c["to"] for c in changes if c["kind"] == "stalled"], [[key]]*count)


SHELL = dict(app="claude-code", state="working", msg="1 shell still running")


class TestOldWait(Sandbox):
    def old_waiter(self, *, answers=False):
        self.ready()
        put(self.lease, dict(read(self.lease), answers=answers))
        self.edit("t2", status=SHELL)
        guard = self.guards.pop("t2")
        pool = ThreadPoolExecutor(1)
        self.addCleanup(pool.shutdown)
        self.addCleanup(guard.close)

        # Old receivers hold the guard until the token changes.
        def wait():
            while not guard.closed and read(self.lease).get("token") == "fake":
                time.sleep(.05)
            guard.close()
        return pool.submit(wait)

    def age(self):
        self.project()
        data = read(self.observed)
        data["old_wait"]["since"] = portfolio.stamp(time.time()-121)
        put(self.observed, data)

    def wake(self, **kw):
        return self.invoke("wake", "a", "--turn", str(self.term("t2")["turn"]), **kw)

    def test_replace_and_receive(self):
        key = self.accepted()
        self.old_waiter()
        correction = self.correct(key)
        self.assertTrue(correction["wait_outdated"])
        self.assertFalse(self.project()["wake_allowed"])
        self.age()
        # A pre-update supervisor resets the idle signature on every poll.
        put(self.observed, dict(read(self.observed), signature=None, idle_at=None))
        self.assertTrue(self.project()["wake_allowed"])
        sent = self.calls("hc", "send") + self.calls("hc", "keys")
        self.assertEqual(self.wake()["result"], "replaced")
        self.assertEqual(self.calls("hc", "send") + self.calls("hc", "keys"), sent)
        self.edit("t2", status=dict(app="claude-code", state="working"), turn=self.term("t2")["turn"]+1)
        self.assertEqual(self.receive()["correction_id"], correction["correction_id"])
        self.assertIsNone(read(self.observed).get("sent"))

    def test_note_keeps_execution(self):
        key = self.accepted()
        q = self.mgr("ask", key, "--title", "確認", "--scene", "must_stop", "--target", "change",
                     "--account", "例", "--file", self.file)["question_id"]
        put(self.file, dict(text="yes", quote="original"))
        self.answer(q, "user")
        receipt = self.mgr("receive", q)
        questions = self.mgr("show", key)["questions"]
        self.mgr("update", key, "--state", "accepted", "--note", "remainder")
        self.old_waiter()
        self.age()
        self.assertEqual(self.wake()["result"], "replaced")
        self.assertEqual(self.mgr("show", key)["questions"], questions)
        self.assertEqual(self.mgr("receive", q), receipt)
        self.plain("t3", labels=self.term("t2")["labels"])
        put(self.record, dict(manager_ref="t3@3"))
        row = self.mgr("list", me="t3")["directives"][0]
        self.assertTrue(row["carry_over"])
        self.assertEqual(row["note"], "remainder")
        self.mgr("withdraw", q, "--answered", "--reason", "changed", me="t3")

    def test_guards(self):
        self.accepted()
        waiter = self.old_waiter()
        self.age()
        self.assertTrue(self.project()["wake_allowed"])
        labels = dict(self.term("t2")["labels"], **{"mgr.kind": "persona"})
        self.plain("t3")
        self.edit("t3", labels=labels, status=dict(app="claude-code", state="working"))
        self.assertFalse(self.project()["wake_allowed"])
        self.assertEqual(self.wake(rc=1)["cause"], "not_lapsed")
        self.edit("t3", status=dict(app="claude-code", state="blocked"))
        self.assertFalse(self.project()["wake_allowed"])
        self.edit("t3", status=dict(app="claude-code", state="done"))
        self.assertTrue(self.project()["wake_allowed"])
        for status in (dict(app="claude-code", state="blocked"), dict(app="claude-code", state="working", msg="Thinking"),
                       dict(app="claude-code", state="working")):
            self.edit("t2", status=status)
            self.assertFalse(self.project()["wake_allowed"], status)
        self.edit("t2", status=SHELL)
        self.assertFalse(self.project()["wake_allowed"])   # the clock restarted
        self.age()
        self.edit("t2", turn=self.term("t2")["turn"]+1)     # someone used the tab
        self.assertFalse(self.project()["wake_allowed"])
        self.age()
        self.invoke("pause")
        self.assertEqual(self.wake(rc=1)["cause"], "paused")
        self.invoke("resume")
        self.assertFalse(waiter.done())
        self.assertEqual(self.wake()["result"], "replaced")

    def test_answers_and_current(self):
        key = self.accepted()
        self.old_waiter(answers=True)
        self.age()
        self.assertFalse(self.project()["wake_allowed"])
        self.correct(key)
        self.assertTrue(self.project()["wake_allowed"])
        portfolio.write(self.lease, dict(read(self.lease), code=terms.CODE))
        self.assertFalse(self.project()["wake_allowed"])
        self.assertIsNone(read(self.observed)["old_wait"])
        self.assertEqual(self.wake(rc=1)["cause"], "not_lapsed")
        self.assertEqual(read(self.lease)["token"], "fake")


class TestObservation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = patch.object(terms, "STATE", Path(tmp.name))
        state.start()
        self.addCleanup(state.stop)
        self.space = SimpleNamespace(sid="sample")
        self.manager = dict(address="t1", created_ms=1, turn=1, status=SHELL, labels={"mgr.kind": "manager"})
        self.item = dict(id="a", state="received", questions=[], task="one", history=[])
        self.members = [self.manager]

    def observe(self, second):
        with patch.object(portfolio.time, "time", return_value=second):
            return terms.Observation(self.space, [self.item], 1, (self.manager, False, self.members))

    def test_one_alert_in_either_order(self):
        self.observe(0)
        self.observe(60)
        self.assertEqual(self.observe(120).supervisor_event("p", consume=True)["kind"], "unasked")
        self.assertIsNone(self.observe(360).supervisor_event("p", consume=True))
        self.item["history"].append({})
        self.observe(400)
        self.assertEqual(self.observe(760).supervisor_event("p", consume=True)["kind"], "stalled")
        self.observe(820)
        self.assertIsNone(self.observe(880).supervisor_event("p", consume=True))

    def test_new_reply_after_stalled(self):
        for mode in ("new_turn", "long_turn", "resume"):
            with self.subTest(mode=mode):
                self.item["history"].append({})
                self.manager["status"] = dict(state="working") if mode == "long_turn" else SHELL
                self.observe(0)
                self.assertEqual(self.observe(360).supervisor_event("p", consume=True)["kind"], "stalled")
                if mode == "new_turn":
                    self.manager["turn"] += 1
                elif mode == "resume":
                    self.manager["status"] = dict(state="working")
                    self.observe(370)
                self.manager["status"] = SHELL
                self.observe(380)
                self.observe(440)
                for second, consume in ((500, False), (520, True)):
                    obs = self.observe(second)
                    self.assertEqual(obs.supervisor_event("p", consume=consume)["kind"], "unasked")
                    self.assertEqual(obs.stalled()["since"], portfolio.stamp(0))
                self.assertIsNone(self.observe(540).supervisor_event("p", consume=True))

    def test_stop_boundaries(self):
        worker = dict(self.manager, address="t2", labels={"mgr.kind": "persona"}, status=dict(state="done"))
        self.members.append(worker)
        for stalled_first, manager, persona, progress in product((False, True), repeat=4):
            with self.subTest(stalled_first=stalled_first, manager=manager, persona=persona, progress=progress):
                self.item["history"].append({})
                self.observe(0)
                if stalled_first:
                    first = self.observe(360)
                else:
                    self.observe(60)
                    first = self.observe(120)
                event = first.supervisor_event("p", consume=True)
                self.assertEqual(event["kind"], "stalled" if stalled_first else "unasked")
                self.manager["turn"] += int(manager)
                worker["turn"] += int(persona)
                if progress:
                    self.item["history"].append({})
                self.observe(400)
                self.observe(460)
                obs = self.observe(520)
                event = obs.supervisor_event("p", consume=True)
                # A manager turn alone does not reissue an already delivered unasked.
                if persona or progress or (manager and stalled_first):
                    self.assertEqual(event["kind"], "unasked")
                else:
                    self.assertIsNone(event)
                self.assertEqual(obs.data["stall"]["since"], portfolio.stamp(400 if persona or progress else 0))
                self.assertIsNone(self.observe(760).supervisor_event("p", consume=True))

    def test_unasked_before_upgrade(self):
        for second in (0, 60, 120):
            obs = self.observe(second)
        with patch.object(portfolio.time, "time", return_value=120):
            self.assertEqual(obs.unasked.supervisor_event("p", consume=True)["kind"], "unasked")
        obs.data.pop("stall")
        put(obs.path, obs.data)
        self.observe(140)
        self.assertIsNone(self.observe(500).supervisor_event("p", consume=True))
        self.item["history"].append({})
        self.observe(520)
        self.assertEqual(self.observe(880).supervisor_event("p", consume=True)["kind"], "stalled")

    def test_same_task_and_active_worker(self):
        other = dict(self.item, id="b", state="pr", questions=[dict(answer=None, scene="merge_approval")])
        items = [self.item, other]
        self.assertEqual(terms.idle_candidates(items), [])
        other["task"] = "two"
        self.assertEqual(terms.idle_candidates(items), [self.item])
        worker = dict(self.manager, address="t2", labels={"mgr.kind": "persona"})
        self.members.append(worker)
        self.observe(0)
        self.assertEqual(self.observe(360).stalled()["ids"], ["a"])
        worker["status"] = dict(state="working")
        self.assertIsNone(self.observe(361).stalled())

    @patch.object(terms, "waiter_alive", return_value=True)
    def test_recheck_and_timeout(self, alive):
        path = terms.receiver(self.space)
        lease = dict(ref="t1@1", token="old", at=portfolio.stamp(0))
        put(path, lease)
        self.observe(0)
        obs = self.observe(120)
        with patch.object(terms, "terminal_state", return_value=(self.manager, False, self.members)), \
                patch.object(terms, "PAUSE", path.parent / "paused"):
            put(path, dict(lease, code=terms.CODE))
            with self.assertRaises(terms.hc.Failure) as failure:
                obs.wake(1)
            self.assertEqual(failure.exception.data["cause"], "changed")
            self.assertEqual(read(path)["token"], "old")
            put(path, lease)
            confirm = obs.wake(1)
            with patch.object(time, "monotonic", side_effect=[0, 46]), self.assertRaises(terms.hc.Failure) as failure:
                confirm()
            self.assertEqual(failure.exception.data["cause"], "wake_failed")
            self.assertIsNone(read(path)["token"])
            retry = self.observe(166)
            self.assertFalse(retry.can_wake)
            self.assertTrue(retry.wake_failed)
