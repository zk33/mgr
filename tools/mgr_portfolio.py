"""Local approval records and Git snapshots for the supervisor."""
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

import mgr_hc as hc

CONFIG = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "mgr/supervisor.json"
STATE = hc.BASE / "supervisor"
REFS = Path(__file__).resolve().parents[1] / "skills/mgr-supervisor/references"
APPROVALS = STATE / "approvals.json"
MAIN = "refs/remotes/origin/main"
DIRECTIVE_ID = re.compile(r"D-\d{8}-\d{3,}")
ID = re.compile(r"(?!D-\d{8}-\d{3,}$)[a-zA-Z0-9][a-zA-Z0-9_.-]*")
REPO = re.compile(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+")
SCENES = {"spec_choice", "rare_case", "repeated_failure", "pending_issue",
          "llm_unavailable", "pr_closed", "completion", "other"}
FIXED = {"must_stop", "merge_approval", "goal", "cost", "outside", "cli_prompt", "fault"}


def state_lock():
    return hc.file_lock(STATE / "state.lock")


def require(condition, cause="invalid"):
    if not condition:
        raise hc.Failure("rejected", 1, cause=cause)


def stamp(epoch=None):
    return datetime.fromtimestamp(time.time() if epoch is None else epoch, timezone.utc).isoformat()


def age(at):
    return time.time() - datetime.fromisoformat(at).timestamp() if at else float("inf")


def load(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write(path, data):
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    hc.save(path, data)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def text(value):
    return isinstance(value, str) and bool(value.strip())


def parse(raw):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs))
        return result
    try:
        return json.loads(raw, object_pairs_hook=unique)
    except ValueError:
        require(False)


def git(root, *args, optional=False, index=None, errors="strict"):
    prefix = ("env", "GIT_INDEX_FILE=" + str(index)) if index else ()
    p = hc.execute(*prefix, "git", "--no-replace-objects", "-C", root, *args)
    if p.returncode:
        if optional:
            return None
        require(False, "git_failed")
    return p.stdout.decode(errors=errors)


def revision(root, ref):
    return (git(root, "rev-parse", "--verify", ref + "^{commit}", optional=True) or "").strip() or None


def repo_name(url):
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                         r"([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+?)(?:\.git)?/?", url)
    require(match, "invalid_origin")
    return match[1].lower()


def clone(path):
    root = str(Path(path).resolve())
    require(git(root, "rev-parse", "--show-toplevel").rstrip() == root, "invalid_clone")
    url = git(root, "remote", "get-url", "origin").strip()
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    return root, repo_name(url), Path(common).resolve()


def private(repo):
    try:
        p = hc.execute("gh", "repo", "view", "https://github.com/" + repo, "--json", "visibility,nameWithOwner")
    except hc.Failure:
        return None
    if p.returncode:
        return None
    try:
        data = json.loads(p.stdout)
        if data["nameWithOwner"].lower() == repo:
            return {"PRIVATE": True, "PUBLIC": False, "INTERNAL": False}.get(data["visibility"])
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def home_check(config, publishing=False):
    root, repo, common = clone(config["home"])
    require(root == config["home"] and repo == config["repo"], "invalid_origin")
    if publishing:
        require(git(root, "symbolic-ref", "--short", "HEAD").strip() == "main", "invalid_branch")
        destinations = git(root, "remote", "get-url", "--push", "--all", "origin").splitlines()
        require(len(destinations) == 1 and repo_name(destinations[0]) == repo, "invalid_origin")
        require(private(repo) is True, "not_private")
    return common


def init(path):
    root, repo, _ = clone(path)
    config = dict(home=root, repo=repo, roots={})
    home_check(config, True)
    require(revision(root, MAIN), "missing_main")
    with state_lock():
        return register(config)


def register(config):
    root, repo = config["home"], config["repo"]
    old = load(CONFIG, {})
    for name in ("portfolio.json", "README.md"):
        target = Path(root) / name
        require(not target.is_symlink(), "unexpected_file")
        if not target.exists():
            target.write_bytes((REFS / "templates" / name).read_bytes())
    if old.get("home") == root and old.get("repo") == repo:
        config["roots"] = old["roots"]
    else:
        write(APPROVALS, {})
        write(STATE / "fetch/home.json", dict(private=True))
    write(CONFIG, config)
    return config


