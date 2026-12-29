"""CLI for mgr-sup and mgr-hc directive."""
import fcntl
import json
import os
from pathlib import Path
import time
import uuid

import mgr_hc as hc
import mgr_directives as directives
import mgr_terminals as terminals
from mgr_portfolio import (APPROVALS, CONFIG, STATE, Portfolio, age, home_check, init, link, load,
                           parse, require, stamp, write)
from mgr_usage import usage

PAUSE = STATE / "paused"
WATCH = STATE / "watch.json"


def arguments(argv, manager):
    sub = hc.Parser()
    commands = sub.add_subparsers(dest="op", required=True)
    if manager:
        for name in ("list", "wait", "stop"):
            commands.add_parser(name)
        commands.add_parser("show").add_argument("id")
        ask = commands.add_parser("ask")
        ask.add_argument("id")
        ask.add_argument("--scene", required=True)
        ask.add_argument("--target")
        ask.add_argument("--file", type=Path, required=True)
        update = commands.add_parser("update")
        update.add_argument("id")
        update.add_argument("--state", required=True)
        for name in ("task", "pr", "sha", "note", "decisions"):
            update.add_argument("--" + name)
    else:
        for name in ("open", "adopt", "status", "watch", "policy", "pause", "resume"):
            commands.add_parser(name)
        commands.add_parser("init").add_argument("clone")
        register = commands.add_parser("link")
        register.add_argument("id")
        register.add_argument("clone")
        commands.add_parser("diff").add_argument("id", nargs="?")
        commands.add_parser("save").add_argument("--quote", required=True)
        approval = commands.add_parser("approve")
        approval.add_argument("id")
        approval.add_argument("sha", nargs="?")
        approval.add_argument("--quote", required=True)
        approval.add_argument("--next", action="store_true")
        approval.add_argument("--file", type=Path)
        for name in ("read", "start", "cancel", "escalate"):
            commands.add_parser(name).add_argument("id")
        wake = commands.add_parser("wake")
        wake.add_argument("id")
        wake.add_argument("--turn", type=int, required=True)
        assign = commands.add_parser("assign")
        assign.add_argument("id")
        assign.add_argument("--kind", choices=("survey", "work"), required=True)
        assign.add_argument("--file", type=Path, required=True)
        commands.add_parser("note").add_argument("--file", type=Path, required=True)
        commands.add_parser("report").add_argument("--done", action="store_true")
    answer = commands.add_parser("answer")
    answer.add_argument("id")
    answer.add_argument("--file", type=Path, required=True)
    if not manager:
        answer.add_argument("--by", choices=("supervisor", "user"), required=True)
    return sub.parse_args(argv)


def lock():
    return hc.file_lock(STATE / "state.lock")


def find(items, key):
    for item in items:
        if item["id"] == key:
            return item
    require(False, "not_found")


def task_counts(root):
    counts = {}
    try:
        for path in Path(root, "tasks").glob("TASK-*/status.txt"):
            if not path.is_symlink() and not path.parent.is_symlink():
                value = path.read_text().strip()
                counts[value] = counts.get(value, 0) + 1
    except (OSError, UnicodeError):
        return None
    return counts


def status(portfolio, inbox):
    projects = []
    for key, project in portfolio.projects.items():
        root = project["root"]
        items = [d for d in inbox.for_root(root) if d["state"] in directives.OPEN]
        state, since, manager, working = "unknown", None, None, None
        can_wake = wake_failed = False
        try:
            space = hc.Space(*hc.identity(root, require_git=True))
            with space.space_lock():
                obs = terminals.Observation(space, items)
            state, since, manager, working = obs.state, obs.data["since"], obs.reference, obs.working
            can_wake, wake_failed = obs.can_wake, obs.wake_failed
        except hc.ERRORS:
            pass
        fetch = load(STATE / "fetch" / (key + ".json"), {})
        goal, goal_hash, body = inbox.goal(key)
        projects.append(dict(id=key, root=root, state=state, since=since, manager=manager, wake_allowed=can_wake,
                             wake_failed=wake_failed, working_terminals=working, task_counts=task_counts(root), goal=goal, goal_hash=goal_hash,
                             goal_fetched_at=fetch.get("at"), goal_error=fetch.get("error"),
                             supplement=project["supplement"], goal_text=body if goal == "ok" else None,
                             directives=items, questions=[q for d in items for q in directives.pending(d)]))
    report = directives.report(inbox.items, portfolio.policy["report_hours"])
    report.pop("decisions")
    try:
        count = len(hc.listing())
    except hc.ERRORS:
        count = None
    waiting = [dict(project=p["id"], manager=p["manager"], question=q)
               for p in projects for q in p["questions"] if q["answerer"] == "user"]
    return dict(projects=projects, waiting_user=waiting, paused=PAUSE.exists(), policy_error=portfolio.error,
                usage=usage(), home=portfolio.home(), report=report, live_terminals=count,
                directives=inbox.items)


