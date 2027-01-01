const screenState = document.getElementById("send");
if (screenState) setup(screenState);
else if (document.body.dataset.view === "item") {
  // A withdrawn question may have disappeared while the phone was offline.
  try {
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith("web:" + location.pathname + ":")) continue;
      const entry = JSON.parse(localStorage.getItem(key));
      const content = [entry.choice, entry.words, entry.talk].filter(Boolean).join("\n");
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
  let draft, key;
  try {
    // Keep competing tabs' unsent submissions separate.
    const keys = Object.keys(localStorage).filter(k => k.startsWith(prefix));
    const drafts = keys.map(k => JSON.parse(localStorage.getItem(k))).filter(Boolean);
    for (const entry of drafts) {
      if (!state.receipts.includes(entry.id)) continue;
      const old = prefix + entry.id;
      if (entry.action === "comment" && (entry.choice || entry.words || entry.base)) {
        // Acknowledging a comment must never consume a separate answer draft.
        Object.assign(entry, { id: id(), talk: "", action: undefined });
        localStorage.setItem(prefix + entry.id, JSON.stringify(entry));
      }
      localStorage.removeItem(old);
    }
    const unsent = drafts.filter(entry => !state.receipts.includes(entry.id)).sort((a, b) => b.at - a.at);
    draft = unsent[0] || {};
    key = prefix + (draft.id || id());
    for (const entry of unsent.slice(1)) showDraft(entry);
  } catch {
    warn(storageError);
    return;
  }

  function showDraft(entry) {
    const content = [entry.choice, entry.words, entry.talk].filter(Boolean).join("\n");
    if (content) byId("draft").textContent += "未送信\n" + content + "\n";
  }

  const restored = state.restored;
  if (restored.id && draft.base !== restored.id) {
    const previous = { choice: restored.choice, words: restored.choice ? restored.text : "",
      talk: restored.choice ? restored.comment : restored.text, revision: restored.revision };
    if (draft.words || draft.choice || draft.talk) showDraft(previous);
    else draft = previous;
  }
  if (answer && draft.revision === state.revision) {
    for (const input of choices) input.checked = input.value === draft.choice;
  }
  if (words) words.value = draft.words || "";
  else if (draft.words || draft.choice || (!answer && draft.action === "answer")) {
    showDraft(draft);
    key = prefix + id();
    draft = {};
  }
  talk.value = draft.talk || "";
  if (draft.revision && draft.revision !== state.revision) warn("内容が変わりました。もう一度確認してください。");

  function save(action) {
    const next = { choice: selected(), words: words?.value || "", talk: talk.value,
      revision: state.revision, action, at: Date.now(), base: restored.id };
    try {
      const stored = JSON.parse(localStorage.getItem(key));
      const competing = draft.id && (!stored || stored.at !== draft.at);
      const previous = key;
      if (competing || (draft.action && action !== draft.action)) key = prefix + id();
      next.id = key.slice(prefix.length);
      localStorage.setItem(key, JSON.stringify(next));
      if (!competing && previous !== key) localStorage.removeItem(previous);
      draft = next;
      return true;
    } catch {
      warn(storageError);
      return false;
    }
  }

  function update() {
    if (words) words.placeholder = selected() === "other" ? "自分の言葉で答える" : "回答に添える文";
    if (answer && choices.length) {
      answer.disabled = !selected();
      answer.textContent = !state.fixed && talk.value.trim() ? "コメントも添えて答えを送る" : "この答えを送る";
    }
  }
  for (const field of [...choices, words, talk].filter(Boolean)) {
    field.addEventListener("input", () => { update(); save(); });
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
    if (action !== "undo" && !save(action)) return;
    const payload = { action, id: draft.id, revision: state.revision };
    if (action === "undo") payload.id = state.pending.id;
    if (action === "comment") payload.text = talk.value;
    if (action === "answer") {
      payload.choice = choice;
      payload.text = words ? words.value : talk.value;
      if (words && !state.fixed && talk.value.trim()) payload.comment = talk.value;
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
  for (const action of ["answer", "comment", "undo"]) {
    byId(action)?.addEventListener("click", () => send(action));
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