def link(config, key, path):
    require(ID.fullmatch(key) and key != "home")
    root, repo, common = clone(path)
    approved = load(APPROVALS, {}).get("home", {}).get("projects", {}).get(key)
    require(not approved or approved["repo"].lower() == repo, "invalid_clone")
    require(repo != config["repo"] and common != home_check(config))
    for other, folder in config["roots"].items():
        if other != key:
            try:
                other_common = clone(folder)[2]
            except hc.ERRORS:
                # The approved portfolio is validated separately when it is read.
                continue
            require(common != other_common, "duplicate")
    config["roots"][key] = root
    write(CONFIG, config)
    return dict(root=root, repo=repo)


def policy(raw):
    defaults = load(REFS / "policy.json")
    override = parse(raw)
    require(isinstance(override, dict) and override.keys() <= defaults.keys())
    values = {**defaults, **override}
    for key, value in values.items():
        if key == "supervisor_answers":
            require(isinstance(value, list) and all(text(v) and v in SCENES for v in value))
        else:
            require(type(value) is int and value > 0)
    return values, {k: v for k, v in override.items() if defaults[k] != v}


def allowed(name):
    return name in ("portfolio.json", "README.md", "policy.md", "policy.json") or bool(
        re.fullmatch(r"goals/[a-zA-Z0-9][a-zA-Z0-9_.-]*\.md", name))


def blob(root, rev, path):
    entry = git(root, "ls-tree", "-z", rev, "--", ":(literal)" + path, optional=True)
    require(entry is not None, "missing")
    if not entry:
        return None
    require(entry.startswith(("100644 blob ", "100755 blob ")))
    return git(root, "cat-file", "blob", rev + ":" + path)


def snapshot(config, rev):
    common = home_check(config)
    root = config["home"]
    names = git(root, "ls-tree", "-rz", "--name-only", rev, errors="surrogateescape").split("\0")
    files = {name: blob(root, rev, name) for name in names if allowed(name)}
    data = parse(files.get("portfolio.json", "{}"))
    require(isinstance(data, dict) and set(data) == {"projects"} and isinstance(data["projects"], list))
    values, changes = policy(files.get("policy.json", "{}"))
    seen, repos, dirs = set(), {config["repo"]}, {common}
    projects = {}
    for item in data["projects"]:
        require(isinstance(item, dict) and {"id", "repo"} <= item.keys() <= {"id", "repo", "goal_path"})
        key, repo = item["id"], item["repo"]
        require(text(key) and ID.fullmatch(key) and key != "home" and key not in seen)
        require(text(repo) and REPO.fullmatch(repo) and repo.lower() not in repos)
        folder = config["roots"].get(key)
        require(folder, "not_linked")
        actual, origin, directory = clone(folder)
        require(actual == folder and origin == repo.lower() and directory not in dirs, "invalid_clone")
        seen.add(key)
        repos.add(origin)
        dirs.add(directory)
        goal = files.get(f"goals/{key}.md")
        require(text(goal))
        headings = re.split(r"(?m)^#{1,6}[ \t]+(.+?)\s*$", goal)
        sections = {k.strip(): v for k, v in zip(headings[1::2], headings[2::2])}
        require(text(sections.get("してはいけないこと")))
        if "goal_path" in item:
            path = item["goal_path"]
            require(text(path) and not path.startswith("/") and "\0" not in path and
                    not set(path.split("/")) & {"", ".", ".."} and "目的" not in sections)
        else:
            require(all(text(sections.get(k)) for k in ("目的", "達成条件")))
        projects[key] = dict(item, root=folder, supplement=goal)
    return projects, values, changes, files.get("policy.md", "")


def fetch(root, key, minutes, force=False):
    path = STATE / "fetch" / (key + ".json")
    last = load(path, {})
    if force or last.get("root") != root or age(last.get("attempt")) >= minutes * 60:
        last.update(attempt=stamp(), root=root)
        try:
            success = git(root, "fetch", "--no-tags", "origin", "refs/heads/main:" + MAIN,
                          optional=True) is not None
        except hc.Failure:
            success = False
        if success:
            last.update(at=stamp(), error=None)
        else:
            last["error"] = "fetch_failed"
        write(path, last)
    return last


def working_changes(root):
    # Both reset --keep and read-tree replace the index. A third version
    # present only in the index cannot be recovered from the working tree.
    def paths(*options):
        names = git(root, "diff", *options, "--name-only", "-z", "--no-renames")
        return set(names.split("\0")) - {""}

    staged, unstaged = paths("--cached"), paths()
    require(staged.isdisjoint(unstaged), "local_changes")
    return staged | unstaged


