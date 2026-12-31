"""Structured questions and the author's view of directive records."""
from datetime import date, datetime
import re
import time
import unicodedata

import mgr_hc as hc
from mgr_portfolio import STATE, load, parse, require, stamp, text, write

MERGE = [
    dict(label="この版を取り入れる（マージする）"),
    dict(label="直してほしい", when="変更の中身を見て、気になる点があるとき"),
    dict(label="取りやめる", when="この変更そのものが要らないとき"),
]
INTERNAL = re.compile(r"(?<![A-Za-z0-9-])(?:TASK-\d+|D-\d{8}-\d+|C-\d{3,})|(?<![a-fA-F0-9])[a-fA-F0-9]{40}(?![a-fA-F0-9])")
EXEMPT = re.compile(r"`[^`\n]+`|https?://[!-~]+")
SHAPE = ("JSON object: kind, title, background, if_ignored, blocks, blocked (task/project); "
         "decision: case, now, options[{label,result,good,bad,when?}], recommend{choice,reason}; "
         "action: steps[], effects, done_when, if_not_done")


def epoch(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo:
            return dt.timestamp()
    except (ValueError, TypeError, OverflowError):
        pass
    require(False, "invalid_time")


KANJI_NUMBER = r"[一二三四五六七八九十]+"
MARK = r"(?:[0-9]+[a-z]?|[a-zぁ-んァ-ヶ一二三四五六七八九十])"
BRACKETED = rf"[(\[{{【〔<〈《]\s*{MARK}\s*[)\]}}】〕>〉》]"
PLAN_MARK = (
    rf"(?:{BRACKETED}|(?:[0-9]+|[a-z])(?![a-z0-9ァ-ヶー])|[ァ-ヶ](?![ァ-ヶー])"
    rf"|{KANJI_NUMBER}(?=$|\W|[でをにはのがとも])|[あいうえお](?=$|\W|[でをにはの]))"
)
LABEL_PREFIX = re.compile(
    rf"{MARK}(?:$|\s*[.:、,)](?![0-9]))|{BRACKETED}"
    r"|[a-d](?:\s|\s*-(?![a-z0-9]))"
    r"|(?![234]d)[0-9]+[a-d](?![a-z0-9])|q\s*[0-9]"
    rf"|(?:案|選択肢|パターン|プラン)\s*{PLAN_MARK}"
    rf"|(?:第?[0-9]+|第{KANJI_NUMBER}|[a-dァ-ヶあいうえお])\s*案(?!内)"
)


def numbered_label(label):
    # NFKC loses the distinction between a circled number and an ordinary digit.
    label = label.strip()
    if unicodedata.category(label[0]) in ("No", "Nl") or re.match("[Ⓐ-ⓩ]", label):
        return True
    normalized = unicodedata.normalize("NFKC", label)
    return LABEL_PREFIX.match(normalized.lower()) or re.match(r"[a-d][ぁ-ヿ㐀-鿿々]", normalized)


DUE_HINT = "判断の期限は JSON の due に at（時差付き日時）か before（〜の前まで）と reason（理由、60字以内）を書いてください。"


def validate(raw, scene, *, target=None, terminals=None, github_only=False):
    try:
        card = parse(raw)
        require(isinstance(card, dict))
    except hc.Failure:
        raise hc.Failure("rejected", 1, cause="invalid", hint=SHAPE)
    errors = []
    total = 0
    merge = scene == "merge_approval"
    kind = card.get("kind")
    action = kind == "action"

    def check(obj, name, limit=None, prefix=""):
        nonlocal total
        value = obj.get(name)
        field = prefix + name
        if not text(value):
            errors.append(field + ": 必須の文字列")
            return
        if limit and len(value) > limit:
            errors.append(f"{field}: {limit}字以内")
        if re.search("前のメッセージ|上のメッセージ|先ほど|さきほど|さっき|前述", value):
            errors.append(field + ": この件だけで読める説明が必要")
        if re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", value):
            errors.append(field + ": 制御文字は使えません")
        if INTERNAL.search(value):
            errors.append(field + ": 内部番号・40桁の SHA は本文に使えません")
        total += len(EXEMPT.sub("", value))

    def keys(obj, allowed, prefix=""):
        for key in obj.keys() - set(allowed.split()):
            errors.append(prefix + key + ": 未対応の項目")

    if kind not in ("decision", "action"):
        errors.append("kind: decision / action")
    if scene == "cli_prompt" or github_only:
        if not action:
            errors.append("kind: action が必要")
    elif (merge or scene == "must_stop") and action:
        errors.append("kind: decision が必要")
    keys(card, "kind title background if_ignored blocks blocked target terminals related links due " +
         ("steps effects done_when if_not_done lapse" if action else "case now options recommend option_note"))
    for name, limit in (("title", 40), ("background", 250), ("if_ignored", 120)):
        check(card, name, limit)
    if text(card.get("title")) and card["title"].splitlines() != [card["title"]]:
        errors.append("title: 1行のみ")
    if card.get("blocks") not in ("project", "task", "none"):
        errors.append("blocks: project / task / none")
    if card.get("blocks") in ("task", "project"):
        check(card, "blocked", 60)
    elif "blocked" in card:
        errors.append("blocked: blocks が task か project のときだけ指定")
    if target is not None:
        if "target" in card and card["target"] != target:
            errors.append("target: 引数と不一致")
        card["target"] = target
    if "target" in card or scene == "must_stop":
        if not text(card.get("target")) or card["target"].splitlines() != [card["target"]]:
            errors.append("target: 対象1件が必要")
    if terminals:
        if "terminals" in card and card["terminals"] != terminals:
            errors.append("terminals: 引数と不一致")
        card["terminals"] = terminals
    if (scene == "cli_prompt") != ("terminals" in card):
        errors.append("terminals: cli_prompt のみ必須")
    for name, pattern in (("terminals", hc.REF), ("related", re.compile(r"Q[1-9]\d*")),
                          ("links", re.compile(r"https?://[^\s]+"))):
        if name in card:
            values = card[name]
            if not isinstance(values, list) or not values or not all(text(v) and pattern.fullmatch(v) for v in values):
                errors.append(name + ": 形式が不正な配列")
    if "due" in card:
        due = card["due"]
        if action or not isinstance(due, dict) or set(due) not in ({"at", "reason"}, {"before", "reason"}):
            errors.append("due: " + DUE_HINT)
        else:
            check(due, "reason", 60, "due.")
            if "before" in due:
                check(due, "before", prefix="due.")
                if text(due["before"]) and not re.fullmatch(".+の前まで", due["before"]):
                    errors.append("due.before: 〜の前まで の形が必要")
            else:
                try:
                    epoch(due["at"])
                except hc.Failure:
                    errors.append("due.at: 時差付き日時が必要")
    if action:
        if "lapse" in card:
            lapse = card["lapse"] if isinstance(card["lapse"], dict) else {}
            keys(lapse, "on what", "lapse.")
            check(lapse, "what", 30, "lapse.")
            if text(lapse.get("what")) and lapse["what"].splitlines() != [lapse["what"]]:
                errors.append("lapse.what: 1行のみ")
            try:
                on = lapse.get("on")
                if date.fromisoformat(on).isoformat() != on:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append("lapse.on: YYYY-MM-DD の日付が必要")
        steps = card.get("steps")
        if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
            errors.append("steps: 1〜8個")
        if isinstance(steps, list):
            for i, step in enumerate(steps):
                check({str(i): step}, str(i), 200, prefix="steps.")
        for name, limit in (("effects", 200), ("done_when", 80), ("if_not_done", 100)):
            check(card, name, limit)
    else:
        check(card, "case", 150)
        check(card, "now", 120)
        options = card.get("options")
        if not isinstance(options, list):
            options = []
        if merge and len(options) != 3:
            errors.append("options: マージ確認は3個")
        elif not 2 <= len(options) <= 4:
            errors.append("options: 2〜4個")
        for i, option in enumerate(options):
            prefix = f"options.{i}."
            if not isinstance(option, dict):
                errors.append(prefix + "オブジェクトが必要")
                continue
            keys(option, "label when result good bad", prefix)
            if merge and i < len(MERGE):
                for name in ("label", "when"):
                    if name in option and option[name] != MERGE[i].get(name):
                        errors.append(prefix + name + ": マージ確認では固定")
                option.update(MERGE[i])
            else:
                check(option, "label", 40, prefix)
                if text(option.get("label")) and numbered_label(option["label"]):
                    errors.append(prefix + "label: 先頭に番号や記号は不要")
                if "when" in option:
                    check(option, "when", 40, prefix)
            for name in ("result", "good", "bad"):
                check(option, name, 80, prefix)
        rec = card.get("recommend")
        if not isinstance(rec, dict):
            rec = {}
        keys(rec, "choice reason", "recommend.")
        if rec.get("choice") not in ["none", *"abcd"[:len(options)]]:
            errors.append("recommend.choice: 選択肢の記号または none")
        check(rec, "reason", 80, "recommend.")
        if "option_note" in card:
            check(card, "option_note", 100)
    limit = 1200 if action else 900
    if total > limit:
        errors.append(f"全体: {limit}字以内")
    if errors:
        raise hc.Failure("rejected", 1, cause="invalid", errors=errors, hint=SHAPE)
    if merge:
        url = target.split()[0]
        card["links"] = list(dict.fromkeys([url, *card.get("links", [])]))
    return card


LEGACY = STATE / "question-numbers.json"


def number_questions(items):
    # Call under state_lock. Only the mapping for old records is stored separately.
    legacy = load(LEGACY, {})
    questions = [q for item in items for q in item["questions"]]
    used = list(legacy.values()) + [q["number"] for q in questions if "number" in q]
    n = max((int(key[1:]) for key in used), default=0)
    old = [q for q in questions if "number" not in q]
    changed = False
    for q in sorted(old, key=lambda q: epoch(q["at"])):
        if q["id"] not in legacy:
            n += 1
            legacy[q["id"]] = f"Q{n}"
            changed = True
        q["number"] = legacy[q["id"]]
    if changed:
        write(LEGACY, legacy)
    return f"Q{n+1}"


def answer_numbers(questions, *, lookup=False):
    # mgr-hc commands read raw records without the state lock. Never allocate
    # numbers here, even if a legacy record has no mapping yet.
    legacy = {}
    if lookup and any("number" not in q for q in questions):
        try:
            legacy = load(LEGACY, {})
        except hc.ERRORS:
            pass
    ids = []
    for q in questions:
        number = q.get("number") or (legacy.get(q["id"]) if isinstance(legacy, dict) else None)
        ids.append(number if isinstance(number, str) and re.fullmatch(r"Q[1-9]\d*", number) else q["id"])
    return ids


def deadline(q):
    due = q.get("due")
    if isinstance(due, dict):
        return due.get("at")
    return due if due and not due.endswith("の前まで") else None


def event(q, kind, actor, via, reason, at=None):
    events = q.setdefault("events", [])
    events.append(dict(seq=len(events)+1, at=at or stamp(), event=kind, actor=actor, via=via, reason=reason))


CONNECTORS = r"[\W_はのでがを案番]*"
CONNECTOR_RUN = re.compile(CONNECTORS)
LETTER = r"[a-d](?![a-z0-9])"
# A quoted answer still counts. Only the URL itself is ignored.
QUOTE_URL = re.compile(r"https?://[a-z0-9._~:/?#@!$&*+%=-]+")
DONE_WORD = r"(?:済んだ|済みました|終わった|終わりました|完了)"
NEGATION = r"し(?:てい?)?(?:な|ませ)|でき(?:な|ませ)|とは|わけ(?:では|じゃ)|か(?!ら)|前"
ACTION_WORD = re.compile(
    rf"(?P<unfinished>未完了|まだ|[てで]い?(?:ない|なかった|ません)|終わ(?:らな|りませ)|でき(?:な|ませ)"
    rf"|{DONE_WORD}(?={NEGATION}))"
    rf"|(?P<done>{DONE_WORD})|(?P<skip>しない|しません|やらない|やりません)"
)
EXPLICIT = re.compile(r"(?<![a-z0-9])q\s*([0-9]+)")
BARE = re.compile(r"(?<![a-z0-9.])([0-9]+)")
JOIN = re.compile(r"[\W_とも]*")


def quote_sections(q, normalized):
    number = q["number"][1:]
    refs = list(EXPLICIT.finditer(normalized))
    if not refs and "kind" in q:
        for match in BARE.finditer(normalized):
            start = CONNECTOR_RUN.match(normalized, match.end()).end()
            tail = normalized[start:start+2]
            if (re.match(LETTER, tail) or (match[1] == number and re.match("[a-d]", tail))
                    or (q["kind"] == "action" and ACTION_WORD.match(normalized, start))):
                refs.append(match)
    if not refs:
        return [normalized], False, False
    numbers = {m[1] for m in refs}
    require(number in numbers, "quote_mismatch")
    # Walk backwards so a list of numbers joined by punctuation can share one answer.
    sections = []
    end, following = len(normalized), None
    for match in reversed(refs):
        part = normalized[match.end():end]
        if following is not None and "?" not in part and JOIN.fullmatch(part):
            part = following
        if match[1] == number:
            sections.append(part)
        end, following = match.start(), part
    return sections, True, len(numbers) > 1


def match_quote(q, quote, choice):
    normalized = QUOTE_URL.sub(" ", unicodedata.normalize("NFKC", quote).lower()).strip()
    sections, numbered, multiple = quote_sections(q, normalized)
    if "kind" not in q:
        return
    for part in sections:
        question = (numbered and re.match(r"[\W_]*\?", part)) or re.match(CONNECTORS + r"[a-d]\s*\?", part)
        require(not question, "not_an_answer")
    if choice == "other":
        return
    for part in sections:
        if q["kind"] == "decision":
            require(not re.match(CONNECTORS + "[a-d][a-z0-9]", part), "quote_mismatch")
            letters = set(re.findall(r"(?<![a-z0-9])" + LETTER, part))
            require(letters == {choice} or (not multiple and not letters), "quote_mismatch")
        else:
            require(not re.match(CONNECTORS + LETTER, part), "quote_mismatch")
            word = ACTION_WORD.search(part)
            require(word.lastgroup == choice if word else not multiple, "quote_mismatch")


def selection(q, data):
    require(type(data["rev"]) is int)
    if data["rev"] != q["rev"]:
        raise hc.Failure("rejected", 1, cause="changed", question=q)
    choice = data["choice"]
    labels = {"done": "済んだ", "skip": "しない"}
    if q["kind"] == "decision":
        labels = {key: option["label"] for key, option in zip("abcd", q["options"])}
        labels["other"] = "その他"
    require(text(choice) and choice in labels, "invalid_choice")
    if "text" in data or choice == "other":
        require(text(data.get("text")), "invalid_text")
    label = labels[choice]
    return dict(title=q["title"], choice=choice, label=label, text=data.get("text", label))


def calendar_day(dt):
    day = "月火水木金土日"[dt.weekday()]
    return f"{dt.year}年{dt.month}月{dt.day}日（{day}）"


def date_text(at):
    dt = datetime.fromisoformat(at).astimezone()
    return f"{calendar_day(dt)}{dt:%H:%M}"


def duration(seconds):
    if seconds < 60:
        return "1分未満"
    if seconds < 3600:
        return f"{seconds//60}分"
    return f"{seconds//3600}時間{seconds%3600//60}分"


def priority(q, now):
    due = deadline(q)
    blocked = q.get("blocked")
    if q.get("blocks") == "project":
        reason = "このプロジェクトで AI が進められる作業がありません。"
        return 0, "急ぎ", reason + (f"止まっているもの: {blocked}。" if blocked else "")
    if due and epoch(due) <= now + 86400:
        reason = "期限を過ぎています。" if epoch(due) < now else "期限まで24時間以内です。"
        return 0, "急ぎ", reason + (f"止まっている AI の作業: {blocked}。" if blocked else "")
    if q.get("blocks", "task") == "task":
        what = "この操作" if kind(q) == "action" else "答え"
        work = f"の次の作業が止まっています: {blocked}。" if blocked else "の作業1つが止まっています。"
        return 1, "AI の作業が停止中", f"{what}を待って、AI " + work
    what = "この操作" if kind(q) == "action" else "答え"
    return 2, "待っている作業なし", f"{what}を待って止まっている AI の作業はありません。"


def sort_key(q, now):
    due = deadline(q)
    when = epoch(due) if due else float("inf")
    if q.get("lapse"):
        when = datetime.fromisoformat(q["lapse"]["on"]).timestamp()
    return (priority(q, now)[0], when, not q.get("due"), epoch(q["at"]), int(q["number"][1:]))


def waiting_user(projects, now=None):
    now = time.time() if now is None else now
    entries = [dict(project=p["id"], manager=p["manager"], question=q)
               for p in projects for q in p["questions"] if q["answerer"] == "user"]
    return sorted(entries, key=lambda w: (kind(w["question"]) == "action", sort_key(w["question"], now)))


def kind(q):
    return q.get("kind") or ("action" if q.get("scene") == "cli_prompt" or q.get("github_only") else "decision")


def location(shown, ref, fallback):
    pair = shown.get(ref)
    if pair:
        space, tab = pair
        return f'Herdr のタブのまとまり「{space["name"]}」にある「{tab["name"]}」のタブ'
    return fallback


def reply(q, supervisor, manager):
    number = q["number"]
    where = f"統括役（全体の窓口の AI。{supervisor}）か担当 manager（{manager}）の入力欄"
    if q["state"] != "waiting":
        return f"回答の受付は終了しました。質問は{where}に「{number} ? 聞きたいこと」と書いてください。"
    if q["kind"] == "action":
        local = q["scene"] == "cli_prompt" or q.get("github_only")
        if local:
            place = "GitHub"
            if not q.get("github_only"):
                place = "、".join(q["locations"]) or "確認画面の出ている端末"
            guide = f"操作は{place}だけで行います。完了の報告は不要です。"
            if q["legacy"]:
                return f"{guide}分からない点は{where}に「{number} ? 聞きたいこと」と書いてください。"
        else:
            guide = "操作は手順にある場所で行います。"
        choices = f"「{number} しない」"
        if not local:
            choices = f"「{number} 済んだ」か" + choices
    else:
        guide = ""
        letters = list("abcd"[:len(q.get("options", []))])
        if q["scene"] == "merge_approval" and letters:
            letters[1] = "b 直す点"
        choices = "、".join(f"「{number} {letter}」" for letter in letters)
        if not choices:
            choices = f"「{number} 選んだ内容」"
    suffix = ""
    if q["kind"] == "decision" and not q["legacy"]:
        suffix = f"条件は続けて書けます。どの選択肢でもなければ、{number} に続けて言葉で書いてください。"
    if q["scene"] == "merge_approval" and not q["legacy"] and not q.get("github_only"):
        sha = q["target"].split()[-1][:7]
        suffix += (f"「{number} a」と答えると、AI がこの版（{sha}）をマージします。"
                   "あなたの操作は要りません。内容が変わったら、改めて聞きます。"
                   f"「{number} c」と答えると、AI がこの PR をマージせずに閉じます。"
                   "ブランチは残すので、後で開き直せます。")
    return (f"{guide}{where}に{choices}を書いて送ってください。"
            f"分からない点は「{number} ? 聞きたいこと」と書いてください。" + suffix)


def active_terminals(q):
    refs = q.get("terminals", {})
    if isinstance(refs, dict):
        return [ref for ref, start in refs.items() if not start.get("ended")]
    return list(refs)


def describe(q, project, manager, supervisor, state, now, shown=None):
    row = dict(q, project=project, owner="manager", manager=manager, state=state, kind=kind(q),
               legacy="kind" not in q, rev=q.get("rev", 1), events=q.get("events", []))
    if row["legacy"]:
        row["title"] = "旧形式 " + " ".join(q["body"].split())[:40]
    if "terminals" in row:
        row["terminals"] = list(row["terminals"])
    if q["scene"] == "cli_prompt":
        row["locations"] = list(dict.fromkeys(location(shown or {}, ref, "確認画面の出ている端末")
                                              for ref in active_terminals(q)))
    if q.get("options"):
        row["options"] = [dict(opt, choice=key) for key, opt in zip("abcd", q["options"])]
    if q["scene"] == "merge_approval" and q.get("target"):
        row["links"] = list(dict.fromkeys([q["target"].split()[0], *q.get("links", [])]))
    _, row["urgency"], row["urgency_reason"] = priority(q, now)
    row["started"] = date_text(q["at"])
    row["wait_seconds"] = max(0, int(now - epoch(q["at"])))
    due = q.get("due")
    if row["kind"] == "action":
        row["deadline"] = "ありません。"
        if "lapse" in row:
            lapse = row["lapse"]
            day = calendar_day(date.fromisoformat(lapse["on"]))
            row["lapse_text"] = day + "に、" + lapse["what"]
            row["deadline"] = f'締め切りはありませんが、{day}に次のことが起きます: {lapse["what"]}。'
    elif isinstance(due, dict):
        when = date_text(due["at"]) if "at" in due else due["before"]
        row["deadline"] = when + "（" + due["reason"] + "）"
    else:
        row["deadline"] = date_text(due) if deadline(q) else due or "ありません"
    row["reply"] = reply(row, supervisor, manager)
    if q["answer"]:
        row["answer_seconds"] = max(0, int(now - epoch(q["answer"]["at"])))
    return row


SECTIONS = (("decisions", "判断"), ("actions", "作業"), ("unfinished", "答えたが、まだ終わっていない"),
            ("recent", "最近済んだもの"))


END_REASONS = {"sha_changed": "PR の内容が変わったため", "merged": "PR がマージされたため",
               "closed": "PR が閉じられたため", "cli_prompt": "確認画面が終わったため",
               "accepted": "マージの確認をやめ、作業に戻ったため"}
CHOICES = {"done": "済んだ", "skip": "しない", "other": "選択肢以外の返答"}


def summary(row):
    state = row["state"]
    if state == "waiting":
        check = "（まだ必要か確認中）" if row.get("recheck") else ""
        lapse = "（" + row["lapse_text"] + "）" if "lapse_text" in row else ""
        return f'{row["urgency"]}　{row["title"]}{lapse}{check}　{duration(row["wait_seconds"])}'
    if state in ("withdrawn", "closed"):
        label = "取り下げ" if state == "withdrawn" else "自動終了"
        if row.get("after_update"):
            label = "後から取り消し"
        reason = row["reason"]
        if state == "closed" or (reason == "accepted" and not row.get("answer")):
            reason = END_REASONS.get(reason, "前提が変わったため")
        return f'{label}　{row["title"]}　{" ".join(reason.split())}'
    answer = row.get("answer") or {}
    choice = answer.get("choice", "")
    prefix = CHOICES.get(choice, choice) + "　"
    if state == "unreceived":
        return prefix + "担当がまだ受け取っていません（" + duration(row["answer_seconds"]) + "）"
    if state == "unknown":
        return prefix + "受け取り不明"
    if state == "execution":
        return prefix + "受け取り済み・実行待ち"
    return prefix + "済み　" + row["title"]


def listing(data, show_all):
    lines = []
    for key, name in SECTIONS:
        rows = data[key]
        lines.append(f"{name} {len(rows)}件")
        for row in rows if show_all else rows[:5]:
            lines.append(f'  {row["number"]}　{summary(row)}')
        if not show_all and len(rows) > 5:
            lines.append(f"  ほか {len(rows)-5}件")
    for entry in data["direct"]:
        lines.append(f'ほかに、直接頼んだ作業で返事を待っているもの: {entry["project"]} '
                     f'{entry["count"]}件（{entry["location"]}）')
    for place in data["unasked"]:
        lines.append("ほかに、質問が登録されないまま止まっている可能性があるもの: " + place)
    return "\n".join(lines)


def detail(row):
    name = "判断" if row["kind"] == "decision" else "作業"
    lines = [f'{row["number"]}　{name}・{row["urgency"]}', row["title"],
             "プロジェクト: " + row["project"], "待ち始め: " + row["started"],
             "急ぎの度合い: " + row["urgency_reason"]]
    if row["state"] != "waiting":
        lines.append(summary(row))
    elif row.get("recheck"):
        lines.append("まだ必要か確認中")
    if row["legacy"]:
        lines.append(row["body"])
    else:
        lines.append("背景: " + row["background"])
        if name == "判断":
            rec = row["recommend"]
            lines.extend(["実際の場面: " + row["case"], "今の動き: " + row["now"], "選択肢"])
            for opt in row["options"]:
                letter = opt["choice"]
                mark = "（おすすめ）" if rec["choice"] == letter else ""
                when = "（" + opt["when"] + "）" if "when" in opt else ""
                lines.extend([f'{letter}. {opt["label"]}{mark}{when}', "  選ぶと: " + opt["result"],
                              "  良い点: " + opt["good"], "  悪い点: " + opt["bad"]])
            if row.get("option_note"):
                lines.append(row["option_note"])
            lines.append(("おすすめなし: " if rec["choice"] == "none" else "おすすめの理由: ") + rec["reason"])
        else:
            lines.append("すること")
            lines.extend(f"{i}. {step}" for i, step in enumerate(row["steps"], 1))
            lines.extend(["操作の影響: " + row["effects"], "完了の目印: " + row["done_when"],
                          "しない場合: " + row["if_not_done"]])
        lines.append("放置すると: " + row["if_ignored"])
    if row.get("target"):
        lines.append("対象: " + re.sub(r"\b([0-9a-fA-F]{7})[0-9a-fA-F]{33,57}\b", r"\1", row["target"]))
    if row.get("related"):
        lines.append("関連: " + "、".join(row["related"]))
    lines.extend(row.get("links", []))
    lines.extend(["期限: " + row["deadline"], "答える場所と答え方", row["reply"]])
    return "\n".join(lines)


def changed_since(row, since):
    dates = [row["at"], row.get("ended"), row.get("received_at"), (row.get("answer") or {}).get("at")]
    dates.extend(event["at"] for event in row["events"])
    return any(at and epoch(at) >= since for at in dates)