def changes(summary):
    current = {"": dict(home={k: v for k, v in summary["home"].items() if k != "fetched_at"},
                        report=summary["report"]["due"], paused=summary["paused"])}
    for p in summary["projects"]:
        current[p["id"]] = dict(state=p["state"], goal=[p["goal"], p["goal_hash"], p["goal_error"]],
                                wake_allowed=p["wake_allowed"], wake_failed=p["wake_failed"])
    for d in summary["directives"]:
        project = current.setdefault(d["project"], {})
        project[d["id"]] = d["state"]
        for q in d["questions"]:
            project[q["id"]] = [q["answerer"], q["answer"], q.get("escalated"), q.get("unattended")]
    previous = load(WATCH, {})
    result = []
    for key in current.keys() | previous.keys():
        before, after = previous.get(key, {}), current.get(key, {})
        for kind in before.keys() | after.keys():
            old, new = before.get(kind), after.get(kind)
            if kind == "state" and new not in ("ready", "absent", "attention", "unknown", "lapsed"):
                continue
            if old != new and (kind not in ("report", "wake_allowed", "wake_failed") or new):
                result.append({"project": key or None, "kind": kind, "from": old, "to": new})
    if current != previous:
        write(WATCH, current)
    return result


def command(args):
    op = args.op
    if op == "init":
        return init(args.clone)
    if op == "pause":
        write(PAUSE, True)
        return dict(paused=True)
    if op in ("link", "open", "adopt"):
        require(CONFIG.exists(), "not_initialized")
    if op == "link":
        return link(load(CONFIG), args.id, args.clone)
    if op in ("open", "adopt"):
        config = load(CONFIG)
        home_check(config)
        return (terminals.launch if op == "open" else terminals.adopt)(config["home"])
    if op not in ("status", "policy"):
        terminals.authorize()
    if op == "resume":
        PAUSE.unlink(missing_ok=True)
        return dict(paused=False)
    if op in ("assign", "wake", "start") or (op == "answer" and args.by == "supervisor"):
        require(not PAUSE.exists(), "paused")
    portfolio = Portfolio()
    if op == "policy":
        return dict(values=portfolio.policy, changes=portfolio.changes, instructions=portfolio.instructions,
                    policy_error=portfolio.error)
    if op == "diff":
        return portfolio.diff(args.id)
    if op in ("save", "approve"):
        result = portfolio.save(args.quote) if op == "save" else portfolio.approve(args)
        directives.Inbox(Portfolio())
        return result
    if op == "watch":
        try:
            portfolio.refresh()
        except hc.ERRORS:
            pass
        portfolio = Portfolio()
    inbox = directives.Inbox(portfolio)
    if op in ("status", "watch"):
        data = status(portfolio, inbox)
        if op == "watch":
            data["changes"] = changes(data)
            if not data["changes"]:
                return None
        return data
    if op == "cancel":
        item = find(inbox.items, args.id)
        require(item["state"] == "sent", "transition")
        directives.move(item, "cancelled")
        directives.save(item)
        return item
    if op in ("answer", "escalate"):
        item, q = directives.question(inbox.items, args.id)
        if op == "escalate":
            require(not q.get("escalated") and not q.get("unattended"), "already_notified")
            q.update(escalated=stamp(), answerer="user")
            directives.save(item)
            return q
        return directives.answer(item, q, args, portfolio.policy, False)
    if op in ("report", "note"):
        hours = portfolio.policy["report_hours"]
        if op == "report" and not args.done:
            return directives.show_report(inbox.items, hours)
        return directives.report(inbox.items, hours, done=op == "report",
                                 note=parse(args.file.read_text()) if op == "note" else None)
    p = portfolio.project(args.id)
    space = hc.Space(*hc.identity(p["root"], require_git=True))
    items = inbox.for_root(space.root)
    with space.space_lock():
        obs = terminals.Observation(space, items)
        if op == "read":
            return obs.read()
        if op == "wake":
            return obs.wake(args.turn)
        if op == "start":
            require(obs.state == "absent", "not_absent")
            return terminals.start(space)
        require(obs.state == "ready", "not_ready")
        goal, fingerprint, _ = inbox.goal(args.id)
        require(goal == "ok", goal)
        return directives.assign(dict(p, kind=args.kind), args.file.read_text(), fingerprint,
                                 terminals.current(), obs.reference)


