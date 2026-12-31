"""Directive transitions. Callers hold the supervisor lock and authorize the actor."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import re

import mgr_hc as hc
import mgr_inbox as cards
from mgr_portfolio import MAIN, STATE, SCENES, FIXED, age, git, load, parse, require, revision, stamp, text, write

FILES = STATE / "directives"
ACTIVE = {"sent", "received", "accepted", "question"}
OPEN = ACTIVE | {"pr"}
FINISHED = {"done", "failed", "declined", "expired"}
DECISIONS = STATE / "decisions.json"
FIELDS = ("what", "why", "impact", "revert")


def summary(item):
    keys = ("id", "project", "state", "kind", "condition", "task", "issue", "pr", "note")
    return dict({k: item.get(k) for k in keys}, since=item["history"][-1]["at"])


def records():
    for path in sorted(FILES.glob("*.json")):
        item = load(path)
        require(path.stem == item["id"])
        # Older records retain the merged outcome after returning to accepted.
        if item["state"] in ("accepted", "question") and item.get("pr_state") == "merged":
            item.setdefault("last_merged_step", item.get("last_update_step", 0) - 1)
        yield item


def include_closing(portfolio):
    for d in records():
        if d["state"] not in OPEN or d["state"] == "sent":
            continue
        key = d["project"]
        project = portfolio.projects.get(key, {})
        if project.get("root") == d["root"] and project.get("repo") == d.get("repo"):
            continue
        # Keep the old receiver addressable until all its work is finished.
        portfolio.closing.add(key)
        portfolio.projects[key] = dict(id=key, root=d["root"], repo=d["repo"], supplement=None)
    return portfolio


def missing_fields(obj, names):
    return [k for k in names if not isinstance(obj, dict) or not text(obj.get(k))]


def fields(obj, names):
    missing = missing_fields(obj, names)
    if missing:
        raise hc.Failure("rejected", 1, cause="invalid", missing=missing)
    return {k: obj[k] for k in names}


def save(item):
    require(re.fullmatch(r"D-\d{8}-\d+", item["id"]))
    questions = [q if "kind" in q else {k: v for k, v in q.items() if k != "number"}
                 for q in item["questions"]]
    write(FILES / (item["id"] + ".json"), dict(item, questions=questions))


def move(item, state):
    item["history"].append(dict(state=state, at=stamp()))
    item["state"] = state


def assign(project, body, condition, goal_hash, supervisor, manager):
    fields(dict(body=body, condition=condition), ("body", "condition"))
    require(len(condition) <= 200 and condition.splitlines() == [condition])
    prefix = datetime.now().strftime("D-%Y%m%d-")
    number = max((int(f.stem[len(prefix):]) for f in FILES.glob(prefix + "*.json")), default=0) + 1
    item = dict(id=prefix + f"{number:03d}", project=project["id"], repo=project["repo"], root=project["root"],
                condition=condition, goal_hash=goal_hash, kind=project["kind"], body=body,
                supervisor_ref=supervisor, receiver_ref=manager, task=None, issue=None,
                pr=None, note=None, decisions=[], questions=[], history=[])
    move(item, "sent")
    save(item)
    return item


CARD_FIELDS = ("title", "kind", "background", "case", "now", "options", "recommend", "option_note",
               "steps", "effects", "done_when", "if_not_done", "if_ignored", "blocks", "blocked",
               "due", "lapse", "related", "links")


def existing(q, card):
    changed = [key for key in CARD_FIELDS if q.get(key) != card.get(key)]
    if changed:
        hint = f'mgr-hc directive withdraw {q["number"]} --reason <理由> の後、'
        if q["scene"] == "merge_approval":
            hint += "accepted に戻してから update --state pr で登録し直してください。"
        else:
            hint += "ask で登録し直してください。"
        raise hc.Failure("rejected", 1, cause="content_changed", number=q["number"], changed=changed, hint=hint)
    return dict(registration(q), existing=True)


def refresh_prompts(item, readings):
    # Registration can use definitive observations only. Leave the two-poll
    # status check and its candidate untouched for the regular waiter.
    changed = False
    for q in pending(item):
        if q["scene"] != "cli_prompt" or not q.get("terminals"):
            continue
        for ref in cards.active_terminals(q):
            current = readings.get(ref) or {}
            start = q["terminals"][ref]
            if current.get("finished") or current.get("turn", -1) > start["turn"]:
                start["ended"] = True
                changed = True
        if not cards.active_terminals(q):
            close(item, q, "cli_prompt")
            q["notify_closed"] = True
            changed = True
    if changed:
        save(item)


def ask(item, scene, card, policy, *, github_only=False, terminals=None, readings=None):
    merge = scene == "merge_approval"
    require(scene in SCENES | FIXED)
    require(item["state"] in ({"pr"} if merge else {"accepted", "question"}), "transition")
    target = card.get("target")
    refs = set(terminals or ())
    if refs:
        refresh_prompts(item, readings or {})
    for q in pending(item):
        previous = set(cards.active_terminals(q))
        if (q["scene"], q.get("target"), q.get("title"), previous) == (scene, target, card["title"], refs):
            return existing(q, card)
        if previous & refs:
            raise hc.Failure("rejected", 1, cause="terminal_registered", number=q["number"],
                             terminals=sorted(previous & refs),
                             hint="重ならない端末だけを登録するか、古い件を取り下げてください。")
    number = cards.number_questions(records())
    qid = f'{item["id"]}-Q{len(item["questions"])+1}'
    q = dict(card, id=qid, number=number, rev=1, scene=scene, target=target,
             answer=None, at=stamp(), github_only=github_only,
             answerer="supervisor" if scene in policy["supervisor_answers"] else "user")
    if terminals:
        q["terminals"] = terminals
    cards.event(q, "asked", "manager", "manager", scene, q["at"])
    item["questions"].append(q)
    if not merge and item["state"] == "accepted":
        move(item, "question")
    save(item)
    return registration(q)


def registration(q):
    return dict(question_id=q["id"], number=q["number"], rev=q["rev"], answerer=q["answerer"])


def pending(item):
    return [q for q in item["questions"] if not q["answer"] and not q.get("closed")]


def waiting(q):
    # A legacy delivery has no proof of receipt. Reconcile its history
    # separately instead of presenting it as a new answer.
    return (bool(q["answer"]) and not q.get("closed") and not q.get("received_at")
            and ("received_at" in q or not q.get("delivered")))


def outstanding(items):
    return [q for d in items if d["state"] in OPEN for q in d["questions"] if waiting(q)]


def held(item):
    return item.get("pr_notice") == "unverified_close"


def awaiting_execution(item, q):
    # Only an explicit update ends this interval. Asking or resolving
    # another question also appends history, but does not finish the work.
    return q["received_step"] >= item.get("last_update_step", 0)


def approval(q):
    choice = (q.get("answer") or {}).get("choice")
    return (q.get("target") and q.get("kind") != "action" and choice != "other"
            and (q["scene"] != "merge_approval" or choice in (None, "a")))


def author_state(item, q):
    """Non-pending author questions, with the end of their last waiting interval."""
    answer = q.get("answer")
    if q.get("answerer", "user") != "user" or (answer and answer.get("by") == "supervisor"):
        return None, None
    if q.get("closed"):
        at = q["closed"] if isinstance(q["closed"], str) else item["history"][-1]["at"]
        return ("closed" if q["closed_by"] == "system" else "withdrawn"), at
    if not answer:
        return None, None
    if item["state"] in OPEN:
        if waiting(q):
            return "unreceived", None
        if not q.get("received_at"):
            return "unknown", None
        if approval(q) and awaiting_execution(item, q):
            return "execution", None
    updated = next((e["at"] for e in q.get("events", []) if e["event"] == "updated"), None)
    return "done", updated or q.get("received_at") or item["history"][-1]["at"]


def carry_over(item, manager):
    return any(approval(q) and not q.get("closed") and q.get("received_at")
               and q["received_by"] != manager and awaiting_execution(item, q)
               for q in item["questions"])


def record_receipt(item, q, manager):
    q.update(delivered=True, received_at=stamp(), received_by=manager, received_step=len(item["history"]))
    cards.event(q, "received", "manager", "manager", "receive", q["received_at"])


def receive(item, q, manager):
    if not q.get("received_at"):
        require(item["state"] in OPEN, "transition")
        require(not held(item), "answer_held")
        record_receipt(item, q, manager)
        save(item)
    return dict(id=item["id"], question_id=q["id"], received_at=q["received_at"], received_by=q["received_by"])


def question(items, key, *, answered=False):
    for item in items:
        for q in item["questions"]:
            if key in (q["id"], q.get("number")):
                require(not q.get("closed"), "closed")
                if answered:
                    require(q["answer"], "unanswered")
                else:
                    require(q in pending(item) and item["state"] in ("question", "pr"), "answered")
                return item, q
    require(False, "not_found")


def close(item, q, reason, by="system"):
    q.update(closed=stamp(), reason=reason, closed_by=by)
    cards.event(q, "closed" if by == "system" else "withdrawn", by, by, reason, q["closed"])
    if item["state"] == "question" and not pending(item):
        move(item, "accepted")


def merged_pr(item):
    return "merged" in (item.get("pr_state"), item.get("pr_notice"))


def maintain(item, q, args):
    result = dict(id=item["id"], question_id=q["id"])
    if args.op == "withdraw":
        require(text(args.reason))
        if q["answer"]:
            require(item["state"] in OPEN and not (item["state"] == "pr" and merged_pr(item)), "transition")
            if q.get("received_at") and not awaiting_execution(item, q):
                require(q["received_step"] > item.get("last_merged_step", -1), "transition")
                result["after_update"] = q["after_update"] = True
        close(item, q, args.reason, "manager")
        if q.get("after_update"):
            q["events"][-1]["after_update"] = True
    else:
        require(q.get("recheck"), "not_due")
        require(q["recheck"].get("delivered"), "not_delivered")
        cards.event(q, "kept", "manager", "manager", q["recheck"]["reason"])
        q.pop("age_notified", None)
        q.setdefault("checks", []).append(dict(q.pop("recheck"), kept=stamp()))
    save(item)
    return dict(result, state=item["state"])


def decision(data, project, by, pr=None):
    return dict(**fields(data, FIELDS), project=project, by=by, pr=pr, at=stamp())


def answer(item, q, args, policy, manager=None):
    by = "user" if manager else args.by
    data = parse(args.file.read_text())
    require(isinstance(data, dict))
    structured = "kind" in q
    skip = structured and by == "user" and data.get("choice") == "skip"
    require(skip or not q.get("github_only"), "github_only")
    require(skip or q["scene"] != "cli_prompt", "local_only")
    require(q["scene"] != "merge_approval" or item["state"] == "pr", "use_pr")
    if by == "supervisor":
        require(q["scene"] in SCENES and q["scene"] in policy["supervisor_answers"]
                and not q.get("escalated") and not q.get("unattended"), "not_allowed")
    required = ("why", "impact", "revert") if by == "supervisor" else ("quote",)
    if structured:
        missing = [key for key in ("choice", "rev") if key not in data] + missing_fields(data, required)
        if missing:
            raise hc.Failure("rejected", 1, cause="invalid", missing=missing)
        values = cards.selection(q, data)
        values.update(fields(data, required))
        what = f'{q["title"]}: {values["choice"]} {values["label"]}'
    else:
        values = fields(data, ("text", *required))
        what = values["text"]
    if by == "user":
        cards.match_quote(q, values["quote"], values.get("choice"))
    if item["state"] == "pr":
        status = args.pr_checks.get(pr_version(item))
        if not status:
            observe_questions(item, args.pr_checks, {})
            require(False, "pr_unknown")
        if status != "open":
            observe_pr(item, status)
            require(False, "closed")
    if by == "supervisor":
        item["decisions"].append(decision(dict(values, what=what), item["project"], by))
        values["quote"] = None
    via = "manager" if manager else "supervisor"
    q["answer"] = dict(values, by=by, at=stamp(), direct=bool(manager), via=via,
                       number=q["number"], rev=q.get("rev", 1))
    cards.event(q, "answered", by, via, values["text"], q["answer"]["at"])
    if by == "user":
        q["answerer"] = "user"
    q["received_at"] = None
    if item["state"] == "question" and not pending(item):
        move(item, "accepted")
    if manager:
        record_receipt(item, q, manager)
    save(item)
    return dict(id=item["id"], question_id=q["id"], answer=q["answer"])


def merge_card(raw, target, github_only):
    if not raw.lstrip().startswith(("{", "[")):
        try:
            raw = Path(raw).read_text()
        except OSError:
            raise hc.Failure("rejected", 1, cause="invalid", hint=cards.SHAPE)
    return cards.validate(raw, "merge_approval", target=target, github_only=github_only)


def update(item, args, policy):
    transitions = {"received": {"accepted", "declined"}, "accepted": {"done", "failed", "pr"},
                   "pr": {"done", "failed", "accepted"}}
    state = args.state
    if state == item["state"] == "pr" and pending(item):
        q = pending(item)[0]
        if (q.get("kind") and args.pr == item["pr"] and text(args.card) and text(args.sha)
                and re.fullmatch("[0-9a-fA-F]{7,64}", args.sha)
                and revision(item["root"], args.sha) == item["sha"]):
            card = merge_card(args.card, q["target"], q["github_only"])
            return dict(item, **existing(q, card), hint="再登録のため --note、--decisions、--issue は保存していません。")
    if state in ("pr", "done", "failed") and pending(item):
        raise hc.Failure("rejected", 1, cause="question_open", questions=pending(item),
                         hint="mgr-hc directive withdraw <質問ID> --reason <理由>")
    require(state in transitions.get(item["state"], set()), "transition")
    if state in ("done", "failed") or (item["state"] == "pr" and state == "accepted"):
        ids = cards.answer_numbers(outstanding([item]))
        if ids:
            hint = ("回答は保留中です。受付を維持し、PR の再照会結果を待ってください。"
                    if held(item) else "mgr-hc directive receive <質問ID>")
            raise hc.Failure("rejected", 1, cause="answers_waiting", question_ids=ids, hint=hint)
    required = {"accepted": ("task",), "declined": ("note",), "pr": ("pr", "sha", "decisions", "card"),
                "done": ("note", "decisions"), "failed": ("note", "decisions")}[state]
    missing = missing_fields(vars(args), required)
    entries = []
    if "decisions" in required and text(args.decisions):
        raw = args.decisions
        data = parse(raw if raw.lstrip().startswith(("[", "{")) else Path(raw).read_text())
        entries = data if isinstance(data, list) else [data]
        absent = {key for entry in entries for key in missing_fields(entry, FIELDS)}
        missing.extend(key for key in FIELDS if key in absent)
    if missing:
        raise hc.Failure("rejected", 1, cause="invalid", missing=missing)
    if args.issue is not None:
        require(state in ("accepted", "pr", "done", "failed") and re.fullmatch(
            re.escape("https://github.com/" + item["repo"]) + r"/issues/[1-9][0-9]*", args.issue, re.I))
        item["issue"] = args.issue
    if state == "accepted":
        item["task"] = args.task
        if item["state"] == "pr":
            if merged_pr(item):
                # Subsequent work may open another PR and clear pr_state.
                item["last_merged_step"] = len(item["history"])
            item.pop("pr_notice", None)
            item.pop("answer_held", None)
            for q in item["questions"]:
                q.pop("notify_closed", None)
    if state == "pr":
        require(text(args.pr) and re.fullmatch(r"https://github\.com/[^/]+/[^/]+/pull/[0-9]+", args.pr)
                and text(args.sha) and re.fullmatch("[0-9a-fA-F]{7,64}", args.sha))
        sha = revision(item["root"], args.sha)
        require(sha and sha.startswith(args.sha.lower()), "missing_sha")
        changes = git(item["root"], "diff", "--no-renames", "--name-only", "-z", MAIN + "..." + sha, "--")
        github_only = "mgr_prompts/settings.yaml" in changes.split("\0")
        card = merge_card(args.card, args.pr + " " + sha, github_only)
        item.update(pr=args.pr, sha=sha)
        item.pop("pr_state", None)
        item.pop("pr_notice", None)
    for entry in entries:
        item["decisions"].append(decision(entry, item["project"], "manager", item["pr"]))
    for q in pending(item):
        close(item, q, "accepted", "manager")
    item["note"] = args.note
    for q in item["questions"]:
        if q.get("received_at") and approval(q) and not q.get("closed") and awaiting_execution(item, q):
            cards.event(q, "updated", "manager", "manager", state)
    move(item, state)
    item["last_update_step"] = len(item["history"])
    if state == "pr":
        result = ask(item, "merge_approval", card, policy, github_only=github_only)
        return dict(item, **result)
    else:
        save(item)
    return item


NO_NOTE = object()


def report(items, hours, done=False, note=NO_NOTE):
    book = load(DECISIONS, dict(notes=[], reported=[], since=stamp()))
    if note is not NO_NOTE:
        values = fields(note, (*FIELDS, "project"))
        book["notes"].append(decision(values, values["project"], "supervisor"))
    rows = []
    for key, entries, pr in [("note", book["notes"], None)] + [
            (d["id"], d["decisions"], d.get("pr")) for d in items]:
        for i, entry in enumerate(entries):
            uid = f"{key}/{i}"
            if uid not in book["reported"]:
                rows.append(dict(entry, id=uid, pr=entry.get("pr") or pr))
    if done:
        book["reported"].extend(row["id"] for row in rows if row["id"] in book.get("shown", []))
        book.update(since=stamp(), shown=[])
        rows = [row for row in rows if row["id"] not in book["reported"]]
    if done or note is not NO_NOTE or not DECISIONS.exists():
        write(DECISIONS, book)
    return dict(decisions=rows, pending=len(rows), due=bool(rows and age(book["since"]) >= hours * 3600))


def show_report(items, hours):
    summary = report(items, hours)
    book = load(DECISIONS)
    book["shown"] = [d["id"] for d in summary["decisions"]]
    write(DECISIONS, book)
    return summary


def pr_version(item):
    return (item["id"], item["root"], item["pr"], item["sha"], item["history"][-1]["at"], len(item["questions"]))


def check_pr(item):
    try:
        status = hc.request("gh", "pr", "view", item["pr"], "--json", "state,headRefOid")
        state = status["state"].lower()
        if state in ("merged", "closed"):
            return state
        head = status.get("headRefOid")
        if state == "open" and isinstance(head, str) and re.fullmatch("[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", head):
            return "open" if head.lower() == item["sha"].lower() else "sha_changed"
    except hc.ERRORS:
        return None


def answer_checks(key, root=None):
    # Query outside the locks. The authoritative question is read again under lock.
    legacy = load(cards.LEGACY, {})
    for item in records():
        if item["state"] == "pr" and (root is None or item["root"] == root):
            if any(key in (q["id"], q.get("number", legacy.get(q["id"]))) for q in pending(item)):
                return {pr_version(item): check_pr(item)}
    return {}


def mark_closed_answer(item, at=None):
    if not item["questions"]:
        return False
    latest = item["questions"][-1]
    if (latest["scene"] != "merge_approval" or not latest["answer"]
            or latest.get("pr_closed_at") or latest.get("pr_closed_time_unknown")):
        return False
    if at is None:
        latest["pr_closed_time_unknown"] = True
    else:
        latest["pr_closed_at"] = at
    return True


def observe_pr(item, state):
    if state in ("merged", "closed"):
        item.pop("pr_state", None)
        item["pr_notice"] = state
    if state == "closed":
        mark_closed_answer(item, stamp())
    for q in pending(item):
        close(item, q, state)
        if state == "sha_changed":
            q["notify_closed"] = True
    save(item)


def snapshot(t):
    turn = t["turn"]
    require(type(turn) is int and turn >= 0)
    return dict(status=hc.status(t), turn=turn)


def prompt_state(q, readings):
    refs = q.get("terminals", {})
    unknown = not refs
    complete = bool(refs)
    for ref, start in refs.items():
        if start.get("ended"):
            continue
        now = readings.get(ref)
        previous = start.pop("candidate", None)
        failed_before = start.pop("read_failed", False)
        if now is None:
            start["read_failed"] = True
            if failed_before:
                unknown = True
            elif not unknown:
                unknown = None
        elif now.get("identity_mismatch"):
            unknown = True
        elif now.get("finished") or now["turn"] > start["turn"]:
            start["ended"] = True
        elif now["turn"] < start["turn"]:
            unknown = True
        elif start["status"] in (None, "blocked", "error") and now["status"] in ("idle", "working", "done"):
            if now["status"] == previous:
                start["ended"] = True
            else:
                start["candidate"] = now["status"]
        elif now["status"] not in (None, "blocked", "error"):
            unknown = True
        if not start.get("ended"):
            complete = False
    return complete, unknown


def observe_rechecks(q, unknown):
    # Each trigger has its own lifetime: one deadline, one interval between
    # keeps, or one uninterrupted outage. None means no observation this poll.
    new = set()
    checks = q.get("checks")
    since = checks[-1]["kept"] if checks else q["at"]
    due = cards.deadline(q)
    if due and not q.get("due_notified") and age(due) >= 0:
        q["due_notified"] = stamp()
        new.add("due")
    if not q.get("age_notified") and age(since) >= 86400:
        q["age_notified"] = stamp()
        new.add("age")
    if unknown is False:
        q.pop("unknown_since", None)
    elif unknown and not q.get("unknown_since"):
        q["unknown_since"] = stamp()
        new.add("unknown")

    if not new:
        return
    current = q.get("recheck")
    if current:
        q.setdefault("superseded", []).append(current)
        if not current.get("delivered"):
            new.update(current.get("reasons", [current["reason"]]))
    reasons = [reason for reason in ("due", "age", "unknown") if reason in new]
    cards.event(q, "recheck", "system", "system", ", ".join(reasons))
    q["recheck"] = dict(reason=reasons[0], reasons=reasons, at=stamp(), message="まだ必要か確認中")


def observe_questions(item, states, readings):
    version = pr_version(item) if item["state"] == "pr" else None
    state = states.get(version)
    previous = item.get("pr_notice") or item.get("pr_state")
    # Legacy records may only identify the close by its outcome. Preserve
    # that evidence before a reopening clears the outcome, without dating it.
    if version and previous in ("closed", "unverified_close", "reopened") and mark_closed_answer(item):
        save(item)
    if version in states and state is None and item.get("pr_notice") == "closed":
        # Don't deliver a cached close after an unsuccessful collection.
        item["pr_notice"] = "unverified_close"
        save(item)
    if version in states and previous == "unverified_close":
        if state is None:
            if not item.get("answer_held"):
                item["answer_held"] = "pending"
                save(item)
        elif item.pop("answer_held", None):
            save(item)
    if state in ("open", "sha_changed") and previous in ("closed", "unverified_close"):
        # Reopening never revives the old approval, even at the same head.
        item.pop("pr_state", None)
        item["pr_notice"] = "reopened"
        save(item)
        return
    if state in ("merged", "closed", "sha_changed"):
        if pending(item) or (state != "sha_changed" and state != previous):
            observe_pr(item, state)
        return
    for q in pending(item):
        before = deepcopy(q)
        unknown = None
        if version in states:
            if state is None:
                if q.get("pr_failed"):
                    unknown = True
                q["pr_failed"] = True
            else:
                unknown = False
                q.pop("pr_failed", None)
        if q["scene"] == "cli_prompt" and q["id"] in readings:
            complete, unknown = prompt_state(q, readings[q["id"]])
            if complete:
                close(item, q, "cli_prompt")
                q["notify_closed"] = True
        if not q.get("closed"):
            observe_rechecks(q, unknown)
        if q != before:
            save(item)


class Inbox:
    def __init__(self, portfolio, *, readonly=False):
        self.portfolio = portfolio
        self.items = []
        self.goals = {}
        for d in records():
            if not readonly and d["state"] == "sent":
                if age(d["history"][-1]["at"]) >= portfolio.policy["expire_minutes"] * 60:
                    move(d, "expired")
                    save(d)
                elif not portfolio.error:
                    key = d["project"]
                    if (key not in portfolio.projects or d["root"] != portfolio.projects[key]["root"]
                            or self.goal(key)[:2] != ("ok", d["goal_hash"])):
                        move(d, "cancelled")
                        save(d)
            for q in pending(d):
                if d["state"] == "pr" and d.get("pr_state") in ("merged", "closed"):
                    # Legacy PR outcomes already ended the question. Project that
                    # fact on reads without rewriting old records.
                    q.update(closed=True, reason=d["pr_state"], closed_by="system")
                    continue
                allowed = d["project"] not in portfolio.closing and q["scene"] in portfolio.policy["supervisor_answers"]
                q["answerer"] = "supervisor" if allowed and not (
                    q.get("escalated") or q.get("unattended")) else "user"
            self.items.append(d)
        cards.number_questions(self.items)

    def goal(self, key):
        if key not in self.goals:
            self.goals[key] = self.portfolio.goal(key)
        return self.goals[key]

    def for_root(self, root):
        return [d for d in self.items if d["root"] == root]

    def poll(self, items, space, ready, available, pr_states, *, consume=True, readings=None):
        recipient = space.me if space else None
        for item in items:
            if item["state"] in ("question", "pr"):
                observe_questions(item, pr_states, readings or {})
        for item in items:
            if item["state"] not in OPEN:
                continue
            # A close or reopening changes how the manager must interpret an
            # earlier answer, even when the head is identical.
            notice = item.get("pr_notice") if item["state"] == "pr" else None
            if notice == "unverified_close":
                answers = outstanding([item])
                if answers and item.get("answer_held") and item["answer_held"] != recipient:
                    if consume:
                        item["answer_held"] = recipient
                        save(item)
                    return dict(event="recheck", id=item["id"], question_id=answers[-1]["id"], reason="answer_held")
                continue
            if notice == "reopened":
                if consume:
                    item.pop("pr_notice")
                    save(item)
                return dict(event="recheck", id=item["id"], question_id=None, reason=notice)
            if notice == "closed":
                if consume:
                    item["pr_state"] = item.pop("pr_notice")
                    save(item)
                return dict(event="pr", id=item["id"], question_id=None, pr_state=notice)
            for q in item["questions"]:
                event = dict(id=item["id"], question_id=q["id"])
                if q.get("notify_closed"):
                    if consume:
                        q.pop("notify_closed")
                        save(item)
                    return dict(event, event="closed", reason=q["reason"])
                if q in pending(item) and q.get("recheck") and not q["recheck"].get("delivered"):
                    if consume:
                        q["recheck"]["delivered"] = stamp()
                        save(item)
                    check = q["recheck"]
                    return dict(event, event="recheck", reason=check["reason"],
                                reasons=check.get("reasons", [check["reason"]]))
                if waiting(q) and (not q.get("delivered") or q.get("delivered_to") != recipient):
                    if consume:
                        q.update(delivered=True, delivered_to=recipient)
                        q.setdefault("received_at", None)
                        save(item)
                    if q.get("pr_closed_at"):
                        event["pr_closed_at"] = q["pr_closed_at"]
                    elif q.get("pr_closed_time_unknown"):
                        event["pr_closed_time_unknown"] = True
                    if q.get("number"):
                        event["number"] = q["number"]
                    return dict(event, event="answer")
                if (q in pending(item) and not q.get("unattended") and not q.get("escalated")
                        and (not available or age(q["at"]) >= self.portfolio.policy["unattended_minutes"] * 60)):
                    if consume:
                        q.update(unattended=stamp(), answerer="user")
                        cards.event(q, "unattended", "system", "manager", "unattended", q["unattended"])
                        save(item)
                    return dict(event, event="unattended")
            if notice == "merged":
                if consume:
                    item["pr_state"] = item.pop("pr_notice")
                    save(item)
                return dict(event="pr", id=item["id"], question_id=None, pr_state="merged")
        active = [d for d in items if d["state"] in ACTIVE]
        if ready and available and not self.portfolio.error and len(active) == 1:
            for item in items:
                if item["state"] == "sent":
                    if age(item["history"][-1]["at"]) >= self.portfolio.policy["expire_minutes"] * 60:
                        move(item, "expired")
                        save(item)
                        continue
                    if consume:
                        item["receiver_ref"] = space.me
                        move(item, "received")
                        save(item)
                    return dict(event="directive", id=item["id"], question_id=None)
