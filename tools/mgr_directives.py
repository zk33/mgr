"""Directive transitions. Callers hold the supervisor lock and authorize the actor."""
from datetime import datetime
from pathlib import Path
import re

import mgr_hc as hc
from mgr_portfolio import STATE, SCENES, FIXED, age, load, parse, require, stamp, text, write

FILES = STATE / "directives"
ACTIVE = {"sent", "received", "accepted", "question"}
OPEN = ACTIVE | {"pr"}
DECISIONS = STATE / "decisions.json"
FIELDS = ("what", "why", "impact", "revert")


def fields(obj, names):
    require(isinstance(obj, dict) and all(text(obj.get(k)) for k in names))
    return {k: obj[k] for k in names}


def save(item):
    require(re.fullmatch(r"D-\d{8}-\d+", item["id"]))
    write(FILES / (item["id"] + ".json"), item)


def move(item, state):
    item["history"].append(dict(state=state, at=stamp()))
    item["state"] = state


def assign(project, body, goal_hash, supervisor, manager):
    require(text(body))
    prefix = datetime.now().strftime("D-%Y%m%d-")
    number = max((int(f.stem[len(prefix):]) for f in FILES.glob(prefix + "*.json")), default=0) + 1
    condition = next((line for line in body.splitlines() if "達成条件" in line), None)
    item = dict(id=prefix + f"{number:03d}", project=project["id"], root=project["root"],
                condition=condition, goal_hash=goal_hash, kind=project["kind"], body=body,
                supervisor_ref=supervisor, receiver_ref=manager, task=None, issue=None,
                pr=None, note=None, decisions=[], questions=[], history=[])
    move(item, "sent")
    save(item)
    return item


def ask(item, scene, body, target, policy, merge=False):
    require(scene in SCENES | FIXED and text(body))
    require(scene not in {"must_stop", "merge_approval"} or text(target))
    require(item["state"] == ("pr" if merge else "accepted"), "transition")
    qid = f'{item["id"]}-Q{len(item["questions"])+1}'
    q = dict(id=qid, scene=scene, target=target, body=body, answer=None, at=stamp(),
             answerer="supervisor" if scene in policy["supervisor_answers"] else "user")
    item["questions"].append(q)
    if not merge:
        move(item, "question")
    save(item)
    return dict(question_id=qid, answerer=q["answerer"])


def pending(item):
    return [q for q in item["questions"] if not q["answer"] and not q.get("closed")]


def question(items, key):
    for item in items:
        for q in item["questions"]:
            if q["id"] == key:
                require(q in pending(item) and item["state"] in ("question", "pr"), "answered")
                return item, q
    require(False, "not_found")


def decision(data, project, by, pr=None):
    return dict(**fields(data, FIELDS), project=project, by=by, pr=pr, at=stamp())


def answer(item, q, args, policy, direct):
    by = "user" if direct else args.by
    if not direct:
        require(q["scene"] != "cli_prompt", "local_only")
    data = parse(args.file.read_text())
    if by == "supervisor":
        require(q["scene"] in SCENES and q["scene"] in policy["supervisor_answers"]
                and not q.get("escalated") and not q.get("unattended"), "not_allowed")
        values = fields(data, ("text", "why", "impact", "revert"))
        item["decisions"].append(decision(dict(values, what=values["text"]), item["project"], by))
        values["quote"] = None
    else:
        values = fields(data, ("text", "quote"))
    q["answer"] = dict(values, by=by, at=stamp(), direct=direct)
    if direct:
        q["delivered"] = True
    if item["state"] == "question":
        move(item, "accepted")
    save(item)
    return dict(id=item["id"], question_id=q["id"], answer=q["answer"])