def manager_command(args, space, token):
    data = space.authorize()
    path = terminals.receiver(space)
    lease = load(path, {})
    if args.op == "stop":
        if lease.get("ref") == space.me:
            lease["stop"] = True
            write(path, lease)
            return lease
        return {}
    if args.op == "wait":
        require(CONFIG.exists(), "not_enrolled")
    portfolio = Portfolio()
    key = next((key for key, p in portfolio.projects.items() if p["root"] == space.root), None)
    if not key and args.op == "list":
        return dict(enrolled=False, directives=[])
    require(key, "not_enrolled")
    if args.op == "wait":
        if lease.get("token") == token and lease.get("stop"):
            return stopped()
        if lease.get("token") != token:
            lease = dict(token=token, ref=space.me, pid=os.getpid(), at=stamp())
            write(path, lease)
            terminals.wait_started(space)
        if age(lease["at"]) >= 30:
            lease.update(at=stamp())
            write(path, lease)
    if args.op in ("list", "wait") and not portfolio.error:
        portfolio.refresh(key)
    inbox = directives.Inbox(portfolio)
    items = inbox.for_root(space.root)
    if args.op == "list":
        return dict(enrolled=True, directives=[d for d in items if d["state"] in directives.OPEN])
    if args.op == "wait":
        paused = PAUSE.exists()
        try:
            available = not paused and bool(terminals.supervisor())
        except hc.ERRORS:
            available = False
        offered = (data.get("handoff") or {}).get("state") == "offered"
        ready = not paused and not offered and not any(
            hc.status(t) in ("blocked", "error") or
            (t["labels"]["mgr.kind"] == "persona" and hc.status(t) == "working") for t in space.members())
        poll = age(lease.get("polled")) >= portfolio.policy["pr_poll_minutes"] * 60
        if poll:
            lease["polled"] = stamp()
            write(path, lease)
        result = inbox.poll(items, space, ready, available, poll)
        if result:
            path.unlink(missing_ok=True)
        return result
    if args.op == "answer":
        item, q = directives.question(items, args.id)
        return directives.answer(item, q, args, portfolio.policy, True)
    item = find(items, args.id)
    if args.op == "show":
        return dict(item, verified=terminals.verified(item["supervisor_ref"]))
    if args.op == "ask":
        return directives.ask(item, args.scene, args.file.read_text(), args.target, portfolio.policy)
    if args.state == "pr":
        repo = portfolio.project(key)["repo"]
        require(args.pr and args.pr.lower().startswith(f"https://github.com/{repo.lower()}/pull/"))
    return directives.update(item, args, portfolio.policy)


def stopped():
    return dict(event="stopped", id=None, question_id=None)


def signals(space):
    # Atomic replacements change the inode or the containing directory's mtime.
    result = []
    for path in (space.path, terminals.receiver(space), terminals.CURRENT, PAUSE,
                 directives.FILES, CONFIG, APPROVALS):
        try:
            st = path.stat()
            result.append((st.st_ino, st.st_mtime_ns))
        except FileNotFoundError:
            result.append(None)
    return result


def run_manager(args):
    space = hc.Space.current()
    if args.op == "list" and not CONFIG.exists():
        space.authorize()
        return dict(enrolled=False, directives=[])
    require(hc.identity(space.root)[1] == space.sid, "identity")
    if args.op != "wait":
        return manager_loop(args, space)
    guard = STATE / "receivers" / (space.sid + "." + space.me + ".lock")
    guard.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with guard.open("a") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            require(False, "already_waiting")
        return manager_loop(args, space)


def manager_loop(args, space):
    path = terminals.receiver(space)
    token = uuid.uuid4().hex
    try:
        while True:
            with lock(), space.space_lock():
                if args.op == "wait" and hc.record(space.path)["manager_ref"] != space.me:
                    return stopped()
                result = manager_command(args, space, token)
                if result is None:
                    baseline = signals(space)
                    heartbeat = load(path)["at"]
            if args.op == "stop":
                end = time.monotonic() + 10
                while result and load(path, {}).get("token") == result["token"]:
                    if time.monotonic() > end:
                        raise hc.Failure(cause="stop_timeout")
                    time.sleep(.1)
                return stopped()
            if result is not None:
                return result
            while age(heartbeat) < 30 and signals(space) == baseline:
                time.sleep(1)
    finally:
        if args.op == "wait":
            with lock():
                if load(path, {}).get("token") == token:
                    path.unlink(missing_ok=True)


def cli(argv, manager=False):
    os.umask(0o077)
    try:
        args = arguments(argv, manager)
        if manager:
            result = run_manager(args)
        else:
            while True:
                with lock():
                    result = command(args)
                if result is not None:
                    break
                time.sleep(20)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except hc.ERRORS as e:
        failure = e if isinstance(e, hc.Failure) else hc.Failure(cause=type(e).__name__)
        failure.data.setdefault("cause", failure.data["result"])
        print(json.dumps(failure.data, ensure_ascii=False))
        return failure.rc

