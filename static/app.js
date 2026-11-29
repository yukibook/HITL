// 画面ロジック: チャット一覧・チャット・保留中の要求・タイムラインを描画する。
// 過去の履歴は /api/chats/{id}/events から読み込み、以降は SSE のライブイベントで追記する。
const SAMPLES = {
  a: "来週、大阪に出張したいので手配をお願いします。",
  b: "2026-12-10 から 2026-12-12 まで、東京から大阪へ出張します。2泊でホテルも必要です。予算は 8 万円、目的は顧客との打ち合わせ。連絡先は taro.yamada@example.com / 090-1234-5678 です。",
  c: "2026-12-15 から 2026-12-18 まで、東京から福岡へ出張します。3泊で、ホテルは最高級の「ラグジュアリー天神」、航空券は JAL のビジネスを指定します。予算は特に気にしません。目的は役員同行の商談、連絡先は hanako.sato@example.com です。",
};
const STATUS = { idle: "未送信", running: "実行中…", waiting: "⏸ HITL 待ち", done: "完了", error: "エラー" };

const $ = (s) => document.querySelector(s);
const chatBox = $("#chat"), timeline = $("#timeline"), pendingBox = $("#pending");
let budgetLimit = 0, chats = [], pendingItems = [];
let currentChat = null, loading = false;
const rendered = new Set(), queued = [];

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const c of children) if (c != null) e.append(c);
  return e;
}
const time = (iso) => new Date(iso).toLocaleTimeString("ja-JP");
const dateTime = (iso) => new Date(iso).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });

async function api(path, body, method) {
  const opt = body !== undefined || method ? { method: method || "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) } : {};
  const r = await fetch(path, opt);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

// ---- 描画 ----
function addChat(kind, who, text) {
  chatBox.append(el("div", { class: `msg ${kind}` }, who ? el("span", { class: "who" }, who) : null, text));
  chatBox.scrollTop = chatBox.scrollHeight;
}

function addTimeline(ev) {
  const blocked = ev.kind === "HOOK" && ev.title.includes("ブロック");
  const detail = Object.entries(ev.detail || {})
    .filter(([, v]) => v !== null && v !== "" && !(typeof v === "object" && !Object.keys(v).length))
    .map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join("\n");
  const cls = `${ev.kind}${blocked ? " blocked" : ""}`;
  timeline.append(el("li", { class: cls },
    el("div", { class: "meta" }, el("span", { class: `k ${cls}` }, ev.kind), time(ev.ts)),
    el("div", { class: "title" }, ev.title),
    detail ? el("pre", {}, detail) : null));
  timeline.scrollTop = timeline.scrollHeight;
}

function renderEvent(ev) {
  if (rendered.has(ev.id)) return;
  rendered.add(ev.id);
  addTimeline(ev);
  if (ev.kind === "CHAT" && ev.title === "利用者の依頼") addChat("user", `あなた ${time(ev.ts)}`, ev.detail.text);
  else if (ev.kind === "CHAT") addChat("bot", `orchestrator ${time(ev.ts)}`, ev.detail.text);
  else if (ev.kind === "HITL" && ev.title.includes("一時停止")) addChat("note", "", `⏸ ${ev.title}`);
  else if (ev.kind === "HITL") addChat("note", "", `▶ ${ev.title}${ev.detail.reason ? `（理由: ${ev.detail.reason}）` : ""}`);
  else if (ev.kind === "SYSTEM" && ev.detail.error) addChat("note", "", `⚠ ${ev.title}: ${ev.detail.error}`);
  else if (ev.kind === "SYSTEM" && ev.title.startsWith("再起動")) addChat("note", "", `↻ ${ev.title}`);
}

function renderSidebar() {
  $("#chat-list").replaceChildren(...chats.map((c) => el("li", { class: c.chat_id === currentChat ? "active" : "", onclick: () => selectChat(c.chat_id) },
    el("span", { class: "t" }, c.title),
    el("span", { class: `s ${c.status}` }, `${STATUS[c.status] || c.status} ・ ${dateTime(c.updated_at)}`))));
  const cur = chats.find((c) => c.chat_id === currentChat);
  $("#chat-title").textContent = cur ? cur.title : "新しいチャット";
  $("#chat-status").textContent = cur && cur.status !== "idle" ? STATUS[cur.status] : "";
  const busy = cur && (cur.status === "running" || cur.status === "waiting");
  $("#send").disabled = $("#message").disabled = !!busy;
  $("#message").placeholder = busy
    ? (cur.status === "waiting" ? "保留中の要求（上）に回答・承認すると続きを実行します" : "実行中です…")
    : "出張の依頼を入力（Ctrl+Enter で送信）。同じチャット内では会話の続きとして扱われます";
}

function elapsed(iso) {
  const sec = Math.max(0, Math.floor((Date.now() - new Date(iso)) / 1000));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return `${h ? `${h}時間` : ""}${m}分${String(s).padStart(2, "0")}秒`;
}

function renderPending() {
  const mine = pendingItems.filter((p) => p.thread_id === currentChat);
  $("#pending-wrap").hidden = !mine.length;
  pendingBox.replaceChildren(...mine.map(card));
}

function card(p) {
  const send = async (payload, btns) => {
    btns.forEach((b) => (b.disabled = true));
    try { await api("/api/respond", { thread_id: p.thread_id, request_id: p.request_id, ...payload }); refreshState(); }
    catch (e) { addChat("note", "", `⚠ ${e.message}`); btns.forEach((b) => (b.disabled = false)); }
  };
  const head = el("div", { class: "row" },
    el("strong", {}, p.kind === "question" ? "❓ エージェントからの質問" : `🛂 実行前承認: ${p.tool}`),
    el("span", { class: "elapsed", "data-since": p.created_at }, `待機 ${elapsed(p.created_at)}`));
  if (p.kind === "question") {
    const input = el("textarea", { rows: 2, placeholder: "回答を入力" });
    const btn = el("button", { class: "primary", onclick: () => input.value.trim() && send({ answer: input.value.trim() }, [btn]) }, "回答して再開");
    return el("div", { class: "card" }, head, el("div", { style: "white-space: pre-wrap" }, p.question), input, el("div", { class: "row" }, el("span"), btn));
  }
  const over = p.amount != null && p.amount > budgetLimit;
  const amount = p.amount != null
    ? el("div", { class: over ? "over" : "" }, `見積額: ${p.amount.toLocaleString()} 円（上限 ${budgetLimit.toLocaleString()} 円）${over ? " ← 承認しても実行前フックでブロックされます" : ""}`)
    : null;
  const reason = el("input", { type: "text", placeholder: "却下理由（任意）: 例) ホテルは駅近にしてください" });
  const ok = el("button", { class: "primary", onclick: () => send({ approved: true }, [ok, ng]) }, "承認");
  const ng = el("button", { class: "danger", onclick: () => send({ approved: false, reason: reason.value.trim() }, [ok, ng]) }, "却下");
  return el("div", { class: "card" }, head, el("pre", {}, JSON.stringify(p.arguments, null, 2)), amount, reason, el("div", { class: "row" }, el("span"), el("span", {}, ok, " ", ng)));
}

// ---- 状態 ----
async function refreshState() {
  const st = await api("/api/state");
  budgetLimit = st.budget_limit;
  chats = st.chats;
  pendingItems = st.pending;
  const s = $("#status");
  const waiting = chats.filter((c) => c.status === "waiting").length;
  s.textContent = st.configured
    ? `Foundry 接続設定あり ／ 予算上限 ${budgetLimit.toLocaleString()} 円${waiting ? ` ／ HITL 待ちのチャット ${waiting} 件` : ""}`
    : "⚠ .env が未設定です（docs/SETUP.md を参照）";
  s.classList.toggle("warn", !st.configured);
  renderSidebar();
  renderPending();
}

async function selectChat(id) {
  currentChat = id;
  history.replaceState(null, "", id ? `#${id}` : location.pathname);
  chatBox.replaceChildren(); timeline.replaceChildren(); rendered.clear();
  renderSidebar(); renderPending();
  if (!id) return;
  loading = true;
  try { (await api(`/api/chats/${id}/events`)).forEach(renderEvent); }
  catch (e) { addChat("note", "", `⚠ 履歴を読み込めません: ${e.message}`); }
  loading = false;
  queued.splice(0).filter((ev) => ev.thread_id === currentChat).forEach(renderEvent);
}

async function newChat() {
  const c = await api("/api/chats", {});
  await refreshState();
  await selectChat(c.chat_id);
  $("#message").focus();
  return c.chat_id;
}

let refreshTimer = null;
function onLiveEvent(ev) {
  if (ev.thread_id === currentChat) loading ? queued.push(ev) : renderEvent(ev);
  if (["CHAT", "HITL", "SYSTEM"].includes(ev.kind)) { clearTimeout(refreshTimer); refreshTimer = setTimeout(refreshState, 100); }
}

// ---- 操作 ----
setInterval(() => document.querySelectorAll("[data-since]").forEach((e) => (e.textContent = `待機 ${elapsed(e.dataset.since)}`)), 1000);
document.querySelectorAll("[data-sample]").forEach((b) => b.addEventListener("click", () => ($("#message").value = SAMPLES[b.dataset.sample])));
$("#new-chat").addEventListener("click", () => newChat().catch((e) => addChat("note", "", `⚠ ${e.message}`)));

$("#chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = $("#message").value.trim();
  if (!message) return;
  try {
    const id = currentChat || (await newChat());
    await api(`/api/chats/${id}/messages`, { message });
    $("#message").value = "";
    refreshState();
  } catch (err) { addChat("note", "", `⚠ ${err.message}`); }
});
$("#message").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("#chat-form").requestSubmit(); });

function connect() {
  const es = new EventSource("/api/events");
  // 再接続時（サーバー再起動・0 台からの起動後など）は履歴を読み直して取りこぼしを防ぐ
  es.onopen = async () => { await refreshState(); if (currentChat) selectChat(currentChat); };
  es.onmessage = (m) => onLiveEvent(JSON.parse(m.data));
  es.onerror = () => { $("#status").textContent = "再接続中…（サーバー停止中または起動待ち）"; };
}

(async () => {
  await refreshState().catch(() => {});
  const fromHash = location.hash.slice(1);
  await selectChat(chats.some((c) => c.chat_id === fromHash) ? fromHash : (chats[0]?.chat_id ?? null));
  connect();
})();