def update(item, args, policy):
    transitions = {"received": {"accepted", "declined"}, "accepted": {"done", "failed", "pr"},
                   "pr": {"done", "failed", "accepted"}}
    state = args.state
    require(state in transitions.get(item["state"], set()), "transition")
    if state == "accepted":
        require(text(args.task))
        item["task"] = args.task
    if state in ("declined", "failed", "done"):
        require(text(args.note))
    if state == "pr":
        require(text(args.pr) and re.fullmatch(r"https://github\.com/[^/]+/[^/]+/pull/[0-9]+", args.pr)
                and text(args.sha) and re.fullmatch("[0-9a-fA-F]{7,64}", args.sha))
        item.update(pr=args.pr, sha=args.sha)
        item.pop("pr_state", None)
    if state in ("pr", "done", "failed"):
        require(args.decisions is not None)
        raw = args.decisions
        data = parse(raw if raw.lstrip().startswith(("[", "{")) else Path(raw).read_text())
        for entry in data if isinstance(data, list) else [data]:
            item["decisions"].append(decision(entry, item["project"], "manager", item["pr"]))
    for q in pending(item):
        q["closed"] = stamp()
    item["note"] = args.note
    move(item, state)
    if state == "pr":
        target = item["pr"] + " " + args.sha
        ask(item, "merge_approval", f"{target} をマージしますか？\n{args.note or ''}", target, policy, True)
    else:
        save(item)
    return item


def report(items, hours, done=False, note=None):
    book = load(DECISIONS, dict(notes=[], reported=[], since=stamp()))
    if note is not None:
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
    if done or note is not None or not DECISIONS.exists():
        write(DECISIONS, book)
    return dict(decisions=rows, pending=len(rows), due=bool(rows and age(book["since"]) >= hours * 3600))


def show_report(items, hours):
    summary = report(items, hours)
    book = load(DECISIONS)
    book["shown"] = [d["id"] for d in summary["decisions"]]
    write(DECISIONS, book)
    return summary


class Inbox:
    def __init__(self, portfolio):
        self.portfolio = portfolio
        self.items = []
        self.goals = {}
        for path in sorted(FILES.glob("*.json")):
            d = load(path)
            require(path.stem == d["id"])
            if d["state"] == "sent":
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
                allowed = q["scene"] in portfolio.policy["supervisor_answers"]
                q["answerer"] = "supervisor" if allowed and not (
                    q.get("escalated") or q.get("unattended")) else "user"
            self.items.append(d)

    def goal(self, key):
        if key not in self.goals:
            self.goals[key] = self.portfolio.goal(key)
        return self.goals[key]

    def for_root(self, root):
        return [d for d in self.items if d["root"] == root]

    def poll(self, items, space, ready, available, poll_pr):
        for item in items:
            if item["state"] not in OPEN:
                continue
            for q in item["questions"]:
                event = dict(id=item["id"], question_id=q["id"])
                if q["answer"] and not q.get("delivered"):
                    q["delivered"] = True
                    save(item)
                    return dict(event, event="answer")
                if q in pending(item) and not q.get("unattended") and (
                        not available or (not q.get("escalated") and
                                          age(q["at"]) >= self.portfolio.policy["unattended_minutes"] * 60)):
                    q.update(unattended=stamp(), answerer="user")
                    save(item)
                    return dict(event, event="unattended")
            if item["state"] == "pr" and poll_pr:
                try:
                    state = hc.request("gh", "pr", "view", item["pr"], "--json", "state")["state"].lower()
                except hc.ERRORS:
                    continue
                if state in ("merged", "closed") and not item.get("pr_state"):
                    item["pr_state"] = state
                    save(item)
                    return dict(event="pr", id=item["id"], question_id=None, pr_state=state)
        if ready and available and not self.portfolio.error:
            for item in items:
                if item["state"] == "sent":
                    if age(item["history"][-1]["at"]) >= self.portfolio.policy["expire_minutes"] * 60:
                        move(item, "expired")
                        save(item)
                        continue
                    item["receiver_ref"] = space.me
                    move(item, "received")
                    save(item)
                    return dict(event="directive", id=item["id"], question_id=None)

