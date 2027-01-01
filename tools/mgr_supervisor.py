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
import mgr_web as web
import mgr_directives as directives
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
        for name in ("apply", "receive", "keep"):
            command = commands.add_parser(name)
            command.add_argument("id")
            command.add_argument("--rev", type=int, default=1)
        for name in ("list", "stop"):
            commands.add_parser(name)
        commands.add_parser("show").add_argument("id")
        direct = commands.add_parser("direct")
        direct.add_argument("--task", required=True)
        direct.add_argument("--file", type=Path, required=True)
        ask = commands.add_parser("ask")
        ask.add_argument("--rev", type=int, default=1)
        ask.add_argument("id")
        ask.add_argument("--scene", required=True)
        ask.add_argument("--title")
        ask.add_argument("--option", action="append", default=[])
        ask.add_argument("--target")
        ask.add_argument("--terminal", action="append", default=[])
        ask.add_argument("--no-screen", action="store_true")
        ask.add_argument("--due")
        ask.add_argument("--account")
        ask.add_argument("--replace")
        withdraw = commands.add_parser("withdraw")
        withdraw.add_argument("--rev", type=int, default=1)
        withdraw.add_argument("id")
        withdraw.add_argument("--answered", action="store_true")
        withdraw.add_argument("--reason", required=True)
        ask.add_argument("--file", type=Path, required=True)
        update = commands.add_parser("update")
        update.add_argument("id")
        update.add_argument("--state", required=True)
        for name in ("task", "pr", "sha", "note", "decisions", "issue", "title", "account"):
            update.add_argument("--" + name)
    else:
        handoff = commands.add_parser("handoff").add_subparsers(dest="action", required=True)
        handoff.add_parser("start").add_argument("--file", type=Path, required=True)
        handoff.add_parser("reject").add_argument("--reason", required=True)
        for name in ("show", "accept", "cancel", "status", "close"):
            handoff.add_parser(name)
        commands.add_parser("inbox").add_argument("number", nargs="?")
        commands.add_parser("open").add_argument("--cli", choices=("claude", "codex"), default="claude")
        commands.add_parser("status").add_argument("--after-work", action="store_true")
        for name in ("adopt", "policy", "pause", "resume"):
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
        save.add_argument("--learned", action="store_true")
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
        screen = commands.add_parser("web")
        screen.add_argument("--rev", type=int, default=1)
        screen.add_argument("action", nargs="?", choices=("start", "stop", "serve", "reply"))
        screen.add_argument("number", nargs="?", type=int)
        screen.add_argument("--file", type=Path)
        correct = commands.add_parser("correct")
        correct.add_argument("--rev", type=int, default=1)
        correct.add_argument("id")
        correct.add_argument("--file", type=Path, required=True)
        escalate = commands.add_parser("escalate")
        escalate.add_argument("--rev", type=int, default=1)
        escalate.add_argument("id")
        escalate.add_argument("--file", type=Path)
        for name in ("read", "start", "show"):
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
        report = commands.add_parser("report")
        delivery = report.add_mutually_exclusive_group()
        delivery.add_argument("--done", action="store_true")
        delivery.add_argument("--daily", type=int)
        report.add_argument("--file", type=Path)
    answer = commands.add_parser("answer")
    answer.add_argument("id")
    answer.add_argument("--rev", type=int, default=1)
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


def observe_all(watch, *, waiter=None, collect=False, after_work=False):
    if watch:
        terminals.authorize()
        web.ensure_running()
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
            inbox = directives.Inbox(portfolio)
            trackers = {}
            data = status(portfolio, inbox, samples, count, rates, trackers, after_work)
            if data is None:
                continue
            if watch:
                terminals.authorize()
                data["changes"] = changes(data, consume=not waiter)
                data["changes"].extend(web.messages.alerts(consume=not waiter))
                data["changes"].extend(answer_alerts(inbox, consume=not waiter))
                data["changes"].extend(note_alerts(inbox, consume=not waiter))
                for key, obs in trackers.items():
                    event = obs.supervisor_event(key, consume=not waiter)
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


def answer_alerts(inbox, *, consume):
    threshold = inbox.portfolio.policy["answer_wait_minutes"] * 60
    for item in inbox.items:
        for q in directives.outstanding([item]) + directives.corrections_waiting([item]):
            if not q.get("waiting_notified") and age(q.get("answer", q)["at"]) >= threshold:
                if consume:
                    q["waiting_notified"] = stamp()
                    directives.save(item)
                change = {"project": item["project"], "kind": "answer_waiting", "from": None, "to": q["id"]}
                if "answer" in q and directives.held(item):
                    change["held"] = True
                yield change