def source(project):
    result = blob(project["root"], MAIN, project["goal_path"])
    require(text(result), "missing")
    return result


def source_id(project, body):
    return digest(json.dumps([binding(project), body]))


def binding(project):
    return json.dumps([project["repo"].lower(), project.get("goal_path")])


class Portfolio:
    def __init__(self):
        self.config = {}
        self.approvals = {}
        self.projects = {}
        self.policy, self.changes = policy("{}")
        self.policy["supervisor_answers"] = []
        self.instructions = ""
        self.error = None
        self.root = self.approved = None
        self.latest = None
        self.pending = set()
        self.closing = set()
        self._read()

    def _read(self):
        try:
            self.approvals = load(APPROVALS, {})
            self.config = load(CONFIG, {})
            self.root = self.config.get("home")
            self.approved = self.approvals.get("home", {}).get("sha")
            require(self.root, "not_initialized")
            home_check(self.config)
            self.latest = revision(self.root, MAIN)
            require(self.approved, "unapproved")
            require(revision(self.root, self.approved) == self.approved, "missing_commit")
            self.projects, self.policy, self.changes, self.instructions = snapshot(self.config, self.approved)
        except hc.ERRORS as exc:
            self.error = getattr(exc, "data", {}).get("cause", "invalid")
            # Existing tasks must still be able to get user answers.
            if isinstance(self.approvals, dict) and isinstance(self.approvals.get("home"), dict):
                self.projects = self.approvals["home"].get("projects", {})
            return
        if self.latest and self.latest != self.approved and not (
                self.unpushed and git(self.root, "merge-base", "--is-ancestor", self.latest,
                                      self.approved, optional=True) is not None):
            try:
                latest = parse(blob(self.root, self.latest, "portfolio.json") or "{}")
                paths = {i["id"]: i for i in latest["projects"]}
                for key, project in self.projects.items():
                    item = paths.get(key, {})
                    if (item.get("goal_path") != project.get("goal_path")
                            or item.get("repo") != project["repo"]
                            or blob(self.root, self.latest, f"goals/{key}.md") != project["supplement"]):
                        self.pending.add(key)
            except hc.ERRORS:
                self.pending.update(self.projects)

    @property
    def unpushed(self):
        return bool(self.approvals.get("home", {}).get("unpushed") and self.latest != self.approved)

    def home(self):
        fetch_info = load(STATE / "fetch/home.json", {})
        return dict(approved=self.approved, latest=self.latest, fetched_at=fetch_info.get("at"),
                    private=fetch_info.get("private"), unpushed=self.unpushed,
                    error=self.error or fetch_info.get("error"))

    def refresh(self, key="home", force=False):
        with hc.file_lock(STATE / "fetch" / (key + ".lock")):
            require(self.config == load(CONFIG), "changed")
            return self._refresh(key, force)

    def _refresh(self, key, force):
        root = self.root if key == "home" else self.projects[key]["root"]
        if key == "home":
            home_check(self.config)
        else:
            require(clone(root)[1] == self.projects[key]["repo"].lower())
        info = fetch(root, key, self.policy["pr_poll_minutes"], force)
        if key == "home" and info.get("checked") != info["attempt"]:
            visible = private(self.config["repo"])
            info.update(private=visible, checked=info["attempt"])
            write(STATE / "fetch/home.json", info)
        return info

    def project(self, key):
        require(key in self.projects, "not_enrolled")
        return self.projects[key]

    def goal(self, key):
        p = self.project(key)
        if key in self.closing:
            return "missing", None, None
        if self.error:
            return ("unapproved" if self.error == "unapproved" else "missing"), None, None
        body = ""
        state = "changed" if key in self.pending else "ok"
        if "goal_path" in p:
            try:
                body = source(p)
            except hc.ERRORS:
                return "missing", None, None
            entry = self.approvals.get(key, {})
            if entry.get("binding") != binding(p):
                entry = {}
            if entry.get("next", {}).get("text") == body:
                entry["current"] = entry.pop("next")
                write(APPROVALS, self.approvals)
            if not entry.get("current"):
                state = "unapproved"
            elif entry["current"]["text"] != body:
                state = "changed"
        return state, digest(json.dumps([binding(p), p["supplement"], body])), body

    def diff(self, key):
        if key:
            p = self.project(key)
            require("goal_path" in p)
            entry = self.approvals.get(key, {})
            old = entry.get("current", {}).get("text", "") if entry.get("binding") == binding(p) else ""
            new = source(p)
            result = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True)))
            return {"from": source_id(p, old) if old else None, "to": source_id(p, new), "diff": result}
        require(self.latest)
        return self.home_diff(self.latest)

    def home_diff(self, target):
        base = self.approved or git(self.root, "hash-object", "-t", "tree", os.devnull).strip()
        # Attributes and binary detection must never hide the policy being approved.
        result = git(self.root, "diff", "--text", "--no-color", "--no-ext-diff", "--no-textconv",
                     "--ignore-submodules=none", base, target, "--", errors="backslashreplace")
        try:
            raw = blob(self.root, target, "policy.json")
            values, _ = policy("{}" if raw is None else raw)
        except hc.ERRORS:
            values = None
        return {"from": self.approved, "to": target, "diff": result, "policy": values}

    def record(self, sha, quote, projects, unpushed):
        entry = dict(sha=sha, quote=quote, at=stamp(), projects=projects, unpushed=unpushed)
        self.approvals["home"] = entry
        self.approvals.setdefault("_history", []).append(dict(sha=sha, quote=quote, at=entry["at"]))
        write(APPROVALS, self.approvals)
        return dict(approved=sha, pushed=not unpushed)

    def align_main(self):
        root = self.root
        require(git(root, "symbolic-ref", "-q", "HEAD", optional=True) == "refs/heads/main\n",
                "invalid_branch")
        head = revision(root, "HEAD")
        require(head and revision(root, MAIN) == self.latest, "behind")
        if head == self.latest:
            return
        require((head == self.approved and self.unpushed) or
                git(root, "merge-base", "--is-ancestor", head, self.latest, optional=True) is not None,
                "local_commits")
        working_changes(root)
        # reset --keep can overwrite even an ignored, untracked report.
        added = git(root, "diff", "--name-only", "-z", "--no-renames", "--diff-filter=A",
                    head, self.latest, "--", "reports/")
        for name in filter(None, added.split("\0")):
            require(not (Path(root) / "reports").is_symlink()
                    and not os.path.lexists(Path(root) / name), "local_changes")
        require(git(root, "reset", "--keep", self.latest, optional=True) is not None, "local_changes")

    def approve(self, args):
        require(text(args.quote))
        if args.id == "home":
            require(args.sha and not args.next and not args.file)
            require(self.latest and args.sha == self.latest, "changed")
            if self.approved:
                changed = git(self.root, "diff", "--name-only", "-z", "--no-renames",
                              self.approved, self.latest, "--")
                for name in filter(None, changed.split("\0")):
                    if re.fullmatch(r"reports/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md", name):
                        blob(self.root, self.latest, name)  # Reject links even with explicit approval.
                    else:
                        require(allowed(name), "unexpected_file")
            projects = snapshot(self.config, self.latest)[0]
            self.align_main()
            return self.record(self.latest, args.quote, projects, False)
        require(not self.error and args.next == bool(args.file) and args.next != bool(args.sha))
        require(args.id in self.projects and "goal_path" in self.projects[args.id], "changed")
        p = self.project(args.id)
        if args.next:
            body = args.file.read_bytes().decode()
            require(text(body))
        else:
            try:
                body = source(p)
            except hc.ERRORS:
                require(False, "changed")
            require(args.sha == source_id(p, body), "changed")
        entry = self.approvals.setdefault(args.id, {})
        if entry.get("binding") != binding(p):
            entry.clear()
            entry["binding"] = binding(p)
        entry["next" if args.next else "current"] = dict(text=body, quote=args.quote, at=stamp())
        if not args.next:
            entry.pop("next", None)
        write(APPROVALS, self.approvals)
        return dict(approved=source_id(p, body), pushed=None)

    def save_base(self):
        require(self.error in (None, "unapproved"))
        home_check(self.config, True)
        require(not self.refresh(force=True).get("error"), "fetch_failed")
        root = self.root
        head, latest = revision(root, "HEAD"), revision(root, MAIN)
        require(head and latest and (latest == head or (
            self.unpushed and self.approved == head and
            git(root, "merge-base", "--is-ancestor", latest, head, optional=True) is not None)), "behind")
        require(not self.approved or self.approved == head, "behind")
        return head, latest

    def candidate(self, head):
        root = self.root
        # Check staged, unstaged and untracked paths before touching the index.
        paths = working_changes(root)
        paths.update(git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0"))
        paths.discard("")
        require(all(allowed(name) for name in paths), "unexpected_file")
        require(all(not (Path(root) / name).is_symlink() for name in paths), "unexpected_file")
        # Validate the exact candidate tree without staging unapproved files on failure.
        with tempfile.TemporaryDirectory(dir=STATE) as folder:
            index = Path(folder) / "index"
            git(root, "read-tree", head, index=index)
            if paths:
                git(root, "add", "-A", "--", *sorted(paths), index=index)
            tree = git(root, "write-tree", index=index).strip()
        changed = git(root, "diff", "--name-only", "-z", "--no-renames", head, tree, "--")
        require(all(allowed(n) for n in changed.split("\0") if n), "unexpected_file")
        return tree, bool(changed)

    def draft(self):
        head, _ = self.save_base()
        tree, _ = self.candidate(head)
        snapshot(self.config, tree)
        return self.home_diff(tree)

    def commit_daily(self, body):
        require(text(body) and len(body) <= 600 and "\0" not in body)
        root = self.root
        head, latest = self.save_base()
        require(head == latest == self.approved, "behind")
        name = datetime.now().date().isoformat() + ".md"
        path = "reports/" + name
        require(not git(root, "status", "--porcelain", "--untracked-files=all",
                        "--ignore-submodules=none"), "local_changes")
        require(not git(root, "ls-tree", head, "--", path), "already_exists")
        directory = Path(root) / "reports"
        require(not directory.is_symlink() and not git(root, "ls-files", "--stage", "--", path),
                "unexpected_file")

        # Build from the approved tree and literal input, independent of filters and the user's index.
        with tempfile.TemporaryDirectory(dir=STATE) as folder:
            source, index = Path(folder) / name, Path(folder) / "index"
            source.write_text(body, encoding="utf-8")
            oid = git(root, "hash-object", "-w", "--no-filters", str(source)).strip()
            add = ("update-index", "--add", "--cacheinfo", "100644", oid, path)
            git(root, "read-tree", head, index=index)
            git(root, *add, index=index)
            tree = git(root, "write-tree", index=index).strip()
        require(git(root, "diff", "--name-status", "--no-renames", "-z", head, tree, "--")
                == "A\0" + path + "\0", "unexpected_file")
        commit = git(root, "commit-tree", tree, "-p", head, "-m", "Add " + path).strip()
        directory.mkdir(exist_ok=True)
        fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with open(name, "x", encoding="utf-8", opener=lambda n, flags: os.open(n, flags, 0o600, dir_fd=fd)) as f:
                f.write(body)
        finally:
            os.close(fd)
        # Git locks the real index and refuses a conflicting staged addition.
        git(root, "read-tree", "-m", head, commit)
        git(root, "update-ref", "refs/heads/main", commit, head)
        return commit, head, path

    def save(self, target, quote, retry):
        if retry:
            require(not target and quote is None and self.approved and self.unpushed)
        else:
            require(text(target) and text(quote))
        root = self.root
        head, latest = self.save_base()
        if retry:
            require(head == self.approved, "changed")
            return self.publish(head, latest)
        tree, changed = self.candidate(head)
        require(tree == target, "changed")
        projects = snapshot(self.config, tree)[0]
        if changed:
            commit = git(root, "commit-tree", tree, "-p", head, "-m", "Update portfolio",
                         "-m", quote).strip()
            git(root, "update-ref", "refs/heads/main", commit, head)
            head = commit
            git(root, "read-tree", head)
        with state_lock():
            require(self.config == load(CONFIG), "changed")
            self.approvals = load(APPROVALS, {})
            self.record(head, quote, projects, head != latest)
        return self.publish(head, latest)

    def publish(self, head, latest):
        root = self.root
        if head == latest:
            return dict(approved=head, pushed=True)
        home_check(self.config, True)
        try:
            pushed = git(root, "-c", "push.followTags=false", "-c", "remote.origin.mirror=false",
                         "push", "origin", head + ":refs/heads/main", optional=True) is not None
        except hc.Failure:
            pushed = False
        with state_lock():
            approvals = load(APPROVALS)
            require(self.config == load(CONFIG) and approvals["home"]["sha"] == head, "changed")
            approvals["home"]["unpushed"] = not pushed
            write(APPROVALS, approvals)
        return dict(approved=head, pushed=pushed)
