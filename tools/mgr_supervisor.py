"""CLI for mgr-sup and mgr-hc directive."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import fcntl
import json
import os
from pathlib import Path
import time
import uuid

import mgr_hc as hc
import mgr_llm as llm
import mgr_wake as wakeup
import mgr_directives as directives
import mgr_inbox as cards
import mgr_terminals as terminals
from mgr_portfolio import (APPROVALS, CONFIG, DIRECTIVE_ID, MAIN, STATE, Portfolio, age, home_check,
                           init, link, load, parse, require, revision, stamp, state_lock, text, write)
from mgr_usage import usage

PAUSE = terminals.PAUSE
WATCH = STATE / "watch.json"


def arguments(argv, manager):
    sub = hc.Parser()
    commands = sub.add_subparsers(dest="op", required=True)
    sub.set_defaults(wake=False, collect=False, waiter=None)
    wait = commands.add_parser("wait" if manager else "watch")
    mode = wait.add_mutually_exclusive_group()
    mode.add_argument("--wake", action="store_true")
    mode.add_argument("--collect", action="store_true")
    if manager:
        wait.add_argument("--answers", action="store_true")
        commands.add_parser("receive").add_argument("id")
        for name in ("list", "stop"):
            commands.add_parser(name)
        commands.add_parser("show").add_argument("id")
        ask = commands.add_parser("ask")
        ask.add_argument("id")
        ask.add_argument("--scene", required=True)
        ask.add_argument("--target")
        ask.add_argument("--terminal", action="append", default=[])
        ask.add_argument("--due", nargs="?", const="")
        withdraw = commands.add_parser("withdraw")
        withdraw.add_argument("id")
        withdraw.add_argument("--answered", action="store_true")
        withdraw.add_argument("--reason", required=True)
        commands.add_parser("keep").add_argument("id")
        ask.add_argument("--file", type=Path, required=True)
        update = commands.add_parser("update")
        update.add_argument("id")
        update.add_argument("--state", required=True)
        for name in ("task", "pr", "sha", "note", "decisions", "issue", "card"):
            update.add_argument("--" + name)
    else:
        handoff = commands.add_parser("handoff").add_subparsers(dest="action", required=True)
        handoff.add_parser("start").add_argument("--file", type=Path, required=True)
        handoff.add_parser("reject").add_argument("--reason", required=True)
        for name in ("show", "accept", "cancel", "status"):
            handoff.add_parser(name)
        inbox = commands.add_parser("inbox")
        inbox.add_argument("number", nargs="?")
        inbox.add_argument("--json", action="store_true")
        inbox.add_argument("--all", action="store_true")
        inbox.add_argument("--since")
        commands.add_parser("open").add_argument("--cli", choices=("claude", "codex"), default="claude")
        for name in ("adopt", "status", "policy", "pause", "resume"):
            commands.add_parser(name)
        commands.add_parser("init").add_argument("clone")
        register = commands.add_parser("link")
        register.add_argument("id")
        register.add_argument("clone")
        diff = commands.add_parser("diff")
        diff.add_argument("id", nargs="?")
        diff.add_argument("--draft", action="store_true")
        save = commands.add_parser("save")
        save.add_argument("target", nargs="?")
        save.add_argument("--retry", action="store_true")
        save.add_argument("--quote")
        commands.add_parser("seen").add_argument("ids", nargs="+")
        cancel = commands.add_parser("cancel")
        cancel.add_argument("id")
        cancel.add_argument("--quote")
        approval = commands.add_parser("approve")
        approval.add_argument("id")
        approval.add_argument("sha", nargs="?")
        approval.add_argument("--quote", required=True)
        approval.add_argument("--next", action="store_true")
        approval.add_argument("--file", type=Path)
        for name in ("read", "start", "show", "escalate"):
            commands.add_parser(name).add_argument("id")
        wake = commands.add_parser("wake")
        wake.add_argument("id")
        wake.add_argument("--turn", type=int, required=True)
        assign = commands.add_parser("assign")
        assign.add_argument("id")
        assign.add_argument("--kind", choices=("survey", "work"), required=True)
        assign.add_argument("--condition", required=True)
        assign.add_argument("--file", type=Path, required=True)
        commands.add_parser("note").add_argument("--file", type=Path, required=True)
        commands.add_parser("report").add_argument("--done", action="store_true")
    answer = commands.add_parser("answer")
    answer.add_argument("id")
    answer.add_argument("--file", type=Path, required=True)
    if not manager:
        answer.add_argument("--by", choices=("supervisor", "user"), required=True)
    return sub.parse_args(argv)


def version(path):
    try:
        st = path.stat()
        return st.st_ino, st.st_mtime_ns
    except FileNotFoundError:
        return None


def find(items, key):
    for item in items:
        if item["id"] == key:
            return item
    require(False, "not_found")


def task_counts(root, exclude=()):
    counts = {}
    try:
        for path in Path(root, "tasks").glob("TASK-*/status.txt"):
            if path.parent.name not in exclude and not path.is_symlink() and not path.parent.is_symlink():
                value = path.read_text().strip()
                counts[value] = counts.get(value, 0) + 1
    except (OSError, UnicodeError):
        return None
    return counts


def observe_all(watch, *, waiter=None, collect=False, view=None):
    if watch:
        terminals.authorize()
    while True:
        before = version(CONFIG), version(APPROVALS), version(terminals.CURRENT)
        portfolio = directives.include_closing(Portfolio())
        if watch:
            try:
                portfolio.refresh()
            except hc.ERRORS:
                pass
        samples = {}
        for key, project in portfolio.projects.items():
            try:
                space = hc.Space(*hc.identity(project["root"], require_git=True))
                marker = version(space.path)
                samples[key] = space, marker, None
                samples[key] = space, marker, terminals.terminal_state(space)
            except hc.ERRORS:
                pass
        if view:
            try:
                tabs = hc.Space.shown(timeout=3)
            except hc.ERRORS:
                tabs = {}
            try:
                supervisor = terminals.supervisor()
            except hc.ERRORS:
                supervisor = None
            # Only get responses have creation times. terminal_state already
            # fetched the details of the manager and each member of its space.
            details = [supervisor]
            for _, _, sample in samples.values():
                if sample:
                    manager, _, members = sample
                    details.extend([manager, *members])
            shown = {hc.ref(t): tabs[t["address"]] for t in details if t and t["address"] in tabs}
        else:
            try:
                count = len(hc.listing())
            except hc.ERRORS:
                count = None
            rates = usage()
        empty_ref = None
        with state_lock():
            if before != (version(CONFIG), version(APPROVALS), version(terminals.CURRENT)):
                if watch:
                    terminals.authorize()
                continue
            if (portfolio.root and not portfolio.error and
                    revision(portfolio.root, MAIN) != portfolio.latest):
                continue
            if view:
                if any(version(space.path) != marker for space, marker, _ in samples.values()):
                    continue
                inbox = directives.Inbox(portfolio, readonly=True)
                return author_view(view, inbox, samples, shown, supervisor)
            inbox = directives.Inbox(portfolio)
            trackers = {}
            data = status(portfolio, inbox, samples, count, rates, trackers)
            if data is None:
                continue
            if watch:
                terminals.authorize()
                data["changes"] = changes(data, consume=not waiter)
                data["changes"].extend(answer_alerts(inbox, consume=not waiter))
                for key, tracker in trackers.items():
                    event = tracker.supervisor_event(key, consume=not waiter)
                    if event:
                        data["changes"].append(event)
                if not data["changes"]:
                    if not collect:
                        return None
                    empty_ref = terminals.current()
                elif waiter:
                    if waiter.delay():
                        return None
                    waiter.send("mgr-sup watch --collect を実行してください。")
        if empty_ref:
            wakeup.empty(empty_ref)
        return data


def author_view(args, inbox, samples, shown, supervisor):
    portfolio = inbox.portfolio
    home = Path(portfolio.root or "").name
    place = cards.location(shown, hc.ref(supervisor) if supervisor else None,
                           f"「{home}」フォルダで開いたタブ")
    projects, direct, unasked = [], [], []
    for key, project in portfolio.projects.items():
        root = project["root"]
        items = inbox.for_root(root)
        active = [d for d in items if d["state"] in directives.OPEN]
        ref = None
        stopped = False
        try:
            space, _, sample = samples[key]
            manager, offered, members = sample
            ref = hc.ref(manager) if manager else None
            tracker = terminals.Unasked(space, readonly=True)
            lease = load(terminals.receiver(space))
            excluded = offered or (terminals.fresh(lease, ref) and lease.get("answers")
                                   and terminals.waiter_alive(space, ref))
            tracker.observe(active, manager, members, excluded, portfolio.policy["unasked_minutes"])
            stopped = tracker.remote_due()
        except hc.ERRORS:
            pass
        location = cards.location(shown, ref, key + " の manager のタブ")
        projects.append(dict(id=key, manager=location, questions=[q for d in active for q in directives.pending(d)]))
        counts = task_counts(root, {d.get("task") for d in items})
        count = (counts or {}).get("ユーザ判断待ち", 0)
        if count:
            direct.append(dict(project=key, location=location, count=count))
        if stopped:
            unasked.append(location)
    data = dict(version=1, decisions=[], actions=[], unfinished=[], recent=[], direct=direct, unasked=unasked)
    now = time.time()
    places = {p["id"]: p["manager"] for p in projects}
    for entry in cards.waiting_user(projects, now):
        q = entry["question"]
        row = cards.describe(q, entry["project"], entry["manager"], place, "waiting", now, shown)
        data[row["kind"] + "s"].append(row)
    for item in inbox.items:
        for q in item["questions"]:
            state, ended = directives.author_state(item, q)
            if not state:
                continue
            if ended and args.since is None and args.number is None and now - cards.epoch(ended) >= 86400:
                continue
            key = item["project"]
            row = cards.describe(q, key, places.get(key, key + " の manager のタブ"), place, state, now)
            row["ended"] = ended
            data["recent" if ended else "unfinished"].append(row)
    data["recent"].sort(key=lambda row: cards.epoch(row["ended"]), reverse=True)
    data["unfinished"].sort(key=lambda row: cards.sort_key(row, now))
    for key, _ in cards.SECTIONS:
        if args.since is not None:
            data[key] = [r for r in data[key] if cards.changed_since(r, args.since)]
        if args.number:
            for row in data[key]:
                if args.number in (row["number"], row["id"]):
                    return dict(version=data["version"], item=row) if args.json else cards.detail(row)
    require(not args.number, "not_found")
    return data if args.json else cards.listing(data, args.all)


def answer_alerts(inbox, *, consume):
    threshold = inbox.portfolio.policy["answer_wait_minutes"] * 60
    for item in inbox.items:
        for q in directives.outstanding([item]):
            if not q.get("waiting_notified") and age(q["answer"]["at"]) >= threshold:
                if consume:
                    q["waiting_notified"] = stamp()
                    directives.save(item)
                change = {"project": item["project"], "kind": "answer_waiting", "from": None, "to": q["id"]}
                if q.get("number"):
                    change["number"] = q["number"]
                if directives.held(item):
                    change["held"] = True
                yield change


def status(portfolio, inbox, samples, count, rates, trackers):
    projects = []
    for key, project in portfolio.projects.items():
        root = project["root"]
        items = [d for d in inbox.for_root(root) if d["state"] in directives.OPEN]
        state, since, manager, working = "unknown", None, None, None
        app = "unknown"
        can_wake = wake_failed = False
        try:
            space, marker, sample = samples[key]
            with space.space_lock():
                if marker != version(space.path):
                    return None
                if sample is None:
                    terminals.Unasked(space).interrupt(unknown=True)
                    require(False, "unknown")
                obs = terminals.Observation(space, items, portfolio.policy["unasked_minutes"], sample)
                trackers[key] = obs.unasked
            state, since, manager, working = obs.state, obs.data["since"], obs.reference, obs.working
            app = wakeup.cli(obs.manager)
            can_wake, wake_failed = obs.can_wake, obs.wake_failed
        except hc.ERRORS:
            pass
        fetch = load(STATE / "fetch" / (key + ".json"), {})
        goal, goal_hash, _ = inbox.goal(key)
        projects.append(dict(id=key, cli=app, root=root, state=state, since=since, manager=manager, wake_allowed=can_wake,
                             wake_failed=wake_failed, working_terminals=working,
                             task_counts=task_counts(root), goal=goal, goal_hash=goal_hash,
                             goal_fetched_at=fetch.get("at"), goal_error=fetch.get("error"),
                             closing=key in portfolio.closing,
                             unasked=trackers[key].summary() if key in trackers else None,
                             answers_waiting=cards.answer_numbers(directives.outstanding(items)),
                             answers_held=cards.answer_numbers(directives.outstanding(filter(directives.held, items))),
                             directives=[directives.summary(d) for d in items],
                             questions=[q for d in items for q in directives.pending(d)]))
    report = directives.report(inbox.items, portfolio.policy["report_hours"])
    report.pop("decisions")
    waiting = cards.waiting_user(projects)
    try:
        launch = llm.manager(wakeup.cli(terminals.supervisor()))
    except hc.Failure as exc:
        launch = exc.data
    return dict(handoff=terminals.handoff_status(), manager_launch=launch, projects=projects, waiting_user=waiting,
                paused=PAUSE.exists(), policy_error=portfolio.error,
                usage=rates, home=portfolio.home(), report=report, live_terminals=count,
                finished=[directives.summary(d) for d in inbox.items
                          if d["state"] in directives.FINISHED and not d.get("seen")])


def question_state(q):
    return [q["answerer"], q.get("escalated"), q.get("unattended")]


def acknowledge(item, question=None):
    # Leave other changes pending, including concurrent manager responses.
    previous = load(WATCH, {})
    project = previous.setdefault(item["project"], {})
    if item["state"] == "cancelled" or item.get("seen"):
        project.pop(item["id"], None)
    else:
        project[item["id"]] = item["state"]
    if item["state"] == "cancelled" and project.get("state") == "in_progress":
        # Cancellation may expose the same waiting receiver again.
        space = hc.Space(*hc.identity(item["root"]))
        lease = load(terminals.receiver(space))
        if terminals.fresh(lease, item["receiver_ref"]) and not lease.get("answers"):
            project["state"] = "ready"
    if question:
        if question["answer"]:
            project.pop(question["id"], None)
        else:
            project[question["id"]] = question_state(question)
    write(WATCH, previous)


def recoveries(summary, previous, current):
    pending = previous.get("", {}).get("limits", {})
    resets = {}
    result = []
    for cli, at in pending.items():
        if age(at) >= 0:
            result.append({"project": None, "kind": "usage", "from": {cli: at}, "to": None})
        else:
            resets[cli] = at
    for cli, data in summary.get("usage", {}).items():
        for window in data["windows"]:
            if (window.get("used_percent") or 0) >= 100 and window.get("resets_at"):
                resets[cli] = max(resets.get(cli, ""), window["resets_at"])
    current[""]["limits"] = resets
    return result


def changes(summary, *, consume=True):
    current = {"": dict(home={k: v for k, v in summary["home"].items() if k != "fetched_at"},
                        report=summary["report"]["due"], paused=summary["paused"])}
    for p in summary["projects"]:
        current[p["id"]] = dict(state=p["state"], goal=[p["goal"], p["goal_hash"], p["goal_error"]],
                                wake_allowed=p["wake_allowed"], wake_failed=p["wake_failed"])
        project = current[p["id"]]
        for d in p["directives"]:
            project[d["id"]] = d["state"]
        for q in p["questions"]:
            project[q["id"]] = question_state(q)
    for d in summary.get("finished", []):
        current.setdefault(d["project"], {})[d["id"]] = d["state"]
    previous = load(WATCH, {})
    result = recoveries(summary, previous, current)
    for key in current.keys() | previous.keys():
        before, after = previous.get(key, {}), current.get(key, {})
        for kind in before.keys() | after.keys():
            old, new = before.get(kind), after.get(kind)
            if kind == "limits":
                continue
            if kind == "state" and new not in ("ready", "absent", "attention", "unknown", "lapsed"):
                continue
            if old != new and (kind not in ("report", "wake_allowed", "wake_failed") or new):
                result.append({"project": key or None, "kind": kind, "from": old, "to": new})
    if not consume:
        # Advance silent transitions even while unrelated notifications are pending.
        for change in result:
            key, kind = change["project"] or "", change["kind"]
            if kind == "usage":
                current[""]["limits"].update(change["from"])
            elif kind in previous.get(key, {}):
                current.setdefault(key, {})[kind] = previous[key][kind]
            else:
                current[key].pop(kind, None)
    if current != previous:
        write(WATCH, current)
    return result


def command(args):
    op = args.op
    if op == "inbox":
        require(args.since is None or args.json)
        if args.since is not None:
            args.since = cards.epoch(args.since)
        return observe_all(False, view=args)
    if op in ("status", "watch"):
        return observe_all(op == "watch", waiter=args.waiter, collect=args.collect)
    if op == "answer":
        terminals.authorize()
        args.pr_checks = directives.answer_checks(args.id)
    if op == "pause":
        write(PAUSE, True)
        return dict(paused=True)
    updates = {"init", "link", "adopt", "handoff", "save", "approve", "diff"}
    with hc.file_lock(STATE / "updates.lock") if op in updates else nullcontext():
        if op == "init":
            return init(args.clone)
        if op == "diff" and args.draft:
            terminals.authorize()
            require(not args.id)
            return Portfolio().draft()
        if op == "save":
            terminals.authorize()
            result = Portfolio().save(args.target, args.quote, args.retry)
            with state_lock():
                directives.Inbox(Portfolio())
            return result
        while True:
            try:
                with state_lock():
                    result = locked_command(args)
                break
            except wakeup.Retry:
                # Remote Codex wake shares its destination with local waits.
                # Revalidate the read and pause state after releasing both locks.
                time.sleep(.5)
    return result() if callable(result) else result


def locked_command(args):
    op = args.op
    if op == "handoff":
        root = None
        if args.action in ("start", "accept"):
            require(CONFIG.exists(), "not_initialized")
            config = load(CONFIG)
            home_check(config)
            root = config["home"]
        return terminals.handoff(args, root)
    if op in ("link", "open", "adopt"):
        require(CONFIG.exists(), "not_initialized")
    if op == "link":
        return link(load(CONFIG), args.id, args.clone)
    if op in ("open", "adopt"):
        config = load(CONFIG)
        home_check(config)
        return terminals.launch(config["home"], args.cli) if op == "open" else terminals.adopt(config["home"])
    if op != "policy":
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
    if op == "approve":
        result = portfolio.approve(args)
        directives.Inbox(Portfolio())
        return result
    directives.include_closing(portfolio)
    inbox = directives.Inbox(portfolio)
    if op == "show":
        if DIRECTIVE_ID.fullmatch(args.id):
            return find(inbox.items, args.id)
        p = portfolio.project(args.id)
        state, fingerprint, body = inbox.goal(args.id)
        if "goal_path" not in p:
            body = p["supplement"]
        return dict(goal_text=body if state == "ok" else None, supplement=p["supplement"],
                    goal_hash=fingerprint, directives=[directives.summary(d) for d in inbox.items
                                                       if d["project"] == args.id])
    if op == "seen":
        items = [find(inbox.items, key) for key in args.ids]
        require(all(d["state"] in directives.FINISHED for d in items), "transition")
        for item in items:
            item["seen"] = stamp()
            directives.save(item)
            acknowledge(item)
        return dict(seen=args.ids)
    if op == "cancel":
        item = find(inbox.items, args.id)
        if item["state"] == "sent":
            directives.move(item, "cancelled")
        else:
            require(item["state"] in directives.OPEN and text(args.quote), "transition")
            require(not Path(item["root"]).exists(), "clone_exists")
            item["note"] = args.quote
            directives.move(item, "failed")
            for q in directives.pending(item):
                directives.close(item, q, args.quote, "supervisor")
        directives.save(item)
        acknowledge(item)
        return item
    if op in ("answer", "escalate"):
        item, q = directives.question(inbox.items, args.id)
        if op == "escalate":
            require(not q.get("escalated") and not q.get("unattended"), "already_notified")
            q.update(escalated=stamp(), answerer="user")
            cards.event(q, "escalated", "supervisor", "supervisor", "escalate", q["escalated"])
            directives.save(item)
            acknowledge(item, q)
            return q
        require(args.by == "user" or item["project"] not in portfolio.closing, "closing")
        require(args.by == "user" or not PAUSE.exists(), "paused")
        reply = directives.answer(item, q, args, portfolio.policy)
        acknowledge(item, q)
        return reply
    if op in ("report", "note"):
        hours = portfolio.policy["report_hours"]
        if op == "note":
            return directives.report(inbox.items, hours, note=parse(args.file.read_text()))
        if args.done:
            return directives.report(inbox.items, hours, done=True)
        return directives.show_report(inbox.items, hours)
    p = portfolio.project(args.id)
    space = hc.Space(*hc.identity(p["root"], require_git=True))
    items = inbox.for_root(space.root)
    with space.space_lock():
        obs = terminals.Observation(space, items, portfolio.policy["unasked_minutes"])
        if op == "read":
            return obs.read()
        if op == "wake":
            require(not PAUSE.exists(), "paused")
            return obs.wake(args.turn)
        if op == "start":
            require(obs.state == "absent", "not_absent")
            require(not PAUSE.exists(), "paused")
            return terminals.start(space, llm.manager(wakeup.cli(terminals.caller())))
        require(args.id not in portfolio.closing, "closing")
        require(obs.state == "ready", "not_ready")
        goal, fingerprint, _ = inbox.goal(args.id)
        require(goal == "ok", goal)
        require(not PAUSE.exists(), "paused")
        item = directives.assign(dict(p, kind=args.kind), args.file.read_text(), args.condition,
                                 fingerprint,
                                 terminals.current(), obs.reference)
        acknowledge(item)
        return item


def manager_queries(space, portfolio, key, poll):
    # No global or space locks during network calls. Match results to the
    # precise PR incarnation, not just the directive ID.
    prs = []
    if poll:
        for path in directives.FILES.glob("*.json"):
            item = load(path)
            if (item["root"] == space.root and item["project"] == key
                    and item["state"] == "pr" and item.get("pr_state") != "merged"):
                prs.append(item)
    with ThreadPoolExecutor(max_workers=4) as pool:
        checks = {directives.pr_version(d): pool.submit(directives.check_pr, d) for d in prs}
        if not portfolio.error:
            portfolio.refresh(key)
        return {signature: future.result() for signature, future in checks.items()}


def stop_marker(space):
    return STATE / "receivers" / f"{space.sid}.{space.me}.stopped"


def manager_command(args, space, token, portfolio, observations):
    data = space.authorize()
    path = terminals.receiver(space)
    lease = load(path, {})
    if args.op == "stop":
        write(stop_marker(space), dict(ref=space.me))
        starting = stop_starting(space.me)
        if lease.get("ref") == space.me:
            if not terminals.waiter_alive(space, space.me):
                path.unlink(missing_ok=True)
            else:
                lease["stop"] = True
                write(path, lease)
                return lease, starting
        return {}, starting
    if args.op == "wait":
        require(CONFIG.exists(), "not_enrolled")
    key = next((key for key, p in portfolio.projects.items() if p["root"] == space.root), None)
    if not key and args.op == "list":
        return dict(enrolled=False, closing=False, directives=[])
    require(key, "not_enrolled")
    if args.op == "wait":
        if args.collect:
            if (stop_marker(space).exists() or space.me in args.pending.read_text().splitlines()
                    or (lease.get("ref") == space.me and lease.get("stop"))):
                return stopped()
        elif lease.get("token") == token and lease.get("stop"):
            return stopped()
        if not args.collect:
            require(lease.get("token") == token, "receiver_changed")
            if age(lease["at"]) >= 30:
                lease.update(at=stamp())
                write(path, lease)
    inbox = directives.Inbox(portfolio)
    items = inbox.for_root(space.root)
    if args.op == "list":
        return dict(enrolled=True, closing=key in portfolio.closing,
                    directives=[dict(directives.summary(d), pr_state=d.get("pr_state"), questions=d["questions"],
                                     carry_over=directives.carry_over(d, space.me))
                                for d in items if d["state"] in directives.OPEN])
    if args.op == "wait":
        available, members, pr_states, readings = observations
        busy = members is None or any(hc.status(t) in ("blocked", "error") or
                                      (t["labels"]["mgr.kind"] == "persona" and hc.status(t) == "working")
                                      for t in members)
        offered = (data.get("handoff") or {}).get("state") == "offered"
        if pr_states and not args.collect:
            lease["polled"] = stamp()
            write(path, lease)
        tracker = terminals.Unasked(space)
        manager = next((t for t in members or [] if hc.ref(t) == space.me), None)
        tracker.observe(items, manager, members, offered or args.answers, portfolio.policy["unasked_minutes"])
        # A queued turn collects exactly once. Preserve other events for the
        # next wait even when this poll observes a new PR outcome.
        reserved = args.collect and not args.answers and not offered and tracker.queued_for(space.me)
        result = inbox.poll(items, space, not args.answers and not offered and not busy,
                            available and not PAUSE.exists(), pr_states,
                            consume=not args.wake and not reserved, readings=readings)
        if reserved:
            return tracker.manager_event(space.me, wake=False, collect=True)
        if args.waiter and args.waiter.delay():
            return None
        if not result and not args.answers and not offered:
            result = tracker.manager_event(space.me, wake=args.wake, collect=args.collect)
        if args.collect and not result:
            return dict(event="none")
        if args.waiter and result:
            args.waiter.notify = True if result["event"] == "unattended" else unattended
            try:
                args.waiter.send(collect_instruction(args))
            except wakeup.Retry:
                # No message left the process. Let the next poll reserve it again.
                if result["event"] == "unasked":
                    tracker.cancel_queue()
                raise
        return result
    if args.op in ("answer", "withdraw", "keep", "receive"):
        answered = args.op == "receive" or (args.op == "withdraw" and args.answered)
        item, q = directives.question(items, args.id, answered=answered)
        if args.op == "receive":
            return directives.receive(item, q, space.me)
        if args.op != "answer":
            return directives.maintain(item, q, args)
        return directives.answer(item, q, args, portfolio.policy, space.me)
    item = find(items, args.id)
    if args.op == "show":
        return dict(item, verified=terminals.verified(item["supervisor_ref"]))
    if args.op == "ask":
        policy = dict(portfolio.policy, supervisor_answers=[]) if key in portfolio.closing else portfolio.policy
        require(args.scene != "merge_approval", "use_pr")
        if args.due is not None:
            raise hc.Failure("rejected", 1, cause="invalid", hint="--due は使えません。" + cards.DUE_HINT)
        card = cards.validate(args.file.read_text(), args.scene, target=args.target, terminals=args.terminal)
        refs = {ref: directives.snapshot(space.target(ref)) for ref in dict.fromkeys(card.get("terminals", []))}
        readings = {}
        if refs:
            for q in directives.pending(item):
                readings.update(observations.get(q["id"], {}))
            readings.update(refs)
        return directives.ask(item, args.scene, card, policy, terminals=refs, readings=readings)
    if item["state"] == "pr" and args.state == "accepted":
        require(not any(d["state"] in directives.ACTIVE for d in items), "busy")
    if args.state == "pr" and text(args.pr):
        repo = portfolio.project(key)["repo"]
        require(args.pr.lower().startswith(f"https://github.com/{repo.lower()}/pull/"))
    return directives.update(item, args, portfolio.policy)


def stopped():
    return dict(event="stopped", id=None, question_id=None)


def signals(space):
    # Atomic replacements change the inode or the containing directory's mtime.
    return [version(path) for path in (space.path, terminals.receiver(space), terminals.CURRENT,
                                      PAUSE, directives.FILES, CONFIG, APPROVALS)]


def stop_starting(ref):
    # Only the authenticated manager can request a stop. An address may
    # be reused, so the waiter checks the full ref after authentication.
    address = ref.split("@")[0]
    pids = set()
    for path in (STATE / "receivers").glob(address + ".*.starting"):
        with path.open("a") as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fd.write(ref + "\n")
                pids.add(int(path.name.split(".")[1]))
            else:
                path.unlink()  # The waiter died before registration.
    return pids


def unattended():
    try:
        return not terminals.supervisor()
    except hc.ERRORS:
        return True


def run_manager(args):
    if args.op != "wait":
        return manager_session(args, None)
    if not args.wake:
        return register_wait(args)
    args.waiter = wakeup.Wait(notify=unattended, defer=True)
    with args.waiter.monitor():
        result = register_wait(args)
    args.waiter.retryable = False
    args.waiter.confirm()
    if isinstance(result, hc.Failure):
        raise result
    return result


def register_wait(args):
    address = os.getenv("HC_TERMINAL_ID", "")
    require(hc.LOCAL_ADDRESS.fullmatch(address), "not_manager")
    folder = STATE / "receivers"
    folder.mkdir(mode=0o700, exist_ok=True, parents=True)
    pending = folder / f"{address}.{os.getpid()}.starting"
    with state_lock():
        fd = pending.open("w")
        fcntl.flock(fd, fcntl.LOCK_EX)
    with fd:
        try:
            if args.waiter:
                args.waiter.start()
            return manager_session(args, pending)
        finally:
            if pending.exists():
                with state_lock():
                    pending.unlink(missing_ok=True)


def manager_session(args, pending):
    space = hc.Space.current(with_title=False)
    args.space = space
    me = terminals.live(space.me)
    require(me and (args.waiter or hc.inside(me.get("pid"))), "not_manager")
    if args.waiter:
        require(args.waiter.ref == space.me, "identity")
    if args.op != "wait":
        with space.space_lock():
            space.authorize()
            wakeup.remember(space, me)
    if args.op == "list" and not CONFIG.exists():
        return dict(enrolled=False, closing=False, directives=[])
    if args.op != "wait":
        require(hc.identity(space.root)[1] == space.sid, "identity")
        if args.op == "answer":
            args.pr_checks = directives.answer_checks(args.id, space.root)
        return manager_loop(args, space)
    guard = terminals.guard_path(space, space.me)
    guard.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    path = terminals.receiver(space)
    token = uuid.uuid4().hex
    with guard.open("a") as fd:
        # Switch from the startup marker to the receiver under the same
        # lock used by stop. A null heartbeat keeps startup out of ready.
        while True:
            if args.waiter:
                args.waiter.retryable = True
            try:
                with state_lock(), space.space_lock():
                    if hc.record(space.path)["manager_ref"] != space.me or space.me in pending.read_text().splitlines():
                        return stopped()
                    if args.collect and stop_marker(space).exists():
                        return stopped()
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        require(False, "already_waiting")
                    wakeup.remember(space, me)
                    if args.collect:
                        args.pending = pending
                    else:
                        write(path, dict(token=token, ref=space.me, pid=os.getpid(), at=None, answers=args.answers))
                        pending.unlink()
                break
            except wakeup.Retry:
                while not args.waiter.retry():
                    if space.me in pending.read_text().splitlines():
                        return stopped()
            finally:
                if args.waiter:
                    args.waiter.retryable = False

        released = False

        def release():
            nonlocal released
            if load(path, {}).get("token") == token:
                path.unlink(missing_ok=True)
            fcntl.flock(fd, fcntl.LOCK_UN)
            released = True

        try:
            require(hc.identity(space.root)[1] == space.sid, "identity")
            if not args.waiter:
                return manager_loop(args, space, token, release)
            args.waiter.retryable = True
            try:
                return receiver_wait(args, space, token, release)
            finally:
                args.waiter.retryable = False
        finally:
            if not released:
                with state_lock():
                    release()


def wait_error(exc):
    return exc if isinstance(exc, hc.Failure) else hc.Failure(cause=type(exc).__name__)


def collect_instruction(args):
    mode = " --answers" if args.answers else ""
    return f"mgr-hc directive wait --collect{mode} を実行してください。"


def receiver_wait(args, space, token, release):
    waiter = args.waiter
    failure = None
    while True:
        try:
            if failure is None:
                try:
                    return manager_loop(args, space, token, release)
                except (hc.TerminalGone, wakeup.Retry):
                    raise
                except Exception as exc:
                    if waiter.before is not None:
                        raise
                    failure = wait_error(exc)
            with state_lock(), space.space_lock():
                lease = load(terminals.receiver(space), {})
                try:
                    manager = hc.record(space.path)["manager_ref"]
                except hc.ERRORS:
                    raise wakeup.Retry() from None
                if manager != space.me or lease.get("token") != token or lease.get("stop"):
                    return stopped()
                if not waiter.delay():
                    waiter.send(collect_instruction(args), failed=True)
                    release()
                    return failure
            time.sleep(1)
            waiter.checkpoint()
        except wakeup.Retry:
            while not waiter.retry():
                lease = load(terminals.receiver(space), {})
                if lease.get("stop") or lease.get("token") != token:
                    return stopped()


def prompt_reading(space, ref):
    try:
        t = terminals.live(ref)
        if t is None:
            return dict(finished=True)
        if space.owns(t):
            return directives.snapshot(t)
        return dict(identity_mismatch=True)
    except hc.Failure as exc:
        return dict(identity_mismatch=True) if exc.data.get("cause") == "identity" else None
    except hc.ERRORS:
        return None


def prompt_readings(space):
    readings = {}
    for item in directives.records():
        if item["root"] != space.root or item["state"] != "question":
            continue
        for q in directives.pending(item):
            if q["scene"] != "cli_prompt":
                continue
            current = readings[q["id"]] = {}
            for ref, start in q.get("terminals", {}).items():
                if start.get("ended"):
                    continue
                current[ref] = prompt_reading(space, ref)
    return readings


def prepare_manager(op, space, token, collect=False):
    portfolio = directives.include_closing(Portfolio())
    key = next((k for k, p in portfolio.projects.items() if p["root"] == space.root), None)
    if op not in ("wait", "list") or not key:
        return portfolio, None
    with state_lock(), space.space_lock():
        if op == "wait" and hc.record(space.path)["manager_ref"] != space.me:
            return portfolio, None
        space.authorize()
        path = terminals.receiver(space)
        lease = load(path, {})
        if op == "wait" and not collect:
            require(lease.get("token") == token, "receiver_changed")
            if lease["at"] is None:
                require(CONFIG.exists(), "not_enrolled")
                if not lease.get("stop"):
                    stop_marker(space).unlink(missing_ok=True)
                terminals.wait_started(space)
                if lease.get("answers"):
                    terminals.Unasked(space).interrupt()
                lease["at"] = stamp()
                write(path, lease)
            if lease.get("stop"):
                return portfolio, None
    poll = op == "wait" and (collect or age(lease.get("polled")) >= portfolio.policy["pr_poll_minutes"] * 60)
    states = manager_queries(space, portfolio, key, poll)
    if op == "list":
        return portfolio, None
    try:
        available = bool(terminals.supervisor())
    except hc.ERRORS:
        available = False
    readings = prompt_readings(space)
    try:
        members = space.members()
    except hc.ERRORS:
        if not readings:
            with state_lock():
                terminals.Unasked(space).interrupt(unknown=True)
            raise
        members = None
    return portfolio, (available, members, states, readings)


def confirm_stop(space, lease, pids):
    path = terminals.receiver(space)
    end = time.monotonic() + 10
    if lease:
        pids.add(lease["pid"])
    while pids:
        if time.monotonic() >= end:
            raise hc.Failure(cause="stop_timeout")
        # Zombies have exited and are waiting for their parent.
        proc = hc.execute("ps", "-axo", "pid=,stat=")
        if not proc.returncode:
            rows = (row.split() for row in proc.stdout.splitlines())
            pids.intersection_update(int(pid) for pid, state in rows if not state.startswith(b"Z"))
        if pids:
            time.sleep(.1)
    if lease:
        with state_lock():
            if load(path, {}).get("token") == lease["token"] and not terminals.waiter_alive(space, space.me):
                path.unlink(missing_ok=True)
    return stopped()


def manager_loop(args, space, token=None, release=None):
    path = terminals.receiver(space)
    while True:
        before = version(CONFIG), version(APPROVALS), version(terminals.CURRENT)
        try:
            portfolio, observations = (None, None) if args.op == "stop" else prepare_manager(
                args.op, space, token, args.collect)
            if args.op == "ask" and args.scene == "cli_prompt":
                # Read previously registered prompts outside the locks. The new
                # targets are checked again under lock before comparing turns.
                observations = prompt_readings(space)
        except (hc.Failure, json.JSONDecodeError) as exc:
            changed = isinstance(exc, hc.Failure) and exc.data.get("cause") == "changed"
            if args.op == "wait" and (changed or before[0] != version(CONFIG)):
                continue
            raise
        with state_lock(), space.space_lock():
            if args.op == "wait" and hc.record(space.path)["manager_ref"] != space.me:
                return stopped()
            if args.op != "stop" and before != (version(CONFIG), version(APPROVALS), version(terminals.CURRENT)):
                continue
            result = manager_command(args, space, token, portfolio, observations)
            # Let the queued turn acquire the receiver as soon as it can see the event.
            if args.waiter and args.waiter.before is not None:
                release()
            if result is None:
                delay = args.waiter.delay() if args.waiter else 0
                retry_at = time.monotonic() + delay if delay else float("inf")
                baseline = signals(space)
                heartbeat = load(path)["at"]
        if args.op == "stop":
            return confirm_stop(space, *result)
        if args.collect and result and result.get("event") == "none":
            wakeup.empty(space.me)
        if result is not None:
            return result
        while age(heartbeat) < 30 and signals(space) == baseline and time.monotonic() < retry_at:
            hc.checkpoint()
            time.sleep(1)


def watch_wait(args):
    waiter = wakeup.Wait()
    args.waiter = waiter
    failure = None
    with waiter.monitor(), wakeup.exclusive(waiter.ref):
        terminals.authorize()
        waiter.retryable = True
        while True:
            try:
                if failure is None:
                    try:
                        result = command(args)
                    except (hc.TerminalGone, wakeup.Retry):
                        raise
                    except Exception as exc:
                        if waiter.before is not None:
                            raise
                        failure = wait_error(exc)
                    else:
                        if result is not None:
                            break
                        for _ in range(20):
                            time.sleep(1)
                            waiter.checkpoint()
                        continue
                with state_lock():
                    try:
                        owner = terminals.current()
                    except hc.ERRORS:
                        raise wakeup.Retry() from None
                    if not owner:
                        raise wakeup.Retry()
                    if owner != waiter.ref:
                        raise failure
                    if not waiter.delay():
                        waiter.send("mgr-sup watch --collect を実行してください。", failed=True)
                        break
                time.sleep(1)
                waiter.checkpoint()
            except wakeup.Retry:
                while not waiter.retry():
                    try:
                        owner = terminals.current()
                    except hc.ERRORS:
                        continue
                    if owner and owner != waiter.ref:
                        require(False, "not_supervisor")
    waiter.retryable = False
    waiter.confirm()
    if failure:
        raise failure
    return result


def cli(argv, manager=False):
    os.umask(0o077)
    args = None
    started = time.monotonic()
    try:
        args = arguments(argv, manager)
        if args.op == "handoff" and args.action == "start":
            hc.DEADLINE = started + hc.DECISION
        if manager:
            result = run_manager(args)
        elif args.wake:
            result = watch_wait(args)
        else:
            while True:
                result = command(args)
                if result is not None:
                    break
                time.sleep(20)
        if manager:
            hc.add_answers(result, getattr(args, "space", None))
        if args.op == "inbox" and not args.json:
            print(result)
        else:
            print(json.dumps(result, ensure_ascii=False))
        return 0
    except hc.TerminalGone:
        print(json.dumps(dict(result="terminal_gone", cause="terminal_gone")))
        return 1
    except hc.ERRORS as e:
        failure = e if isinstance(e, hc.Failure) else hc.Failure(cause=type(e).__name__)
        failure.data.setdefault("cause", failure.data["result"])
        if manager:
            hc.add_answers(failure.data, getattr(args, "space", None))
        print(json.dumps(failure.data, ensure_ascii=False))
        if args and args.op == "handoff" and args.action == "start":
            return 1
        return failure.rc