def note_alerts(inbox, *, consume):
    for item in inbox.items:
        if item.get("note_unseen"):
            if consume:
                item.pop("note_unseen")
                directives.save(item)
            yield {"project": item["project"], "kind": "note", "from": None, "to": item["id"]}


def status(portfolio, inbox, samples, count, rates, trackers, after_work):
    projects = []
    for key, project in portfolio.projects.items():
        root = project["root"]
        items = [d for d in inbox.for_root(root) if d["state"] in directives.OPEN]
        state, since, manager, working = "unknown", None, None, None
        app = "unknown"
        can_wake = wake_failed = assignable = False
        try:
            space, marker, sample = samples[key]
            with space.space_lock():
                if marker != version(space.path):
                    return None
                if sample is None:
                    terminals.Unasked(space).interrupt(unknown=True)
                    require(False, "unknown")
                obs = terminals.Observation(space, items, portfolio.policy["unasked_minutes"], sample)
                trackers[key] = obs
            state, since, manager, working = obs.state, obs.data["since"], obs.reference, obs.working
            app = wakeup.cli(obs.manager)
            can_wake, wake_failed, assignable = obs.can_wake, obs.wake_failed, obs.assignable
        except hc.ERRORS:
            pass
        fetch = load(STATE / "fetch" / (key + ".json"), {})
        goal, goal_hash, _ = inbox.goal(key)
        projects.append(dict(id=key, cli=app, root=root, state=state, assignable=assignable, since=since,
                             manager=manager, wake_allowed=can_wake,
                             wake_failed=wake_failed, working_terminals=working,
                             task_counts=task_counts(root), goal=goal, goal_hash=goal_hash,
                             goal_fetched_at=fetch.get("at"), goal_error=fetch.get("error"),
                             closing=key in portfolio.closing,
                             unasked=trackers[key].unasked.summary() if key in trackers else None,
                             stalled=trackers[key].stalled() if key in trackers else None,
                             answers_waiting=[q["id"] for q in directives.outstanding(items) + directives.corrections_waiting(items)],
                             answers_held=[q["id"] for q in directives.outstanding(filter(directives.held, items))],
                             directives=[directives.summary(d) for d in items],
                             questions=[q for d in items for q in directives.pending(d)]))
    report = directives.report(inbox.items, portfolio.policy["report_hours"])
    report.pop("decisions")
    waiting = [dict(project=p["id"], manager=p["manager"], question=q)
               for p in projects for q in p["questions"] if q["answerer"] == "user"]
    try:
        launch = llm.manager(wakeup.cli(terminals.supervisor()))
    except hc.Failure as exc:
        launch = exc.data
    handoff = terminals.handoff_status(portfolio.policy["handoff_minutes"] if after_work else None)
    return dict(web=web.messages.waiting(), handoff=handoff, manager_launch=launch, projects=projects, waiting_user=waiting,
                paused=PAUSE.exists(), policy_error=portfolio.error,
                usage=rates, home=portfolio.home(), report=report, live_terminals=count,
                finished=[directives.summary(d) for d in inbox.items
                          if d["state"] in directives.FINISHED and not d.get("seen")])


def question_state(q):
    state = [q["answerer"], q.get("escalated"), q.get("unattended")]
    if "rev" in q:
        state.append(q["rev"])
    return state


def acknowledge(item, question=None):
    # Leave other changes pending, including concurrent manager responses.
    previous = load(WATCH, {})
    project = previous.setdefault(item["project"], {})
    if item["state"] == "cancelled" or item.get("seen"):
        project.pop(item["id"], None)
    else:
        project[item["id"]] = item["state"]
    if (item["state"] == "cancelled" and project.get("state") == "in_progress"
            and not directives.occupying(d for d in directives.records() if d["root"] == item["root"])):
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


