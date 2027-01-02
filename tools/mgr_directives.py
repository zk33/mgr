"""Directive transitions. Callers hold the supervisor lock and authorize the actor."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import json
import re
import subprocess
import time
import unicodedata

import mgr_hc as hc
from mgr_wake import cli
from mgr_portfolio import MAIN, STATE, SCENES, FIXED, age, git, load, parse, require, revision, stamp, state_lock, text, write

FILES = STATE / "directives"
WEB = STATE / "web"
ACTIVE = {"sent", "received", "accepted", "question"}
OPEN = ACTIVE | {"pr"}
FINISHED = {"done", "failed", "declined", "expired"}
DECISIONS = STATE / "decisions.json"
FIELDS = ("what", "why", "impact", "revert")


def occupying(items):
    return [d for d in items if d["state"] in ACTIVE
            and not (d.get("kind") == "direct" and d["state"] == "question")]


def accepting(items):
    # Direct work and an unfinished receipt still hold new directives back.
    return all(d.get("kind") != "direct" and d["state"] in ("accepted", "question") for d in occupying(items))


def idle_candidates(items):
    # Untasked directives wait independently until grouped by the manager.
    waiting_ids = set()
    waiting_tasks = set()
    for d in items:
        if d["state"] in OPEN and (pending(d) or outstanding([d]) or corrections_waiting([d])):
            waiting_ids.add(d["id"])
            if d.get("task"):
                waiting_tasks.add(d["task"])
    return [d for d in items if d.get("kind") != "direct" and d["state"] in ("received", "accepted")
            and d["id"] not in waiting_ids and d.get("task") not in waiting_tasks]


def summary(item):
    keys = ("id", "project", "state", "kind", "condition", "task", "issue", "pr", "note")
    return dict({k: item.get(k) for k in keys}, since=item["history"][-1]["at"])


def records():
    for path in sorted(FILES.glob("*.json")):
        item = load(path)
        require(path.stem == item["id"])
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
    write(FILES / (item["id"] + ".json"), item)


def move(item, state):
    item.pop("note_unseen", None)
    item["history"].append(dict(state=state, at=stamp()))
    item["state"] = state


def assign(project, body, condition, goal_hash, supervisor, manager, *, task=None):
    fields(dict(body=body, condition=condition), ("body", "condition"))
    require(len(condition) <= 200 and condition.splitlines() == [condition])
    prefix = datetime.now().strftime("D-%Y%m%d-")
    number = max((int(f.stem[len(prefix):]) for f in FILES.glob(prefix + "*.json")), default=0) + 1
    item = dict(id=prefix + f"{number:03d}", project=project["id"], repo=project["repo"], root=project["root"],
                condition=condition, goal_hash=goal_hash, kind=project["kind"], body=body,
                supervisor_ref=supervisor, receiver_ref=manager, task=task, issue=None,
                pr=None, note=None, decisions=[], questions=[], corrections=[], history=[])
    move(item, "accepted" if task else "sent")
    save(item)
    return item


def check_rev(q, rev):
    current = q.get("rev", 1)
    if rev != current:
        raise hc.Failure("rejected", 1, cause="question_changed", rev=current)


def ask(item, scene, body, target, policy, number, title, options, *, merge=False, github_only=False,
        terminals=None, due=None, prompt=None, account=None, replace=None, rev=1, group=None):
    check_corrections(item)
    require(merge or scene != "merge_approval", "use_pr")
    questions = item["questions"]
    if replace is not None:
        index = next((i for i, old in enumerate(questions) if matches(old, replace)), None)
        require(index is not None and questions[index].get("scene") != "merge_approval", "transition")
        old = questions[index]
        require(not old.get("closed"), "closed")
        require(not old["answer"], "answered")
        check_rev(old, rev)
        require(item["state"] == "question", "transition")
    required = ("scene", "body", "target") if scene == "must_stop" or merge else ("scene", "body")
    fields(dict(scene=scene, body=body, target=target), required)
    require(scene in SCENES | FIXED)
    require(item["state"] in ({"pr"} if merge else {"accepted", "question"}), "transition")
    require(text(title) and len(title) <= 40 and title.splitlines() == [title])
    require(len(options) in (0, 2, 3, 4) and not (options and scene == "cli_prompt"))
    require(all(text(option) and option.splitlines() == [option] for option in options))
    qid = f'{item["id"]}-Q{len(item["questions"])+1}'
    q = dict(id=qid, number=number, title=title, options=dict(zip("abcd", options)),
             scene=scene, target=target, body=body, answer=None, at=stamp(), github_only=github_only,
             answerer="supervisor" if item["kind"] != "direct" and scene in policy["supervisor_answers"] else "user")
    if group:
        q["merge_group"] = group
    if not options or account is not None:
        fields(dict(account=account), ("account",))
        require(account.splitlines() == [account])
        q["account"] = account
    if terminals:
        q["terminals"] = terminals
    if prompt:
        q["prompt"] = prompt
        if prompt["actions"]:
            q["options"] = prompt_options(prompt)
    if due is not None:
        try:
            require(datetime.fromisoformat(due).tzinfo is not None)
        except ValueError:
            require(False)
        q["due"] = due
    if replace is None:
        questions.append(q)
    else:
        previous = old.copy()
        history = previous.pop("previous", [])
        q.update(id=old["id"], number=old["number"], rev=old.get("rev", 1) + 1,
                 previous=[*history, previous])
        if old["answerer"] == "user":
            q.update(user_only=True, answerer="user")
        questions[index] = q
    if not merge and item["state"] == "accepted":
        move(item, "question")
    save(item)
    return dict(question_id=q["id"], answerer=q["answerer"], number=q["number"], rev=q.get("rev", 1))


def pending(item):
    return [q for q in item["questions"] if not q["answer"] and not q.get("closed")]


def waiting(q):
    # A legacy delivery has no proof of receipt. Reconcile its history
    # separately instead of presenting it as a new answer.
    return (bool(q["answer"]) and not q.get("closed") and not q.get("received_at")
            and ("received_at" in q or not q.get("delivered")))


def correct(item, q, data):
    require(item["state"] in OPEN and item["state"] != "sent", "transition")
    if q:
        require(q["answer"]["by"] == "supervisor", "user_answered")
    values = fields(data, ("text", "quote"))
    entries = item.setdefault("corrections", [])
    cid = f'{item["id"]}-C{len(entries)+1}'
    qid = q["id"] if q else None
    entries.append(dict(values, id=cid, question_id=qid, at=stamp(), received_at=None))
    save(item)
    return dict(id=item["id"], question_id=qid, correction_id=cid)


def corrections_waiting(items):
    return [c for d in items if d["state"] in OPEN and d["state"] != "sent"
            for c in d.get("corrections", []) if not c.get("received_at")]


def check_corrections(item):
    ids = [c["id"] for c in corrections_waiting([item])]
    if ids:
        raise hc.Failure("rejected", 1, cause="corrections_waiting", correction_ids=ids,
                         hint="mgr-hc directive receive <訂正ID>")


def receive_correction(item, correction, manager):
    if not correction.get("received_at"):
        require(item["state"] in OPEN and item["state"] != "sent", "transition")
        correction.update(delivered=True, received_at=stamp(), received_by=manager)
        save(item)
    return dict(id=item["id"], correction_id=correction["id"], received_at=correction["received_at"],
                received_by=correction["received_by"])


def outstanding(items):
    return [q for d in items if d["state"] in OPEN for q in d["questions"] if waiting(q)]


def held(item):
    return item.get("pr_notice") == "unverified_close"


def awaiting_execution(item, q):
    # Only an explicit update ends this interval. Asking or resolving
    # another question also appends history, but does not finish the work.
    return q["received_step"] >= item.get("last_update_step", 0)


def carry_over(item, manager):
    return any(q.get("target") and not q.get("closed") and q.get("received_at")
               and q["received_by"] != manager and awaiting_execution(item, q)
               for q in item["questions"])


def record_receipt(item, q, manager):
    q.update(delivered=True, received_at=stamp(), received_by=manager, received_step=len(item["history"]))


def receive(item, q, manager):
    if not q.get("received_at"):
        require(item["state"] in OPEN, "transition")
        require(not held(item), "answer_held")
        record_receipt(item, q, manager)
        save(item)
    return dict(id=item["id"], question_id=q["id"], received_at=q["received_at"], received_by=q["received_by"])


def matches(q, key):
    return q["id"] == key or ("number" in q and str(q["number"]) == key)


def question(items, key, *, answered=False):
    for item in items:
        for q in item["questions"]:
            if matches(q, key):
                require(not q.get("closed"), "closed")
                if answered:
                    require(q["answer"], "unanswered")
                else:
                    require(q in pending(item) and item["state"] in ("question", "pr"), "answered")
                return item, q
    require(False, "not_found")


def close(item, q, reason, by="system"):
    q.update(closed=stamp(), reason=reason, closed_by=by)
    if item["state"] == "question" and not pending(item):
        move(item, "accepted")


def maintain(item, q, args):
    if args.op == "withdraw":
        require(text(args.reason))
        require("applied" not in q, "transition")
        if q["answer"]:
            merged = item["state"] == "pr" and "merged" in (item.get("pr_state"), item.get("pr_notice"))
            require(item["state"] in OPEN and not merged, "transition")
            if q.get("received_at"):
                require(awaiting_execution(item, q), "transition")
        close(item, q, args.reason, "manager")
    else:
        require(q.get("recheck"), "not_due")
        require(q["recheck"].get("delivered"), "not_delivered")
        q.pop("age_notified", None)
        q.setdefault("checks", []).append(dict(q.pop("recheck"), kept=stamp()))
    save(item)
    return dict(id=item["id"], question_id=q["id"], state=item["state"])


def decision(data, project, by, pr=None):
    return dict(**fields(data, FIELDS), project=project, by=by, pr=pr, at=stamp())


def check_permission(quote, number):
    reply = unicodedata.normalize("NFKC", quote).strip().lower()
    if reply in ("a", "許可", "許可する", "この1回だけ許可する"):
        return
    # A numbered answer must consist entirely of selections, without qualifications.
    pair = r"q?\s*[0-9]+[\s番のは]*[a-d]"
    require(re.fullmatch(rf"{pair}(?:(?:\s+|\s*[,、]\s*){pair})*", reply), "quote_mismatch")
    check_quote(reply, number, "a", strict=True)


def has_word_answer(reply, number):
    # Only relax matching for clearly separated, numbered answers.
    parts = re.split(r"[,、。;\n]+|\s+(?=q?[0-9])", reply.strip(" 、,。;\n"))
    answers = []
    for part in parts:
        match = re.fullmatch(r"q?\s*([0-9]+)(?:[\s番のは]*[a-d]|"
                             r"\s*(?:番\s*)?[は:]\s*([ぁ-んァ-ヶー一-龯々]{2,}))", part.strip())
        if not match:
            return False
        if match[1].lstrip("0") == str(number):
            answers.append(match[2])
    return len(answers) == 1 and answers[0] is not None


def check_quote(quote, number, choice, *, strict=False):
    reply = unicodedata.normalize("NFKC", quote).lower()
    pairs = re.findall(r"(?<![a-z0-9.])q?\s*([0-9]+)[\s番のは]*([a-d])(?![a-z0-9])", reply)
    letters = {letter for n, letter in pairs if n.lstrip("0") == str(number)}
    if pairs and letters != {choice}:
        require(not strict and not letters and has_word_answer(reply, number), "quote_mismatch")


def answer(item, q, args, policy, manager=None, *, web=None):
    by = "user" if manager else args.by
    require(by == "user" or item.get("kind") != "direct", "not_allowed")
    require(not q.get("github_only"), "github_only")
    if q["scene"] == "cli_prompt":
        require(not manager and web is None, "local_only")
        require(by == "user", "not_allowed")
    require(q["scene"] != "merge_approval" or item["state"] == "pr", "use_pr")
    pr_error = None
    if item["state"] == "pr":
        version = pr_version(item)
        key = (version, q["id"])
        require(key in args.pr_checks, "pr_changed")
        status, pr_error = args.pr_checks[key]
        if pr_error:
            if (manager or by != "user" or q["scene"] != "merge_approval"
                    or q.get("target") != item["pr"] + " " + item["sha"]):
                observe_questions(item, {version: None}, {})
                raise hc.Failure("rejected", 1, cause="pr_unknown", pr_error=pr_error)
        elif status != "open":
            observe_pr(item, status)
            require(False, "closed")
    data = parse(args.file.read_text()) if web is None else web
    if q.get("options"):
        choice = fields(data, ("choice",))["choice"]
        require(choice in q["options"] or choice == "other")
        if choice != "other":
            data.setdefault("text", q["options"][choice])
            if by == "user" and web is None:
                quote = fields(data, ("quote",))["quote"]
                if q.get("prompt", {}).get("actions", {}).get(choice) == "allow":
                    check_permission(quote, q["number"])
                else:
                    check_quote(quote, q["number"], choice, strict=q["scene"] in FIXED)
    if by == "supervisor":
        require(q["scene"] in SCENES and q["scene"] in policy["supervisor_answers"]
                and not (q.get("escalated") or q.get("unattended") or q.get("user_only")), "not_allowed")
        values = fields(data, ("text", "why", "impact", "revert"))
        item["decisions"].append(decision(dict(values, what=values["text"]), item["project"], by))
        values["quote"] = None
    else:
        values = fields(data, ("text", "quote"))
        if q["scene"] == "cli_prompt":
            quote = unicodedata.normalize("NFKC", values["quote"])
            require(not re.fullmatch(r"\s*全部\s*OK\s*", quote, re.I), "quote_mismatch")
    if q.get("options"):
        values["choice"] = choice
    if pr_error:
        values["pr_error"] = pr_error
    q["answer"] = dict(values, by=by, at=stamp(), direct=bool(manager), via="manager" if manager else "supervisor")
    if web is not None:
        q["answer"].update(via="web", web_id=web["id"])
    q["received_at"] = None
    if item["state"] == "question" and not pending(item):
        move(item, "accepted")
    if manager:
        record_receipt(item, q, manager)
    save(item)
    return dict(id=item["id"], question_id=q["id"], answer=q["answer"])


def merge_group(item, items, *, registering=False):
    # The task groups only open supervisor directives in the same checkout.
    if not item.get("task") or item.get("kind") == "direct":
        return {}
    peers = [d for d in items if d["state"] in OPEN and d.get("kind") != "direct"
             and d["id"] != item["id"] and d.get("task") == item["task"]
             and d["root"] == item["root"] and d["project"] == item["project"]]
    if not peers:
        return {}
    if registering:
        for peer in peers:
            check_corrections(peer)
        require(all(peer["state"] == "accepted" for peer in peers)
                and not outstanding([item, *peers]), "group_not_ready")
    # Corrections and questions are append-only. Closing an earlier answer
    # also changes the basis for approval, even if the head SHA is unchanged.
    group = {item["id"]: [len(item.get("corrections", []))]}
    for peer in peers:
        questions = peer["questions"]
        group[peer["id"]] = [len(peer.get("corrections", [])), len(questions),
                             sum(bool(q.get("closed")) for q in questions)]
    return group


def check_merge_group(item, items, read_only):
    if item["state"] != "pr" or not item["questions"]:
        return
    q = item["questions"][-1]
    if q.get("closed") or q.get("scene") != "merge_approval":
        return
    # A request for changes or cancellation still needs to reach the manager.
    if (q.get("answer") or {}).get("choice") in ("b", "c", "other"):
        return
    if q.get("merge_group", {}) != merge_group(item, items):
        close(item, q, "group_changed")
        q["notify_closed"] = True
        if not read_only:
            save(item)


def update(item, args, inbox):
    if item["state"] in ("accepted", "question") and args.state == "accepted":
        # Recording the remainder is not progress: it must not end an
        # approval's execution interval or restart the stall clock.
        require(item.get("kind") != "direct", "transition")
        fields(vars(args), ("note",))
        item.update(note=args.note, note_unseen=True)
        save(item)
        return item
    transitions = {"received": {"accepted", "declined"}, "accepted": {"done", "failed", "pr"},
                   "pr": {"done", "failed", "accepted"}}
    state = args.state
    if state != "accepted":
        check_corrections(item)
    if state in ("pr", "done", "failed") and pending(item):
        hint = "mgr-hc directive withdraw <質問ID> --reason <理由>"
        if state == "pr" and item.get("kind") == "direct":
            hint = "質問は残し、mgr-hc directive direct --task '<タスク名> PR<番号>' の記録で pr に更新してください"
        raise hc.Failure("rejected", 1, cause="question_open", questions=pending(item), hint=hint)
    require(state in transitions.get(item["state"], set()), "transition")
    if state in ("done", "failed") or (item["state"] == "pr" and state == "accepted"):
        ids = [q["id"] for q in outstanding([item])]
        if ids:
            hint = ("回答は保留中です。受付を維持し、PR の再照会結果を待ってください。"
                    if held(item) else "mgr-hc directive receive <質問ID> --rev <show で照合した質問の rev（なければ1）>")
            raise hc.Failure("rejected", 1, cause="answers_waiting", question_ids=ids, hint=hint)
    required = {"accepted": ("task",), "declined": ("note",), "pr": ("pr", "sha", "decisions", "title"),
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
        if item.get("kind") != "direct":  # The name identifies a direct record.
            item["task"] = args.task
        if item["state"] == "pr":
            item.pop("pr_notice", None)
            item.pop("answer_held", None)
            for q in item["questions"]:
                if q.get("merge_group") and not q.get("closed"):
                    close(item, q, "accepted", "manager")
                q.pop("notify_closed", None)
    if state == "pr":
        require(text(args.pr) and re.fullmatch(r"https://github\.com/[^/]+/[^/]+/pull/[0-9]+", args.pr)
                and text(args.sha) and re.fullmatch("[0-9a-fA-F]{7,64}", args.sha))
        group = merge_group(item, inbox.items, registering=True)
        sha = revision(item["root"], args.sha)
        require(sha and sha.startswith(args.sha.lower()), "missing_sha")
        changes = git(item["root"], "diff", "--no-renames", "--name-only", "-z", MAIN + "..." + sha, "--")
        github_only = "mgr_prompts/settings.yaml" in changes.split("\0")
        item.update(pr=args.pr, sha=sha)
        item.pop("pr_state", None)
        item.pop("pr_notice", None)
    for entry in entries:
        item["decisions"].append(decision(entry, item["project"], "manager", item["pr"]))
    for q in pending(item):
        close(item, q, "accepted", "manager")
    item["note"] = args.note
    move(item, state)
    item["last_update_step"] = len(item["history"])
    if state == "pr":
        target = item["pr"] + " " + item["sha"]
        options = [] if github_only else ["この版を取り入れる(マージする)", "直してほしい", "取りやめる"]
        ask(item, "merge_approval", f"{target} をマージしますか？\n{args.note or ''}", target,
            inbox.portfolio.policy, inbox.next_number, args.title, options, merge=True, github_only=github_only,
            account=args.account if github_only else None, group=group)
        return dict(item, number=inbox.next_number)
    save(item)
    return item


NO_NOTE = object()


def saved_daily(batch):
    for path in WEB.glob("*.json"):
        page = load(path)
        if "daily" in page and page.get("batch") == batch:
            return page
    return None


def report(items, hours, done=False, note=NO_NOTE):
    book = load(DECISIONS, dict(notes=[], reported=[], since=stamp()))
    # The page can survive a stop before the decisions book is updated.
    # Reconcile before exposing any material for the next report.
    saved = saved_daily(book["batch"]) if book.get("shown") and book.get("batch") else None
    if saved:
        require(saved["decisions"] == book["shown"], "report_changed")
        book["reported"].extend(saved["decisions"])
        book.update(since=saved["daily"]["at"], shown=[])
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
    if saved or done or note is not NO_NOTE or not DECISIONS.exists():
        write(DECISIONS, book)
    return dict(decisions=rows, pending=len(rows), due=bool(rows and age(book["since"]) >= hours * 3600))


def show_report(items, hours):
    summary = report(items, hours)
    book = load(DECISIONS)
    shown = [d["id"] for d in summary["decisions"]]
    if shown:
        if shown != book.get("shown") or "batch" not in book:
            book["batch"] = book.get("batch", 0) + 1
        summary["batch"] = book["batch"]
    book["shown"] = shown
    write(DECISIONS, book)
    return summary


def pr_version(item):
    return (item["id"], item["root"], item["pr"], item["sha"], item["history"][-1]["at"], len(item["questions"]))


def gh_error(stderr):
    message = stderr.lower()
    for reason, markers in (
        ("rate_limit", (b"rate limit", b"http 429")),
        ("permission", (b"http 401", b"http 403", b"bad credentials", b"not accessible", b"gh auth login", b"forbidden")),
        ("network", (b"connect", b"timeout", b"no such host", b"tls", b"network", b"dial tcp")),
        ("not_found", (b"http 404", b"could not resolve to")),
    ):
        if any(marker in message for marker in markers):
            return reason
    return "gh_failed"


def query_pr(item):
    try:
        result = hc.execute("gh", "pr", "view", item["pr"], "--json", "state,headRefOid")
        if result.returncode:
            return None, gh_error(result.stderr)
        status = json.loads(result.stdout)
        state = status["state"].lower()
        if state in ("merged", "closed"):
            return state, None
        head = status.get("headRefOid")
        if state == "open" and isinstance(head, str) and re.fullmatch("[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", head):
            return ("open" if head.lower() == item["sha"].lower() else "sha_changed"), None
    except hc.Failure as error:
        return None, "execution_failed" if error.data["result"] == "execution_failed" else "timeout"
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None, "invalid_response"


def check_pr(item):
    return query_pr(item)[0]


def answer_checks(key, root=None):
    # Query outside the locks. The authoritative question is read again under lock.
    for item in records():
        if item["state"] == "pr" and (root is None or item["root"] == root):
            for q in pending(item):
                if matches(q, key) and not q.get("github_only"):
                    return {(pr_version(item), q["id"]): query_pr(item)}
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


# Start, final line, selected one-shot option and its immediate key.
PROMPTS = {
    "claude": (r"^─+", "tab to amend · esc to cancel", "❯ 1. Yes", "1"),
    "codex": (r"Would you like to run the following command\?", "Press enter to confirm or esc to cancel",
              "› 1. Yes, proceed (y)", "y"),
}


def prompt_options(prompt):
    if prompt["actions"]["a"] == "allow":
        return dict(a="この1回だけ許可する", b="許可しない")
    return dict(a="許可しない", b="自分で端末を操作する")


def prompt_guide(q):
    if not q.get("options"):
        return "確認画面のある端末で操作する。断りややり方の変更は統括役のタブでも伝えられる"
    return "統括役のタブで答えるか、確認画面のある端末で操作する。統括役のタブで答えたら、その端末は操作しない"


def prompt_identity(t):
    return dict(cli=cli(t), turn=t["turn"], status_ms=t.get("status_ms"),
                state=hc.status(t), kind=(t.get("status") or {}).get("kind"))


def capture(space, ref, t):
    prompt = prompt_identity(t)
    result = hc.execute("hc", "read", t["address"])
    require(result.returncode == 0, "read_failed")
    try:
        current = space.target(ref)
    except hc.Failure:
        raise hc.Failure("rejected", 1, cause="screen_changed") from None
    require(prompt_identity(current) == prompt and current["labels"]["mgr.kind"] == t["labels"]["mgr.kind"],
            "screen_changed")
    screen = result.stdout.decode().rstrip("\n")
    prompt.update(text=screen, actions={})
    if prompt["cli"] not in PROMPTS:
        return prompt
    start, end, selected, _ = PROMPTS[prompt["cli"]]
    matches = list(re.finditer(start, screen, re.M))
    if not matches:
        return prompt
    prompt["text"] = screen[matches[0].start():]
    if prompt["cli"] == "claude" and (len(matches) != 1 or not re.fullmatch(
            r"─{2,}\s*", prompt["text"].splitlines()[0])):
        return prompt
    lines = [line.strip() for line in prompt["text"].splitlines() if line.strip()]
    if (prompt["state"] != "blocked" or prompt["kind"] != "permission"
            or type(prompt["status_ms"]) is not int or lines[-1] != end):
        return prompt
    if any(marker in prompt["text"] for marker in ("…", "cannot be shown in full", "more lines", "view all")):
        prompt["actions"] = dict(a="deny", b="local", other="deny")
    elif lines.count(selected) == 1:
        prompt["actions"] = dict(a="allow", b="deny", other="deny")
    return prompt


def verify_prompt(space, ref, prompt):
    try:
        t = space.target(ref)
        require(t["labels"]["mgr.kind"] == "persona")
        current = capture(space, ref, t)
    except hc.ERRORS:
        raise hc.Failure("rejected", 1, cause="screen_changed") from None

    def comparable(value):
        return dict(value, text=re.sub(r"[\s─╌]", "", value["text"]))

    require(comparable(current) == comparable(prompt), "screen_changed")


def check_prompt(item, q, space):
    require(item["state"] in OPEN, "transition")
    require(not q.get("closed"), "closed")
    require(q["scene"] == "cli_prompt" and q.get("prompt"), "local_only")
    answer = q["answer"]
    require(answer, "unanswered")
    require(answer["by"] == "user" and answer.get("via") == "supervisor" and q.get("received_at"), "answer_by")
    require("applied" not in q, "used")
    check_corrections(item)
    prompt = q["prompt"]
    action = prompt["actions"].get(answer.get("choice"))
    require(action in ("allow", "deny") and len(q["terminals"]) == 1, "local_only")
    ref, = q["terminals"]
    if action == "allow":
        check_permission(answer["quote"], q["number"])
    verify_prompt(space, ref, prompt)
    return ref, action


def apply_prompt(original, question, space):
    # Reopen the record after each unlocked wait so concurrent edits survive.
    def reload_question():
        item = load(FILES / (original["id"] + ".json"))
        require(item and item["id"] == original["id"] and item["root"] == space.root, "identity")
        q = next((q for q in item["questions"] if q["id"] == question["id"]), None)
        require(q, "not_found")
        return item, q

    time.sleep(3.5)
    with state_lock(), space.space_lock():
        data = space.authorize()
        require((data.get("handoff") or {}).get("state") != "offered", "offered")
        me = hc.get(space.me.split("@")[0])
        require(hc.ref(me) == space.me and me["state"] == "live" and space.owns(me)
                and me["labels"]["mgr.kind"] == "manager" and hc.inside(me.get("pid")), "not_manager")
        item, q = reload_question()
        ref, action = check_prompt(item, q, space)
        require(item.get("corrections") == original.get("corrections"), "corrections_waiting")
        require(all(q[k] == question[k] for k in ("answer", "prompt", "terminals")), "screen_changed")
        prompt = q["prompt"]
        key = PROMPTS[prompt["cli"]][-1] if action == "allow" else "esc"
        applied = q["applied"] = dict(at=stamp(), action=action, result="unknown")
        save(item)
        try:
            proc = subprocess.Popen(["hc", "keys", ref.split("@")[0], key],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            raise hc.Failure("unknown", 3, question_id=q["id"]) from None

    try:
        with proc:
            try:
                rc = proc.wait(timeout=5)
            finally:
                if proc.poll() is None:
                    proc.kill()
        deadline = time.monotonic() + 5
        while rc == 0 and (remaining := deadline - time.monotonic()) > 0:
            now = prompt_identity(space.target(ref, timeout=remaining))
            if any(now[k] != prompt[k] for k in ("turn", "status_ms", "state")):
                with state_lock():
                    item, q = reload_question()
                    require(q.get("applied") == applied)
                    q["applied"]["result"] = "pressed"
                    save(item)
                    return q["applied"]
            time.sleep(min(.1, remaining))
    except (subprocess.TimeoutExpired, *hc.ERRORS):
        pass
    raise hc.Failure("unknown", 3, question_id=question["id"])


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
    if q.get("due") and not q.get("due_notified") and age(q["due"]) >= 0:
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
    if state == "sha_changed" and item["questions"]:
        latest = item["questions"][-1]
        reply = latest["answer"] or {}
        if not latest.get("closed") and reply.get("pr_error") and reply.get("choice", "a") == "a":
            close(item, latest, state)
            latest["notify_closed"] = True
            save(item)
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
        key = (q["id"], q.get("rev", 1))
        if q["scene"] == "cli_prompt" and key in readings:
            complete, unknown = prompt_state(q, readings[key])
            if complete:
                close(item, q, "cli_prompt")
                q["notify_closed"] = True
        if not q.get("closed"):
            observe_rechecks(q, unknown)
        if q != before:
            save(item)


class Inbox:
    def __init__(self, portfolio, *, read_only=False):
        self.portfolio = portfolio
        self.items = list(records())
        self.goals = {}
        # Daily reports and questions share the numeric /i/ URLs.
        last_web = max((int(p.stem) for p in WEB.glob("*.json") if p.stem.isdecimal()), default=0)
        last_question = max((q.get("number", 0) for d in self.items for q in d["questions"]), default=0)
        self.next_number = max(last_question, last_web) + 1
        legacy = []
        for d in self.items:
            if not read_only and d["state"] == "sent":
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
                if d["state"] in OPEN and "number" not in q:
                    legacy.append((d, q))
                allowed = (d.get("kind") != "direct" and d["project"] not in portfolio.closing
                           and q["scene"] in portfolio.policy["supervisor_answers"])
                q["answerer"] = "supervisor" if allowed and not (
                    q.get("escalated") or q.get("unattended") or q.get("user_only")) else "user"
        # Both web submission/delivery and CLI commands load this view under
        # the state lock. Read-only views must reject stale approvals too.
        for d in self.items:
            check_merge_group(d, self.items, read_only)
        for d, q in sorted(legacy, key=lambda pair: pair[1]["at"]):
            q["number"] = self.next_number
            self.next_number += 1
            if not read_only:
                save(d)

    def user_questions(self):
        return sorted((q["number"], d["project"], q) for d in self.items if d["state"] in OPEN
                      for q in pending(d) if q["answerer"] == "user")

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
            for c in corrections_waiting([item]):
                if not c.get("delivered") or c.get("delivered_to") != recipient:
                    if consume:
                        c.update(delivered=True, delivered_to=recipient)
                        save(item)
                    return dict(event="correction", id=item["id"], question_id=c["question_id"], correction_id=c["id"])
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
                    return dict(event, event="answer")
                if (q in pending(item) and not q.get("unattended") and not q.get("escalated")
                        and (not available or age(q["at"]) >= self.portfolio.policy["unattended_minutes"] * 60)):
                    if consume:
                        q.update(unattended=stamp(), answerer="user")
                        save(item)
                    return dict(event, event="unattended")
            if notice == "merged":
                if consume:
                    item["pr_state"] = item.pop("pr_notice")
                    save(item)
                return dict(event="pr", id=item["id"], question_id=None, pr_state="merged")
        if not ready or not available or self.portfolio.error:
            return None
        sent = [d for d in items if d["state"] == "sent"]
        if len(sent) != 1 or not accepting(d for d in items if d["state"] != "sent"):
            return None
        item = sent[0]
        if age(item["history"][-1]["at"]) >= self.portfolio.policy["expire_minutes"] * 60:
            move(item, "expired")
            save(item)
            return None
        if consume:
            item["receiver_ref"] = space.me
            move(item, "received")
            save(item)
        return dict(event="directive", id=item["id"], question_id=None)
