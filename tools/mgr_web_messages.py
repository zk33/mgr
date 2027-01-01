"""Per-question conversation and delayed delivery. Mutations use the supervisor state lock."""
import json
import re
from threading import Timer
from types import SimpleNamespace

import mgr_directives as directives
import mgr_hc as hc
from mgr_portfolio import FIXED, STATE, Portfolio, digest, load, require, stamp, state_lock, text, write

FILES = STATE / "web"


def path(number):
    return FILES / f"{number}.json"


def records():
    for file in FILES.glob("*.json"):
        yield load(file)


def waiting():
    return [r["number"] for r in records() if r.get("waiting")]


def alerts(*, consume):
    for r in records():
        if r.get("waiting") and not r.get("notified"):
            if consume:
                r["notified"] = True
                write(path(r["number"]), r)
            yield {"kind": "web", "project": r["project"], "from": None, "to": r["number"]}


def command(args):
    if args.action == "reply":
        require(args.number and args.file)
        r = load(path(args.number))
        require(r and r.get("waiting"), "not_waiting")
        through = r.pop("read", None)
        require(through is not None, "read_first")
        body = args.file.read_text(encoding="utf-8")
        require(text(body))
        waiting = len(r["messages"]) > through
        r["messages"].append(dict(by="supervisor", text=body, at=stamp(), through=through))
        r.update(waiting=waiting, unread=len(r["messages"]))
        write(path(args.number), r)
        return dict(number=args.number)
    require(args.number is None and args.file is None)
    threads = {r["question"]: r for r in records() if r.get("waiting")}
    for r in threads.values():
        if r.get("read") != len(r["messages"]):
            r["read"] = len(r["messages"])
            write(path(r["number"]), r)
    return [dict(project=d["project"], question=q, messages=threads[q["id"]]["messages"])
            for d in directives.records() for q in d["questions"] if q["id"] in threads]


def inbox():
    return directives.Inbox(directives.include_closing(Portfolio()), read_only=True)


def find(number):
    for d in inbox().items:
        for q in d["questions"]:
            if q.get("number") == number:
                return d, q
    require(False, "missing")


def revision(d, q):
    values = [q.get(k) for k in ("id", "number", "at", "scene", "title", "body", "web_note",
                                 "options", "target", "due", "github_only")]
    values.extend(d.get(k) for k in ("project", "root", "repo", "pr", "sha"))
    values.extend(c["id"] for c in d.get("corrections", []))
    return digest(json.dumps(values, sort_keys=True))


def supported(q):
    return text(q.get("title")) and q["scene"] != "cli_prompt" and not q.get("github_only")


def available(d, q):
    return (d["state"] in ("question", "pr") and not q["answer"] and not q.get("closed")
            and q["answerer"] == "user")


def answer_data(d, q, data):
    require(available(d, q), "closed")
    require(supported(q) and data["revision"] == revision(d, q), "changed")
    choice, body = data["choice"], data["text"]
    require(isinstance(body, str))
    if "comment" in data:
        require(q.get("options") and q["scene"] not in FIXED and text(data["comment"]))
    if d["state"] == "pr" or q["scene"] == "merge_approval":
        require(d["state"] == "pr" and q["scene"] == "merge_approval" and q.get("options")
                and q["target"] == d["pr"] + " " + d["sha"], "changed")
        require(choice != "a" or not body, "conditional")
    if q.get("options"):
        require(choice in q["options"] or (choice == "other" and text(body)))
        label = q["options"].get(choice, "")
    else:
        require(choice is None)
        label = "確認済"
    quote = "\n".join(filter(None, [label, body]))
    return dict(id=data["id"], choice=choice, text=quote, quote=quote)


def valid_id(key):
    return isinstance(key, str) and re.fullmatch("[a-zA-Z0-9-]{1,80}", key)


def submit(number, data):
    action = data["action"]
    d, q = find(number)
    require(supported(q), "unsupported")
    file = path(number)
    r = load(file, dict(number=number, project=d["project"], question=q["id"], messages=[], receipts={}))
    require(r["question"] == q["id"], "changed")
    if action == "seen":
        if r.get("unread") and data["count"] == r["unread"]:
            r.pop("unread")
            write(file, r)
        return
    key = data["id"]
    require(valid_id(key))
    pending = r.get("pending")
    if action == "undo":
        if r.get("undone") == key:
            return
        require(pending and pending["id"] == key and not q["answer"], "late")
        r.update(restored=r.pop("pending"), undone=key)
        write(file, r)
        return
    fingerprint = digest(json.dumps(data, sort_keys=True))
    if key in r["receipts"]:
        require(r["receipts"][key] == fingerprint, "duplicate")
        return
    require(data["revision"] == revision(d, q), "changed")
    if action == "comment":
        require(available(d, q) or file.exists() or (q["answer"] or {}).get("by") == "user", "closed")
        require(text(data["text"]))
        require(not pending or pending.get("comment_id") != key, "busy")
        r["messages"].append(dict(by="user", text=data["text"], at=stamp()))
        r.update(waiting=True, notified=False)
    else:
        require(action == "answer" and not pending, "busy")
        if "comment_id" in data:
            token = data["comment_id"]
            require("comment" in data and valid_id(token) and token != key)
            require(token not in r["receipts"], "busy")
        require(set(data) - {"comment", "comment_id"} == {"action", "id", "revision", "choice", "text"})
        answer_data(d, q, data)
        r.pop("restored", None)
        r.pop("failure", None)
        r["pending"] = data
    r["receipts"][key] = fingerprint
    write(file, r)
    if action == "answer":
        schedule(number, key)


def schedule(number, key, delay=60):
    timer = Timer(delay, deliver, (number, key))
    timer.daemon = True
    timer.start()


def resume():
    for r in records():
        if r.get("pending"):
            schedule(r["number"], r["pending"]["id"])


def deliver(number, key):
    # GitHub can take seconds. Keep undo available until we acquire the lock.
    try:
        if load(path(number), {}).get("pending", {}).get("id") != key:
            return
        checks = directives.answer_checks(str(number))
        with state_lock():
            file = path(number)
            r = load(file)
            if not r or r.get("pending", {}).get("id") != key:
                return
            data = r.pop("pending")
            try:
                d, q = find(number)
                # A restart can fall between saving the directive and clearing pending.
                if (q["answer"] or {}).get("web_id") != key:
                    values = answer_data(d, q, data)
                    args = SimpleNamespace(by="user", pr_checks=checks)
                    directives.answer(d, q, args, None, web=values)
                if data.get("comment"):
                    if "comment_id" in data:
                        comment = dict(action="comment", id=data["comment_id"], text=data["comment"],
                                       revision=data["revision"])
                        r["receipts"][comment["id"]] = digest(json.dumps(comment, sort_keys=True))
                    r["messages"].append(dict(by="user", text=data["comment"], at=stamp()))
                    r.update(waiting=True, notified=False)
            except hc.Failure as exc:
                r.update(restored=data, failure=exc.data.get("cause", "changed"))
            write(file, r)
    except hc.ERRORS:
        schedule(number, key, 5)