def show_inbox(inbox, number):
    groups = {"判断": [], "作業": []}
    for n, project, q in inbox.user_questions():
        title = q.get("title") or " ".join(q["body"].splitlines())[:40]
        heading = f"{n}　{project}　{title}"
        if "rev" in q:
            heading += f'　第{q["rev"]}版'
        options = q.get("options", {})
        legacy = "title" not in q and q["scene"] != "cli_prompt" and not q.get("github_only")
        decision = bool(options) or legacy
        if number is None:
            hours, minutes = divmod(max(0, int(age(q["at"]) // 60)), 60)
            elapsed = (f"{hours}時間" if hours else "") + f"{minutes}分"
            groups["判断" if decision else "作業"].append(f"{heading}　{elapsed}")
        elif str(n) == number:
            lines = [heading, q["body"]]
            if q.get("account"):
                lines.append(f'実行するアカウント　{q["account"]}')
            if q.get("prompt"):
                lines.extend(["確認画面の文", q["prompt"]["text"]])
            lines.extend(f"{letter}　{label}" for letter, label in options.items())
            lines.extend(f"{key}　{q[key]}" for key in ("target", "due") if q.get(key))
            if q["scene"] == "cli_prompt":
                lines.append(directives.prompt_guide(q))
            elif q.get("github_only"):
                lines.append("GitHub でのみ操作してください")
            else:
                reply = "a" if options else "済んだ"
                if legacy:
                    reply = "に続けて言葉で回答"
                lines.append(f"答え方　{n} {reply}")
            return "\n".join(lines)
    require(number is None, "not_found")
    return "\n".join(line for name, rows in groups.items() for line in [f"{name} {len(rows)}件", *rows])


def command(args):
    op = args.op
    if op == "handoff" and args.action == "close":
        return terminals.close_handoff()
    if op == "web":
        if args.action in (None, "reply"):
            with state_lock():
                terminals.authorize()
                return web.messages.command(args)
        require(args.number is None and args.file is None)
        return web.command(args.action)
    if op == "inbox":
        with state_lock():
            return show_inbox(directives.Inbox(directives.include_closing(Portfolio())), args.number)
    if op == "status":
        return observe_all(False, after_work=args.after_work)
    if op == "watch":
        return observe_all(True, waiter=args.waiter, collect=args.collect)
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
            result = Portfolio().save(args.target, args.quote, args.retry, args.learned)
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
    if op == "adopt":
        web.ensure_running()
    return result() if callable(result) else result


def locked_command(args):
    op = args.op
    if op == "handoff" and args.action not in ("start", "accept"):
        return terminals.handoff(args)
    if op in ("link", "open", "adopt", "handoff"):
        require(CONFIG.exists(), "not_initialized")
        config = load(CONFIG)
        if op == "link":
            return link(config, args.id, args.clone)
        home_check(config)
        if op == "handoff":
            return terminals.handoff(args, config["home"])
        return terminals.launch(config["home"], args.cli) if op == "open" else terminals.adopt(config["home"])
    if op != "policy":
        terminals.authorize()
    if op == "correct":
        # Append to the stored record without projecting policy changes onto pending questions.
        if args.id.isdecimal():
            item, q = directives.question(directives.records(), args.id, answered=True)
            directives.check_rev(q, args.rev)
        else:
            item, q = find(directives.records(), args.id), None
        result = directives.correct(item, q, parse(args.file.read_text()))
        try:
            result["wait_outdated"] = terminals.outdated(hc.Space(*hc.identity(item["root"], require_git=True)))
        except hc.ERRORS:
            result["wait_outdated"] = None
        return result
    if op == "resume":
        PAUSE.unlink(missing_ok=True)
        return dict(paused=False)
    if op in ("assign", "wake", "start") or (op == "answer" and args.by == "supervisor"):
        require(not PAUSE.exists(), "paused")
    portfolio = Portfolio()
    if op == "policy":
        return dict(values=portfolio.policy, changes=portfolio.changes, instructions=portfolio.instructions,
                    learned=portfolio.learned, policy_error=portfolio.error)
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
        directives.check_rev(q, args.rev)
        if op == "escalate":
            require(args.file or not (q.get("escalated") or q.get("unattended")), "already_notified")
            if args.file:
                note = args.file.read_text(encoding="utf-8")
                require(text(note))
                q["web_note"] = note
            q.update(escalated=stamp(), answerer="user")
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
        require((args.daily is not None) == (args.file is not None))
        if args.daily is not None:
            return web.messages.publish(inbox, hours, args.daily, args.file.read_text(encoding="utf-8"))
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
        require(obs.assignable, "not_ready")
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
    if args.op == "direct":
        require(key not in portfolio.closing, "closing")
        require((data.get("handoff") or {}).get("state") != "offered", "offered")
        supervisor = terminals.current()
        require(supervisor, "no_supervisor")
        task = args.task
        require(text(task) and len(task) <= 180 and task.splitlines() == [task])
        for item in items:
            if item["kind"] == "direct" and item["task"] == task and item["state"] in directives.OPEN:
                return item
        return directives.assign(dict(portfolio.project(key), kind="direct"), args.file.read_text(),
                                 "直接の仕事 " + task, None, supervisor, space.me, task=task)
    if args.op == "list":
        return dict(enrolled=True, closing=key in portfolio.closing,
                    directives=[dict(directives.summary(d), pr_state=d.get("pr_state"), questions=d["questions"],
                                     corrections=d.get("corrections", []), carry_over=directives.carry_over(d, space.me))
                                for d in items if d["state"] in directives.OPEN])
    if args.op == "wait":
        available, members, pr_states, readings = observations
        parallel = any(d["state"] != "sent" for d in directives.occupying(items))
        busy = members is None or any(hc.status(t) in ("blocked", "error") or
                                      (not parallel and t["labels"]["mgr.kind"] == "persona"
                                       and hc.status(t) == "working") for t in members)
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
    if args.op == "apply":
        require((data.get("handoff") or {}).get("state") != "offered", "offered")
        item = find(items, args.id.rsplit("-Q", 1)[0])
        q = find(item["questions"], args.id)
        directives.check_rev(q, args.rev)
        directives.check_prompt(item, q, space)
        return item, q
    if args.op == "receive" and "-C" in args.id:
        item = find(items, args.id.rsplit("-C", 1)[0])
        return directives.receive_correction(item, find(item.get("corrections", []), args.id), space.me)
    if args.op in ("answer", "withdraw", "keep", "receive"):
        answered = args.op == "receive" or (args.op == "withdraw" and args.answered)
        item, q = directives.question(items, args.id, answered=answered)
        directives.check_rev(q, args.rev)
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
        require(bool(args.terminal) == (args.scene == "cli_prompt"))
        require(not args.no_screen or args.terminal)
        targets = {ref: space.target(ref) for ref in dict.fromkeys(args.terminal)}
        refs = {ref: directives.snapshot(t) for ref, t in targets.items()}
        prompt = None
        if len(targets) == 1 and not args.no_screen:
            ref, = targets
            prompt = directives.capture(space, ref, targets[ref])
        return directives.ask(item, args.scene, args.file.read_text(), args.target, policy,
                              inbox.next_number, args.title, args.option, terminals=refs, due=args.due, prompt=prompt,
                              account=args.account, replace=args.replace, rev=args.rev)
    if args.state == "pr" and text(args.pr):
        repo = portfolio.project(key)["repo"]
        require(args.pr.lower().startswith(f"https://github.com/{repo.lower()}/pull/"))
    return directives.update(item, args, inbox)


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
                        if terminals.outdated(space):
                            raise hc.Failure("rejected", 1, cause="outdated_wait",
                                             hint="mgr-hc directive stop 後に待機を張り直してください")
                        require(False, "already_waiting")
                    wakeup.remember(space, me)
                    if args.collect:
                        args.pending = pending
                    else:
                        write(path, dict(token=token, ref=space.me, pid=os.getpid(), at=None,
                                         code=terminals.CODE, answers=args.answers))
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


def prompt_readings(space):
    readings = {}
    for item in directives.records():
        if item["root"] != space.root or item["state"] != "question":
            continue
        for q in directives.pending(item):
            if q["scene"] != "cli_prompt":
                continue
            current = readings[q["id"], q.get("rev", 1)] = {}
            for ref, start in q.get("terminals", {}).items():
                if start.get("ended"):
                    continue
                try:
                    t = terminals.live(ref)
                    if t is None:
                        current[ref] = dict(finished=True)
                    elif space.owns(t):
                        current[ref] = directives.snapshot(t)
                    else:
                        current[ref] = dict(identity_mismatch=True)
                except hc.Failure as exc:
                    current[ref] = dict(identity_mismatch=True) if exc.data.get("cause") == "identity" else None
                except hc.ERRORS:
                    current[ref] = None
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
        if args.op == "apply":
            return directives.apply_prompt(*result, space)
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
        print(result if args.op == "inbox" else json.dumps(result, ensure_ascii=False))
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
