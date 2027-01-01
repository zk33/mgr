"""Read-only inbox and phone admission, without a Tailscale listener."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_mgr_sup import sup

web = sup.web


class TestWeb(unittest.TestCase):
    def test_read_only(self):
        question = dict(scene="other", at="1", answer=None, body="<script>\n1. one\n2. two",
                        web_note="補足", options={"a": "yes", "b": "no"})
        item = dict(state="question", project="example", questions=[question])
        portfolio = SimpleNamespace(closing=set(), policy={"supervisor_answers": []})
        with patch.object(web.directives, "records", return_value=[item]), \
                patch.object(web.directives, "save") as save:
            inbox = web.directives.Inbox(portfolio, read_only=True)
            status, html = web.render(inbox.user_questions(), "1", True)
            save.assert_not_called()
        self.assertEqual(status, 200)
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
