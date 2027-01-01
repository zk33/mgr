"""Inbox, delayed answers and phone admission, without a Tailscale listener."""
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_mgr_sup import sup

web = sup.web
messages = web.messages


class TestWeb(unittest.TestCase):
    def test_prompt_detail(self):
        q = dict(scene="cli_prompt", body="理由", prompt=dict(text="<script>"), options={"a": "この1回だけ許可する"})
        html = web.detail(q)
        for value in ("確認画面の文", "&lt;script&gt;", "この1回だけ許可する", "統括役のタブで答える"):
            self.assertIn(value, html)
        self.assertNotIn("<input", html)
        self.assertIn("やり方の変更", web.detail(dict(q, options={})))

    def test_read_only(self):
        question = dict(scene="other", at="1", answer=None, body="<script>\n1. one\n2. two",
                        web_note="補足", rev=2, account="<例>", options={"a": "yes", "b": "no"})
        item = dict(state="question", project="example", questions=[question])
        portfolio = SimpleNamespace(closing=set(), policy={"supervisor_answers": []})
        with TemporaryDirectory() as tmp, patch.object(sup.directives, "WEB", Path(tmp)), \
                patch.object(sup.directives, "records", return_value=[item]), \
                patch.object(sup.directives, "save") as save:
            inbox = sup.directives.Inbox(portfolio, read_only=True)
            status, html = web.render(inbox.user_questions(), "1", True)
            save.assert_not_called()
        self.assertEqual(status, 200)
        self.assertIn("実行するアカウント　&lt;例&gt;", html)
        self.assertIn("第2版", html)
        self.assertIn("補足</p><details><summary>元の質問", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('<li value="2">two</li></ol>', html)
        self.assertIn("統括役のタブで答える", html)
        self.assertNotIn("<form", html)

    def test_steps(self):
        html = web.markup("2. 実行\n   ```sh\n   echo `date`\n     - x\n   ```\n3. 次へ")
        self.assertIn('<pre><code>echo `date`\n  - x</code></pre><button', html)
        self.assertIn('<li value="3">次へ</li>', html)
        url = "https://example.com/done"
        link = f'<a href="{url}">{url}</a>'
        self.assertEqual(web.inline(f"（{url}）{url}を開くと"), f"（{link}）{link}を開くと")

    def test_url_punctuation(self):
        url = "https://example.com/settings"
        link = f'<a href="{url}">{url}</a>'
        self.assertEqual(web.inline(f"設定画面({url})を開く"), f"設定画面({link})を開く")
        for suffix in (".", ",", ").", ".,)"):
            self.assertEqual(web.inline(url + suffix), link + suffix)
        path = url + "/a(b)/c.d,e?q=(x)"
        self.assertEqual(web.inline(f"({path})."), f'(<a href="{path}">{path}</a>).')
        self.assertEqual(web.inline(f"[設定]({url}.,)"), f'<a href="{url}.,">設定</a>')

    def test_due(self):
        q = dict(scene="other", body="手順", due="2025-12-31T16:30:00+00:00")
        self.assertIn("2026年01月01日 01:30:00（日本時間）", web.detail(q))
        self.assertEqual(q["due"], "2025-12-31T16:30:00+00:00")

    def test_phone(self):
        me = dict(TailscaleIPs=["100.64.0.1"], DNSName="host.example.", Tags=["tag:host"])
        status = dict(BackendState="Running", Self=me, Peer={"a": dict(UserID=1)},
                      User={"1": dict(LoginName="a")})
        with patch.object(web, "tailscale", return_value=status):
            self.assertEqual(web.phone(), ("100.64.0.1", "host.example", 1))
            status["Peer"]["b"] = dict(UserID=2)
            self.assertIsNone(web.phone())
        server = SimpleNamespace(host="host.example:5000", owner=1, server_address=("100.64.0.1", 5000))
        peer = dict(Node=dict(User=1), UserProfile=dict(ID=1, LoginName="a"))
        with patch.object(web, "tailscale", return_value=peer):
            self.assertTrue(web.allowed(server, "100.64.0.2", [server.host], ["http://" + server.host]))
            self.assertFalse(web.allowed(server, "100.64.0.1", [server.host], None))
            self.assertFalse(web.allowed(server, "100.64.0.2", ["other"], None))
            self.assertFalse(web.allowed(server, "100.64.0.2", [server.host], ["http://other"]))
            peer["Node"]["User"] = 2
            self.assertFalse(web.allowed(server, "100.64.0.2", [server.host], None))


class TestMessages(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.q = dict(id="q", number=1, scene="must_stop", title="確認", options=dict(a="はい", b="いいえ"),
                      body="質問", answer=None, answerer="user", target="対象")
        self.d = dict(id="d", state="question", project="example", questions=[self.q], history=[dict(at="0")])
        for module, name, value in (
            (messages, "FILES", Path(tmp.name)), (messages, "state_lock", sup.nullcontext),
            (messages, "schedule", Mock()), (messages, "find", lambda n: (self.d, self.q)),
            (sup.directives, "records", lambda: [self.d]), (sup.directives, "save", lambda d: None)
        ):
            change = patch.object(module, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.data = dict(action="answer", choice="a", text="", id="first", revision=messages.revision(self.d, self.q))

    def test_delivery(self):
        messages.submit(1, self.data)
        messages.submit(1, self.data)
        messages.schedule.assert_called_once_with(1, "first")
        q = dict(self.q, thread=messages.load(messages.path(1)), revision=self.data["revision"], done=False)
        self.assertIn('id="undo" disabled', web.detail(q))
        messages.resume()
        self.assertEqual(messages.schedule.call_count, 2)
        messages.submit(1, dict(action="undo", id="first"))
        messages.submit(1, dict(self.data, id="second"))
        messages.deliver(1, "first")
        self.assertIsNone(self.q["answer"])
        messages.deliver(1, "second")
        answer = self.q["answer"]
        self.assertEqual((answer["via"], answer["by"], answer["quote"]), ("web", "user", "はい"))
        with patch.object(web.terminals, "live", return_value={"name": "担当者"}):
            q = dict(self.q, receiver="ref", done=True, revision=self.data["revision"])
            self.assertIn("担当のタブ　担当者", web.detail(q))
        with self.assertRaises(sup.hc.Failure):
            messages.submit(1, dict(action="undo", id="second"))

    def test_replace(self):
        messages.submit(1, self.data)
        self.q.update(rev=2)
        messages.deliver(1, "first")
        self.assertEqual(messages.load(messages.path(1))["failure"], "changed")
        with self.assertRaises(sup.hc.Failure) as error:
            messages.submit(1, dict(self.data, id="stale"))
        self.assertEqual(error.exception.data["cause"], "changed")
        self.assertIsNone(self.q["answer"])
        messages.submit(1, dict(self.data, id="new", revision=messages.revision(self.d, self.q)))
        messages.deliver(1, "new")
        self.assertEqual(self.q["answer"]["web_id"], "new")

    def test_changes(self):
        messages.submit(1, self.data)
        self.q.update(web_note="変更")
        messages.deliver(1, "first")
        self.assertIsNone(self.q["answer"])
        self.assertEqual(messages.load(messages.path(1))["restored"], self.data)
        with self.assertRaises(sup.hc.Failure):
            messages.submit(1, dict(self.data, id="next"))

    def prepare_merge(self):
        self.d.update(state="pr", root="root", pr="url", sha="a"*40)
        self.q.update(scene="merge_approval", target="url " + self.d["sha"])
        self.data.update(revision=messages.revision(self.d, self.q))
    def test_merge(self):
        self.prepare_merge()
        for extra in (dict(text="条件"), dict(comment="条件"), dict(choice=None)):
            with self.assertRaises(sup.hc.Failure):
                messages.submit(1, dict(self.data, **extra))
        messages.submit(1, self.data)
        with patch.object(sup.directives, "query_pr", return_value=("sha_changed", None)):
            messages.deliver(1, "first")
        self.assertIsNone(self.q["answer"])
        self.assertEqual(self.q["reason"], "sha_changed")
        q = dict(self.q, thread=messages.load(messages.path(1)), revision=self.data["revision"], done=True)
        self.assertIn("PR の版が変わりました", web.detail(q))

    def correct(self, item):
        sup.directives.correct(item, None, dict(text="中止", quote="実行しないで"))
        correction = item["corrections"][-1]
        sup.directives.receive_correction(item, correction, "manager")
        return correction

    def assert_restored(self):
        self.assertIsNone(self.q["answer"])
        self.assertIn(self.q, sup.directives.pending(self.d))
        record = messages.load(messages.path(1))
        self.assertNotIn("pending", record)
        self.assertEqual(record["failure"], "changed")
        self.assertEqual(record["restored"], self.data)
        self.assertEqual(record["messages"], [])
        question = dict(self.q, thread=record, revision=messages.revision(self.d, self.q), done=False)
        self.assertIn("内容か対象が変わったか、依頼に訂正が届きました", web.detail(question))

    def test_correction_before_merge_delivery(self):
        self.prepare_merge()
        messages.submit(1, self.data)
        correction = self.correct(self.d)
        with patch.object(sup.directives, "query_pr", return_value=("open", None)):
            messages.deliver(1, "first")
            self.assert_restored()
            with self.assertRaises(sup.hc.Failure) as error:
                messages.submit(1, dict(self.data, id="second"))
            self.assertEqual(error.exception.data["cause"], "changed")
            messages.submit(1, self.data)
            self.assert_restored()
            messages.submit(1, dict(self.data, id="second", revision=messages.revision(self.d, self.q)))
            messages.deliver(1, "second")
        answer = self.q["answer"]
        self.assertEqual((answer["by"], answer["via"], answer["choice"]), ("user", "web", "a"))
        self.assertGreater(answer["at"], correction["at"])

    def test_combined_approval(self):
        self.prepare_merge()
        phases = {"web": ("before", "submitted", "undo", "answered", "received"),
                  "supervisor": ("before", "answered", "received"), "manager": ("before", "received")}
        number = 0
        for via, steps in phases.items():
            for side in ("owner", "peer"):
                for phase in steps:
                    number += 1
                    with self.subTest(via=via, side=side, phase=phase):
                        self.check_combined_approval(number, via, side, phase)

    def check_combined_approval(self, number, via, side, phase):
        directives = sup.directives
        portfolio = SimpleNamespace(closing={}, policy={"supervisor_answers": []})
        q = dict(self.q, number=number)
        owner = dict(self.d, task="shared", questions=[q])
        peer = dict(owner, id="peer", state="accepted", questions=[])
        items = [owner, peer]
        q["merge_group"] = directives.merge_group(owner, items, registering=True)
        data = dict(self.data, revision=messages.revision(owner, q))

        def view():
            return directives.Inbox(portfolio, read_only=True).items

        def find(n):
            d = view()[0]
            return d, d["questions"][0]

        with patch.object(directives, "records", return_value=items), \
                patch.object(directives, "WEB", messages.FILES), \
                patch.object(directives, "query_pr", return_value=("open", None)), \
                patch.object(messages, "find", find):
            if phase != "before":
                if via == "web":
                    messages.submit(number, data)
                    if phase not in ("submitted", "undo"):
                        messages.deliver(number, data["id"])
                else:
                    file = messages.FILES / "reply"
                    file.write_text(json.dumps(dict(choice="a", quote=f"{number} a")))
                    args = SimpleNamespace(by="user", file=file,
                                           pr_checks=directives.answer_checks(str(number)))
                    directives.answer(owner, q, args, {}, "manager" if via == "manager" else None)
                if phase == "received" and via != "manager":
                    directives.receive(owner, q, "manager")
            self.correct(owner if side == "owner" else peer)
            if phase == "undo":
                messages.submit(number, dict(action="undo", id=data["id"]))
            if phase in ("submitted", "undo"):
                messages.deliver(number, data["id"])
                self.assertEqual(messages.load(messages.path(number))["restored"], data)
            if phase == "before" and via == "web":
                with self.assertRaises(sup.hc.Failure):
                    messages.submit(number, data)
            self.assertEqual(view()[0]["questions"][0]["reason"], "group_changed")
            self.assertFalse(directives.pending(owner))
            self.assertFalse(directives.outstanding(items))
            self.assertFalse(directives.carry_over(owner, "successor"))
            with self.assertRaises(sup.hc.Failure) as error:
                directives.question(view(), str(number), answered=bool(q["answer"]))
            self.assertEqual(error.exception.data["cause"], "closed")
            if phase in ("answered", "received"):
                self.assertEqual(q["answer"]["via"], via)
            else:
                self.assertIsNone(q["answer"])

    def test_combined_changes(self):
        self.prepare_merge()
        d = sup.directives
        self.d["task"] = "shared"
        peer = dict(self.d, id="peer", state="accepted", questions=[])
        items = [self.d, peer]
        group = d.merge_group(self.d, items, registering=True)
        self.q["merge_group"] = group
        for change in (dict(state="failed"), dict(task="different"), dict(root="other")):
            self.assertNotEqual(group, d.merge_group(self.d, [self.d, dict(peer, **change)]))
        for extra in (dict(task="different"), dict(kind="direct"), dict(root="other")):
            unrelated = dict(peer, id="other", **extra)
            self.correct(unrelated)
            self.assertEqual(group, d.merge_group(self.d, items + [unrelated]))
        peer["state"] = "question"
        with self.assertRaises(sup.hc.Failure) as error:
            d.merge_group(self.d, items, registering=True)
        self.assertEqual(error.exception.data["cause"], "group_not_ready")
        peer["state"] = "accepted"
        d.correct(peer, None, dict(text="修正", quote="直して"))
        with self.assertRaises(sup.hc.Failure) as error:
            d.merge_group(self.d, items, registering=True)
        self.assertEqual(error.exception.data["cause"], "corrections_waiting")
        self.q["answer"] = dict(choice="c")
        d.check_merge_group(self.d, items, True)
        self.assertTrue(d.waiting(self.q))
        self.q["answer"] = dict(choice="a")
        d.check_merge_group(self.d, items, True)
        self.assertFalse(d.waiting(self.q))

    def test_correction_restores_comment(self):
        self.q.update(scene="other")
        self.data.update(revision=messages.revision(self.d, self.q), text="本文\n補足",
                         comment="  添付\nコメント  ", comment_id="note")
        messages.submit(1, self.data)
        self.correct(self.d)
        messages.deliver(1, "first")
        self.assert_restored()

    def test_correction_restores_work(self):
        self.q.update(options={})
        self.data.update(revision=messages.revision(self.d, self.q), choice=None, text="済み\n詳細")
        messages.submit(1, self.data)
        self.correct(self.d)
        messages.deliver(1, "first")
        self.assert_restored()

    def test_correction_other_directive(self):
        messages.submit(1, self.data)
        self.correct(dict(id="other", state="accepted"))
        messages.deliver(1, "first")
        self.assertEqual(self.q["answer"]["web_id"], "first")

    def test_correction_before_restart(self):
        messages.submit(1, self.data)
        self.correct(self.d)
        messages.schedule.reset_mock()
        messages.resume()
        messages.schedule.assert_called_once_with(1, "first")
        messages.deliver(1, "first")
        self.assert_restored()

    def test_correction_during_pr_query(self):
        self.prepare_merge()
        messages.submit(1, self.data)
        def query(item):
            self.correct(item)
            return "open", None
        with patch.object(sup.directives, "query_pr", query):
            messages.deliver(1, "first")
        self.assert_restored()

    def test_correction_after_delivery(self):
        self.prepare_merge()
        messages.submit(1, self.data)
        with patch.object(sup.directives, "query_pr", return_value=("open", None)):
            messages.deliver(1, "first")
        correction = self.correct(self.d)
        self.assertEqual(self.q["answer"]["choice"], "a")
        self.assertLess(self.q["answer"]["at"], correction["at"])

    def test_revision_without_corrections(self):
        original = "0df392fae2b1edbd1b4ad8475bd69390aef11f801bcb4ca06855cc91a0e8278e"
        self.assertEqual(messages.revision(self.d, self.q), original)
        self.d["corrections"] = []
        self.assertEqual(messages.revision(self.d, self.q), original)

    def test_undo_after_correction(self):
        messages.submit(1, self.data)
        self.correct(self.d)
        messages.submit(1, dict(action="undo", id="first"))
        messages.deliver(1, "first")
        record = messages.load(messages.path(1))
        self.assertEqual(record["restored"], self.data)
        self.assertNotIn("pending", record)
        self.assertNotIn("failure", record)
        self.assertIsNone(self.q["answer"])

    def test_comment(self):
        comment = dict(action="comment", text="許可", id="comment", revision=self.data["revision"])
        messages.submit(1, comment)
        messages.submit(1, comment)
        self.assertEqual(messages.waiting(), [1])
        self.assertEqual(len(list(messages.alerts(consume=True))), 1)
        self.assertFalse(list(messages.alerts(consume=True)))
        self.assertEqual(messages.waiting(), [1])
        messages.command(SimpleNamespace(action=None, number=None, file=None))
        reply = messages.FILES / "reply"
        reply.write_text("返事")
        messages.command(SimpleNamespace(action="reply", number=1, rev=1, file=reply))
        self.assertFalse(messages.waiting())
        self.assertEqual(messages.load(messages.path(1))["unread"], 2)
        self.assertIsNone(self.q["answer"])

    def test_replace_before_reply(self):
        messages.submit(1, dict(action="comment", text="質問", id="comment", revision=self.data["revision"]))
        messages.command(sup.arguments(["web"], False))
        self.q.update(rev=2)
        reply = messages.FILES / "reply"
        reply.write_text("返事")
        args = ["web", "reply", "1", "--file", str(reply)]
        with self.assertRaises(sup.hc.Failure) as error:
            messages.command(sup.arguments(args, False))
        self.assertEqual(error.exception.data["cause"], "question_changed")
        self.assertEqual(messages.waiting(), [1])
        messages.command(sup.arguments([*args, "--rev", "2"], False))
        self.assertFalse(messages.waiting())

    def test_followup_during_reply(self):
        self.q["scene"] = "other"
        revision = messages.revision(self.d, self.q)
        read = SimpleNamespace(action=None, number=None, file=None)
        reply = SimpleNamespace(action="reply", number=1, rev=1, file=messages.FILES / "reply")
        reply.file.write_text("返事")
        messages.submit(1, dict(action="comment", text="最初", id="start", revision=revision))
        for attached in (False, True):
            messages.command(read)
            list(messages.alerts(consume=True))
            if attached:
                messages.submit(1, dict(self.data, revision=revision, comment="添付", comment_id="attached"))
                messages.deliver(1, "first")
            else:
                messages.submit(1, dict(action="comment", text="追伸", id="extra", revision=revision))
            messages.command(reply)
            self.assertEqual(messages.waiting(), [1])
            self.assertEqual(len(list(messages.alerts(consume=True))), 1)
            self.assertFalse(list(messages.alerts(consume=True)))
            thread, = messages.command(read)
            self.assertEqual(thread["messages"][-1]["through"], len(thread["messages"]) - 2)
        messages.command(reply)
        self.assertFalse(messages.waiting())

    def test_comment_retry_with_answer(self):
        self.q["scene"] = "other"
        revision = messages.revision(self.d, self.q)
        comment = dict(action="comment", id="note", text="補足", revision=revision)
        answer = dict(self.data, revision=revision, comment="補足", comment_id="note")
        messages.submit(1, comment)
        with self.assertRaises(sup.hc.Failure):
            messages.submit(1, answer)
        answer["comment_id"] = comment["id"] = "next"
        messages.submit(1, answer)
        with self.assertRaises(sup.hc.Failure):
            messages.submit(1, comment)
        messages.deliver(1, answer["id"])
        messages.submit(1, comment)
        self.assertEqual(len(messages.load(messages.path(1))["messages"]), 2)

    def test_unsupported(self):
        for change in (dict(github_only=True), dict(title=""), dict(scene="cli_prompt")):
            q = dict(self.q, **change)
            with patch.object(messages, "find", return_value=(self.d, q)):
                with self.assertRaises(sup.hc.Failure):
                    messages.submit(1, dict(self.data, revision=messages.revision(self.d, q)))
        self.assertFalse(messages.path(1).exists())

    def test_work_and_competing_answer(self):
        self.q["options"] = {}
        data = dict(self.data, choice=None, text="作業しました", revision=messages.revision(self.d, self.q))
        messages.submit(1, data)
        self.q["answer"] = dict(by="user", via="manager")
        messages.deliver(1, data["id"])
        self.assertEqual(self.q["answer"]["via"], "manager")
        self.assertEqual(messages.load(messages.path(1))["restored"]["text"], data["text"])
        self.q["answer"] = None
        messages.submit(1, dict(data, id="again"))
        messages.deliver(1, "again")
        self.assertEqual(self.q["answer"]["text"], "確認済\n作業しました")

    def test_post_admission(self):
        from email.message import Message
        server = SimpleNamespace(host="example:59572", owner=1, server_address=("100.64.0.1", 59572))
        handler = SimpleNamespace(server=server, headers=Message(), client_address=("100.64.0.2", 1),
                                  path="/i/1", reply=Mock())
        handler.headers["Host"] = server.host
        with patch.object(web, "tailscale", side_effect=OSError):
            web.Handler.do_POST(handler)
            handler.reply.assert_called_with(403)
            handler.headers["Origin"] = "http://" + server.host
            web.Handler.do_POST(handler)
            handler.reply.assert_called_with(403)
        raw = json.dumps(self.data).encode()
        handler.headers["Content-Type"] = "application/json"
        handler.headers["Content-Length"] = str(len(raw))
        handler.rfile = BytesIO(raw)
        peer = dict(Node=dict(User=1), UserProfile=dict(ID=1, LoginName="a"))
        with patch.object(web, "tailscale", return_value=peer), patch.object(web, "state_lock", sup.nullcontext):
            web.Handler.do_POST(handler)
            handler.reply.assert_called_with(200, b"saved")
        self.assertIsNone(self.q["answer"])
        self.assertEqual(messages.load(messages.path(1))["pending"], self.data)

    def test_local_post(self):
        from email.message import Message
        host = "localhost:59571"
        origin = "http://" + host
        server = SimpleNamespace(host=host, owner=None)
        raw = json.dumps(self.data).encode()
        for name, source, code in ((host, None, 403), (host, "http://other", 403),
                                   (None, origin, 403), ("other", origin, 403), (host, origin, 200)):
            with self.subTest(host=name, origin=source), patch.object(web, "state_lock", sup.nullcontext):
                headers = Message()
                if name:
                    headers["Host"] = name
                if source:
                    headers["Origin"] = source
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(raw))
                reply = Mock()
                web.Handler.do_POST(SimpleNamespace(server=server, client_address=("127.0.0.1", 1),
                                                    headers=headers, path="/i/1", rfile=BytesIO(raw), reply=reply))
                self.assertEqual(reply.call_args.args[0], code)
                self.assertEqual(messages.path(1).exists(), code == 200)
        self.assertEqual(messages.load(messages.path(1))["pending"], self.data)
        self.assertFalse(web.allowed(server, "100.64.0.2", [host], [origin]))


class TestDaily(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for module, name, value in (
            (messages, "FILES", root / "web"), (sup.directives, "WEB", root / "web"),
            (sup.directives, "DECISIONS", root / "decisions.json"), (sup.directives, "records", lambda: [])
        ):
            change = patch.object(module, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.inbox = sup.directives.Inbox(None)
        self.body = "## 決めたこと\n方針\n## 終わったこと\n作業\n## 次にやること\n次の作業"
        self.note = dict(project="example", what="判断", why="理由", impact="影響", revert="戻し方")

    def test_publish(self):
        self.assertNotIn("batch", sup.directives.show_report([], 24))
        with self.assertRaises(sup.hc.Failure):
            messages.publish(self.inbox, 24, 1, self.body)
        self.assertFalse(list(messages.records()))
        sup.directives.report([], 24, note=self.note)
        with self.assertRaises(sup.hc.Failure):
            messages.publish(self.inbox, 24, 1, self.body)
        batch = sup.directives.show_report([], 24)["batch"]
        sup.directives.report([], 24, note=self.note)
        for body in (" ", "あ"*1001):
            with self.assertRaises(sup.hc.Failure):
                messages.publish(self.inbox, 24, batch, body)
        with patch.object(messages, "write", side_effect=OSError), self.assertRaises(OSError):
            messages.publish(self.inbox, 24, batch, self.body)
        self.assertEqual(sup.directives.report([], 24)["pending"], 2)
        with patch.object(sup.directives, "write", side_effect=OSError), self.assertRaises(OSError):
            messages.publish(self.inbox, 24, batch, self.body)
        inbox = sup.directives.Inbox(None)
        self.assertEqual(inbox.next_number, 2)
        result = messages.publish(inbox, 24, batch, self.body)
        self.assertEqual((result["number"], result["pending"]), (1, 1))
        self.assertEqual(len(list(messages.records())), 1)
        self.assertEqual(result["decisions"][0]["id"], "note/1")

    def test_reread_after_interrupted_publish(self):
        sup.directives.report([], 24, note=dict(self.note, what="A"))
        first = sup.directives.show_report([], 24)["batch"]
        with patch.object(sup.directives, "write", side_effect=OSError), self.assertRaises(OSError):
            messages.publish(self.inbox, 24, first, "A")
        with self.assertRaises(sup.hc.Failure):
            messages.publish(self.inbox, 24, first, "別の文")
        # A manager can add B before any supervisor command runs recovery.
        inbox = sup.directives.Inbox(None)
        inbox.items.append(dict(id="entry", decisions=[dict(self.note, what="B")]))
        summary = sup.directives.show_report(inbox.items, 24)
        self.assertEqual([d["what"] for d in summary["decisions"]], ["B"])
        self.assertNotEqual(first, summary["batch"])
        with self.assertRaises(sup.hc.Failure):
            messages.publish(inbox, 24, first, "A")
        self.assertEqual(sup.directives.report(inbox.items, 24)["pending"], 1)
        self.assertTrue(messages.publish(inbox, 24, summary["batch"], "B")["created"])
        self.assertFalse(sup.directives.report(inbox.items, 24)["pending"])
        self.assertCountEqual([(r["daily"]["body"], r["decisions"]) for r in messages.records()],
                              [("A", ["note/0"]), ("B", ["entry/0"])])

    def test_daily_file_and_stale_batch(self):
        def report(*args):
            portfolio = SimpleNamespace(policy={"report_hours": 24})
            with patch.object(web.terminals, "authorize"), patch.object(sup, "Portfolio", return_value=portfolio):
                return sup.locked_command(sup.arguments(["report", *args], False))

        sup.directives.report([], 24, note=self.note)
        batch = str(report()["batch"])
        source = messages.FILES.parent / "body"
        source.write_text("記号 `code` $(text)\n本文", encoding="utf-8")
        with self.assertRaises(sup.hc.Failure):
            report("--daily", batch)
        sup.directives.report([], 24, note=self.note)
        current = str(report()["batch"])
        with self.assertRaises(sup.hc.Failure):
            report("--daily", batch, "--file", str(source))
        self.assertEqual(report()["pending"], 2)
        self.assertFalse(list(messages.records()))
        result = report("--daily", current, "--file", str(source))
        self.assertEqual(result["pending"], 0)
        self.assertEqual(messages.load(messages.path(1))["daily"]["body"], source.read_text(encoding="utf-8"))

    def test_check_and_reply(self):
        sup.directives.report([], 24, note=self.note)
        batch = sup.directives.show_report([], 24)["batch"]
        messages.publish(self.inbox, 24, batch, self.body)
        def page():
            rows = web.listing(self.inbox, "1")
            return web.render(rows, "1", False)[1]
        self.assertIn("日報を読む", page())
        self.assertIn('id="check"', page())
        self.assertNotIn('id="answer"', page())
        rev = messages.revision({}, messages.load(messages.path(1))["daily"])
        with self.assertRaises(sup.hc.Failure):
            messages.submit(1, dict(action="answer", id="bad", revision=rev, choice="a", text=""))
        data = dict(action="check", id="check", revision=rev, comment="質問", comment_id="note")
        messages.submit(1, data)
        messages.submit(1, data)
        self.assertIn("一覧に戻す", page())
        self.assertEqual([e["checked"] for e in messages.alerts(consume=True)], [True])
        self.assertFalse(list(messages.alerts(consume=True)))
        entry, = messages.command(SimpleNamespace(action=None, number=None, file=None))
        self.assertEqual(entry["daily"]["body"], self.body)
        self.assertEqual(len(entry["messages"]), 1)
        reply = messages.FILES / "reply"
        reply.write_text("返事の文")
        messages.command(SimpleNamespace(action="reply", number=1, rev=1, file=reply))
        self.assertIn("返事の文", page())
        messages.submit(1, dict(action="reopen", revision=rev, id="again", base="check"))
        messages.submit(1, data)
        self.assertIn('id="check"', page())
        self.assertFalse(messages.waiting())
        with self.assertRaises(sup.hc.Failure):
            messages.submit(1, dict(data, id="stale"))
        messages.submit(1, dict(action="comment", id="new", revision=rev, text="次の依頼"))
        self.assertIn('id="check"', page())
        self.assertEqual(messages.waiting(), [1])
