"""旧 herdr の起動と環境の選択を、端末に接続せずに確認する。"""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[1]


class Herdr(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = dict(HOME=str(self.home), XDG_STATE_HOME=str(self.home / "state"),
                        PATH=f"{self.bin}:/usr/bin:/bin", PYTHON=sys.executable)
        self.log = self.home / "calls"
        self.fake("git", '''
[ "$PWD" != "$HOME/plain" ] || exit 1
case "$*" in
  *--git-common-dir) echo "$HOME/repo/.git" ;;
  *--show-toplevel) echo "$PWD" ;;
  *) exit 1 ;;
esac
''')
        # pane 一覧の解析以外で Python を起動したら記録する。
        self.fake("python3", '''
if [ "$1" = - ]; then exec "$PYTHON" "$@"; fi
echo unexpected-python >> "$HOME/calls"
exit 1
''')
        self.fake("herdr", r'''
[ "$PWD" = "$MGR_HERDR_LAUNCH_ROOT" ] && [ "$2" = "$MGR_HERDR_LAUNCH_SESSION" ] || exit 1
case "${3:-}" in
  status)
    if [ ! -f "$HOME/running" ]; then
      # server のバックグラウンド起動と再確認の順序は不定。
      if [ ! -f "$HOME/checked" ]; then
        echo "$*" >> "$HOME/calls"
        touch "$HOME/checked"
      fi
      exit 1
    fi
    echo '{"running":true}'
    exit ;;
  server)
    echo "$*" >> "$HOME/calls"
    touch "$HOME/running"
    exit ;;
  pane)
    printf '{"result":{"panes":[{"cwd":"%s","workspace_id":"w1"}]}}\n' "$MATCH" ;;
esac
echo "$*" >> "$HOME/calls"
''')

    def fake(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def test_launch(self):
        common = self.home / "repo/.git"
        common.mkdir(parents=True)
        linked = self.home / "feature"
        digest = hashlib.sha256(f"{common}\0{linked}".encode()).hexdigest()[:10]
        for root, inferred in [(common.parent, "repo"), (linked, "repo-feature-" + digest),
                               (self.home / "plain", "plain")]:
            root.mkdir(exist_ok=True)
            for args, override, session, forwarded in [
                ([], "", inferred, []),
                (["--handoff"], "", inferred, ["--handoff"]),
                (["session", "attach", "other"], "", "other", ["session", "attach", "other"]),
                (["--session", "explicit"], "env", "explicit", []),
                ([], "env", "env", []),
                (["--", "session", "list", "--json"], "", inferred, ["session", "list", "--json"]),
                (["--print"], "", inferred, []),
            ]:
                with self.subTest(root=root, args=args, override=override):
                    self.log.write_text("")
                    env = dict(self.env, MATCH=str(root) if override else "", MGR_HERDR_SESSION=override)
                    result = subprocess.run([TOOLS / "mgr-herdr", *args], env=env, cwd=root,
                                            capture_output=True, text=True, check=True, timeout=8)
                    prefix = f"--session {session}"
                    calls = self.log.read_text().splitlines()
                    if args == ["--print"]:
                        self.assertEqual(calls, [])
                        self.assertIn(f"cd {root}\n", result.stdout)
                        self.assertEqual(result.stdout.splitlines()[-1], "herdr " + prefix)
                        continue
                    expected = []
                    if not forwarded:
                        if not override:
                            expected.extend(["status server --json", "server"])
                        expected.extend(["pane list", "workspace focus w1" if override else
                                         f"workspace create --cwd {root} --label {root.name} --focus"])
                    expected.append(" ".join(forwarded))
                    self.assertEqual(calls, [(prefix + " " + cmd).rstrip() for cmd in expected])
                    self.assertEqual(result.stderr, "")
            (self.home / "running").unlink()
            (self.home / "checked").unlink()

    def test_environment(self):
        manager = TOOLS.parent / "skills/mgr/references/core/manager.md"
        blocks = manager.read_text().split("```sh\n")[1:]
        scripts = [block.split("```")[0] for block in blocks if "HERDR_PANE_ID" in block.split("```")[0]]
        self.assertEqual(len(scripts), 1)
        for name in ("herdr", "hc"):
            self.fake(name, 'echo unexpected-call >> "$HOME/calls"\n')
        pane = {"HERDR_PANE_ID": "w1:p1"}
        terminal = {"HC_TERMINAL_ID": "t1"}
        both = {**pane, **terminal}
        for variables, expected in [
            (pane, "herdr"), (terminal, "hc"), (both, "herdr"), ({}, "outside"),
            (dict(both, HERDR_SOCKET_PATH=str(self.home / "missing")), "outside"),
            (dict(terminal, HC_TERMINAL_SOCKET=str(self.bin / "hc")), "outside"),
        ]:
            with self.subTest(variables=variables):
                output = subprocess.check_output(["/bin/sh", "-c", scripts[0]], cwd=self.home,
                                                 env=dict(self.env, **variables), text=True, timeout=2)
                self.assertEqual(output.strip(), expected)
                self.assertFalse(self.log.exists())
