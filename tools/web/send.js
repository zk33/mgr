function draftText(entry, options = {}) {
  const label = entry.choice === "other" ? "自分の言葉で答える" : entry.label || options[entry.choice];
  return [label, entry.words, entry.talk].filter(Boolean).join("\n");
}

const screenState = document.getElementById("send");
if (screenState) setup(screenState);
else if (document.body.dataset.view === "item") {
  // A withdrawn question may have disappeared while the phone was offline.
  try {
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith("web:" + location.pathname + ":")) continue;
      const entry = JSON.parse(localStorage.getItem(key));
      const content = draftText(entry);
      if (content) {
        const p = document.createElement("p");
        p.className = "message";
        p.textContent = "端末に残っている文\n" + content;
        document.getElementById("item").append(p);
      }
    }
  } catch { /* Storage unavailable. */ }
}

function setup(section) {
  const state = JSON.parse(section.dataset.state);
  const byId = id => document.getElementById(id);
  const choices = [...document.querySelectorAll('input[name="choice"]')];
  const selected = () => choices.find(input => input.checked)?.value ?? null;
  const words = byId("words"), talk = byId("talk"), answer = byId("answer");
  const warn = message => { byId("error").textContent = message; };
  const prefix = "web:" + location.pathname + ":";
  const id = () => Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
  const storageError = "この端末に保存できません。";
  const drafts = {};
  const restored = state.restored;
  const receipt = key => state.receipts.includes(key);

  function showDraft(entry) {
    const content = draftText(entry, entry.revision === state.revision ? state.options : {});
    if (content) byId("draft").textContent += "未送信\n" + content + "\n";
  }

  function store(entry) {
    localStorage.setItem(prefix + entry.id, JSON.stringify(entry));
    return entry;
  }

  // A receipt for a pending answer only acknowledges the hold. Keep both
  // parts locally until the directive itself records that submission.
  function remember(data, entries) {
    const parts = [];
    if (data.choice) parts.push({ kind: "answer", words: data.text, choice: data.choice, label: state.label });
    const comment = data.choice ? data.comment : data.text;
    if (comment) parts.push({ kind: "comment", talk: comment, token: data.comment_id });
    for (const part of parts) {
      if (entries.some(e => e.kind === part.kind &&
        (e.sent === data.id || (part.token && e.token === part.token)))) continue;
      entries.push(store({ ...part, id: id(), revision: data.revision, at: Date.now(),
        sent: data.id, via: "answer" }));
    }
  }

  function entries() {
    return Object.keys(localStorage).filter(k => k.startsWith(prefix))
      .map(k => JSON.parse(localStorage.getItem(k))).filter(Boolean);
  }

  try {
    const all = entries();
    const marker = "restored:" + location.pathname;
    if (restored.id && localStorage.getItem(marker) !== restored.id) {
      remember(restored, all);
      localStorage.setItem(marker, restored.id);
    }
    for (const entry of all.sort((a, b) => b.at - a.at)) {
      if (entry.token && receipt(entry.token)) {
        localStorage.removeItem(prefix + entry.id);
        continue;
      }
      if (entry.sent && receipt(entry.sent)) {
        if (entry.via === "comment" || entry.sent === state.delivered) {
          localStorage.removeItem(prefix + entry.id);
          continue;
        }
        if (entry.sent === state.pending?.id) continue;
        // An undo or a failed recheck needs a fresh submission number.
        delete entry.sent;
        delete entry.via;
        store(entry);
      }
      if (drafts[entry.kind] || (entry.kind === "answer" && !words)) showDraft(entry);
      else drafts[entry.kind] = entry;
    }
  } catch {
    warn(storageError);
    if (!state.pending) return;
  }

  if (drafts.answer?.revision === state.revision) {
    for (const input of choices) input.checked = input.value === drafts.answer.choice;
  }
  if (words) words.value = drafts.answer?.words || "";
  talk.value = drafts.comment?.talk || "";
  if (Object.values(drafts).some(d => d.revision !== state.revision)) warn("内容が変わりました。もう一度確認してください。");

  function save(kind, sent, via, attached) {
    const previous = drafts[kind];
    const fields = kind === "answer" ? { choice: selected(), words: words.value } : { talk: talk.value };
    const entry = { ...fields, kind, revision: state.revision, at: Date.now(), sent, via, attached };
    if (entry.choice) entry.label = state.options?.[entry.choice];
    if (kind === "comment") {
      entry.token = previous?.talk === talk.value && previous.token ? previous.token : id();
    }
    try {
      // A different tab may have continued editing the same draft.
      const unchanged = previous && localStorage.getItem(prefix + previous.id) === JSON.stringify(previous);
      // After a lost response the previous answer may still be pending on
      // the server. Editing another version must not overwrite that copy.
      const inFlight = previous?.via === "answer" && previous.sent !== sent &&
        !(entry.token && entry.token === previous.token);
      entry.id = unchanged && !inFlight ? previous.id : id();
      drafts[kind] = store(entry);
      return true;
    } catch {
      warn(storageError);
      return false;
    }
  }

  function update() {
    if (words) words.placeholder = selected() === "other" ? "自分の言葉で答える" : "回答に添える文";
    if (byId("check")) byId("check").textContent = talk.value.trim() ? "コメントも送って確認済にする" : "確認済";
    if (answer && choices.length) {
      answer.disabled = !selected();
      answer.textContent = !state.fixed && talk.value.trim() ? "コメントも添えて答えを送る" : "この答えを送る";
    }
  }
  for (const field of [...choices, words, talk].filter(Boolean)) {
    field.addEventListener("input", () => { update(); save(field === talk ? "comment" : "answer"); });
  }
  update();

  async function post(payload) {
    const response = await fetch(location.pathname, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload), referrerPolicy: "same-origin"
    });
    const result = await response.text();
    if (!response.ok || result !== "saved") throw new Error(result);
  }

  async function send(action) {
    const choice = selected();
    if (action === "answer") {
      if (state.fixed && talk.value.trim()) return warn("先にコメントを送るか、消してください。");
      if (state.merge && choice === "a" && words.value) return warn("条件がある場合は「直してほしい」か「自分の言葉で答える」を選んでください。");
      if (choice === "other" && !words.value.trim()) return warn("答えを書いてください。");
    }
    if (action === "comment" && !talk.value.trim()) return warn("コメントを書いてください。");
    const payload = { action, revision: state.revision };
    if (action === "undo") {
      try {
        remember(state.pending, entries());
      } catch {
        // A full device must not prevent revoking an approval.
        warn(storageError);
      }
      payload.id = state.pending.id;
    }
    if (action === "comment") payload.text = talk.value;
    if (action === "answer") {
      payload.choice = choice;
      payload.text = words ? words.value : talk.value;
      if (words && !state.fixed && talk.value.trim()) payload.comment = talk.value;
    }
    if (action === "check" || action === "reopen") {
      payload.id = id();
      payload.base = state.checkId;
      if (action === "check" && talk.value.trim()) {
        if (!save("comment")) return;
        payload.comment = talk.value;
        payload.comment_id = drafts.comment.token;
      }
    } else if (action !== "undo") {
      const parts = [];
      if (action === "answer" && words) parts.push("answer");
      if (action === "comment" || !words || payload.comment) parts.push("comment");
      if (parts.includes("comment") && !drafts.comment?.token && !save("comment")) return;
      const previous = drafts[parts[0]];
      // Retry the exact request even when an unrelated field has changed.
      const same = previous?.via === action && previous.revision === state.revision &&
        parts.every(kind => drafts[kind]?.sent === previous.sent) &&
        !(action === "answer" && words && !payload.comment && previous.attached);
      payload.id = action === "comment" ? drafts.comment.token : same ? previous.sent : id();
      if (payload.comment) payload.comment_id = drafts.comment.token;
      for (const kind of parts) {
        if (!save(kind, payload.id, action, Boolean(payload.comment))) return;
      }
    }
    const fields = [...document.querySelectorAll("#item input, #send textarea, #send button")];
    for (const field of fields) field.disabled = true;
    try {
      await post(payload);
      location.reload();
    } catch (error) {
      for (const field of fields) field.disabled = false;
      update();
      if (error.message === "late") warn("間に合いませんでした。再読み込みしてください。");
      else if (["closed", "changed", "busy"].includes(error.message)) warn("送れませんでした。最新の内容を読み直してください。");
      else warn("送れませんでした。");
    }
  }
  for (const action of ["answer", "comment", "undo", "check", "reopen"]) {
    const button = byId(action);
    if (!button) continue;
    button.addEventListener("click", () => send(action));
    if (action !== "answer") button.disabled = false;
  }
  if (state.unread) post({ action: "seen", count: state.unread }).catch(() => {});
  if (state.pending) {
    const poll = setInterval(async () => {
      if (document.hidden || talk.value || talk.disabled) return;
      try {
        const response = await fetch(location.pathname);
        if (response.ok && !(await response.text()).includes('id="undo"') && !talk.value) {
          clearInterval(poll);
          location.reload();
        }
      } catch { /* Retry when the server returns. */ }
    }, 5000);
  }
}
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
