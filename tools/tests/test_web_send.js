// Run with node. Each open creates a fresh DOM, sharing only the phone's storage.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const code = require("node:fs").readFileSync(require.resolve("../web/send.js"), "utf8");

let serial = 0;
const phone = () => Object.assign(Object.create({
  getItem(k) { return this[k] ?? null; },
  setItem(k, v) { this[k] = v; },
  removeItem(k) { delete this[k]; }
}));

function open(storage, state, lost = false) {
  const fields = {};
  function field(name) {
    return fields[name] = { value: "", textContent: "", addEventListener(k, f) { this[k] = f; } };
  }
  field("send").dataset = { state: JSON.stringify({ revision: "v1", receipts: [], restored: {}, ...state }) };
  for (const name of ["talk", "error", "draft", "comment"]) field(name);
  const choices = [];
  if (state.daily) field(state.checkId ? "reopen" : "check").disabled = true;
  else if (state.pending) field("undo").disabled = true;
  else if (!state.delivered) {
    field("answer");
    if (!state.work) {
      field("words");
      for (const label of ["a", "b", "other"]) {
        const input = field(label);
        input.value = label;
        choices.push(input);
      }
    }
  }
  let request;
  vm.runInNewContext(code, {
    localStorage: storage, location: { pathname: "/i/1", reload() {} },
    window: { addEventListener() {} }, crypto: { getRandomValues: () => [++serial] },
    document: { getElementById: k => fields[k], querySelectorAll: s => s.startsWith("input") ? choices : [] },
    setInterval() {},
    async fetch(url, init) {
      request = JSON.parse(init.body);
      if (lost) throw Error("offline");
      return { ok: true, text: async () => "saved" };
    }
  });
  return Object.assign(fields, {
    type(k, text) { fields[k].value = text; fields[k].input(); },
    choose(k) { for (const c of choices) c.checked = c.value === k; fields[k].input(); },
    async send(k) { await fields[k].click(); return request; }
  });
}

async function restore(changed, reopenBeforeOtherPhone) {
  const storage = phone();
  let page = open(storage, {}, true);
  page.choose("b");
  page.type("words", "回答の原文");
  const first = await page.send("answer");
  const receipts = [first.id];
  page = open(storage, { pending: first, receipts });
  page.type("talk", "書きかけ");
  if (!changed) await page.send("undo");
  const state = { receipts, restored: first, revision: changed ? "v2" : "v1" };
  if (reopenBeforeOtherPhone) {
    page = open(storage, state);
    assert.equal(page.words.value, "回答の原文");
    assert.equal(Boolean(page.b.checked), !changed);
    assert.equal(page.talk.value, "書きかけ");
    page.type("talk", "書き足し");
    const comment = await page.send("comment");
    receipts.push(comment.id);
    page = open(storage, state);
    assert.equal(page.talk.value, "");
    assert.equal(page.words.value, "回答の原文");
    if (!changed) {
      const again = await page.send("answer");
      assert.notEqual(again.id, first.id);
      assert.equal(again.text, first.text);
    }
  }
  // Another device replaced the server's only restored copy.
  page = open(storage, { delivered: "another", receipts: [...receipts, "another"] });
  assert.match(page.draft.textContent, /回答の原文/);
}

async function otherPhone() {
  const storage = phone();
  let page = open(storage, {});
  page.choose("other");
  page.type("words", "自分の答え");
  const first = await page.send("answer");
  const receipts = [first.id];
  page = open(storage, { pending: first, receipts });
  assert.equal(page.undo.disabled, false);
  await page.send("undo");
  page = open(storage, { restored: first, receipts });
  assert.equal(page.words.value, first.text);
  assert.ok(page.other.checked);
  const second = open(phone(), { restored: first, receipts });
  second.choose("a");
  second.type("words", "別の文");
  const other = await second.send("answer");
  receipts.push(other.id);
  page = open(storage, { pending: other, receipts });
  assert.match(page.draft.textContent, /自分の言葉で答える/);
  assert.match(page.draft.textContent, /自分の答え/);
  page = open(storage, { delivered: other.id, receipts });
  assert.match(page.draft.textContent, /自分の答え/);
}

async function attached() {
  const storage = phone();
  let page = open(storage, {}, true);
  page.choose("b");
  page.type("words", "最初の回答");
  page.type("talk", "添えた文");
  const first = await page.send("answer");
  assert.equal((await page.send("comment")).id, first.comment_id);
  page.type("words", "別案");
  const receipts = [first.id];
  page = open(storage, { pending: first, receipts });
  page.type("talk", "次の文");
  await page.send("undo");
  page = open(storage, { restored: first, receipts });
  const content = [page.words.value, page.talk.value, page.draft.textContent].join(" ");
  for (const text of ["最初の回答", "別案", "添えた文", "次の文"]) assert.ok(content.includes(text));
}

async function retry() {
  const storage = phone();
  let page = open(storage, {}, true);
  page.type("talk", "質問");
  const first = await page.send("comment");
  page.choose("a");
  page.type("words", "追記");
  assert.deepEqual(await page.send("comment"), first);
  page = open(storage, {});
  assert.deepEqual(await page.send("comment"), first);
  assert.equal((await page.send("answer")).comment_id, first.id);
  page = open(storage, { receipts: [first.id] });
  assert.equal(page.talk.value, "");
  assert.equal(page.words.value, "追記");
}

async function work() {
  const storage = phone();
  let page = open(storage, { work: true });
  page.type("talk", "作業報告");
  const first = await page.send("answer");
  page = open(storage, { pending: first, receipts: [first.id] });
  await page.send("undo");
  page = open(storage, { work: true, restored: first, receipts: [first.id] }, true);
  assert.equal(page.talk.value, first.text);
  const second = await page.send("answer");
  assert.notEqual(first.id, second.id);
  page = open(storage, { work: true, restored: first, receipts: [first.id] });
  assert.deepEqual(await page.send("answer"), second);
  page = open(storage, { delivered: second.id, receipts: [first.id, second.id] });
  assert.equal(page.talk.value, "");
}

async function daily() {
  const storage = phone();
  let page = open(storage, { daily: true }, true);
  page.type("talk", "次の依頼");
  const check = await page.send("check");
  assert.equal(check.comment, "次の依頼");
  page = open(storage, { daily: true });
  assert.equal(page.talk.value, check.comment);
  page = open(storage, { daily: true, checkId: check.id, receipts: [check.id, check.comment_id] });
  assert.equal(page.talk.value, "");
  page.type("talk", "書きかけ");
  assert.equal((await page.send("reopen")).base, check.id);
  assert.equal(open(storage, { daily: true }).talk.value, "書きかけ");
}

(async () => {
  await daily();
  for (const changed of [false, true]) {
    for (const reopen of [false, true]) await restore(changed, reopen);
  }
  await otherPhone();
  await attached();
  await retry();
  await work();
})().catch(error => { console.error(error); process.exitCode = 1; });
