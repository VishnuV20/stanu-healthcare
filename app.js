"use strict";
const $ = (s, el = document) => el.querySelector(s);
const app = $("#app"), modal = $("#modal");
let meta = null;

const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const money = v => "₹" + Number(v || 0).toLocaleString("en-IN");
const nice = d => d ? new Date(d.slice(0, 10) + "T00:00").toLocaleDateString("en-IN", {day: "numeric", month: "short"}) : "";

async function api(path, data) {
  const res = await fetch("/api/" + path, data === undefined ? {} :
    {method: "POST", headers: {"Content-Type": "application/json", "X-CRM": "1"}, body: JSON.stringify(data)});
  const out = await res.json().catch(() => ({error: "Server error. Please try again."}));
  if (res.status === 401 && path !== "login") { meta = null; loginScreen(); }
  if (!res.ok) throw new Error(out.error || "Something went wrong.");
  return out;
}
let toastTimer;
function toast(text, bad) {
  const t = $("#toast");
  t.textContent = text; t.className = bad ? "bad" : ""; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.hidden = true, 4000);
}
const fail = e => toast(e.message, true);
function onSubmit(form, fn) {
  form.addEventListener("submit", async e => {
    e.preventDefault();
    const button = $("button[type=submit]", form);
    button.disabled = true;
    try { await fn(Object.fromEntries(new FormData(form))); } catch (err) { fail(err); }
    button.disabled = false;
  });
}
const click = (sel, fn, root = app) => root.querySelectorAll(sel).forEach(el =>
  el.addEventListener("click", async e => { try { await fn(el, e); } catch (err) { fail(err); } }));

/* ---------- login / first-time setup ---------- */
async function loginScreen() {
  const s = await api("state");
  modal.hidden = true;
  app.innerHTML = `<div class="login"><form class="panel">
    <h1>${esc(s.business)}</h1>
    <p>${s.setup ? "First-time setup: create the administrator account." : "Sign in to continue."}</p>
    ${s.setup ? `<label>Setup code (shown in the server window)<input name="code" required></label>
      <label>Business name<input name="business" required></label><label>Your name<input name="name" required></label>` : ""}
    <label>Username<input name="username" autocomplete="username" autocapitalize="none" required value="${s.demo ? "admin" : ""}"></label>
    <label>Password<input name="password" type="password" autocomplete="${s.setup ? "new-password" : "current-password"}" required value="${s.demo ? "demo1234" : ""}"></label>
    ${s.demo ? "<small>Demo mode with sample data. Just press Sign in.</small>" : ""}
    <button class="primary" type="submit">${s.setup ? "Create account" : "Sign in"}</button></form></div>`;
  onSubmit($("form"), async data => { await api(s.setup ? "setup" : "login", data); location.hash = "#home"; await start(); });
}

/* ---------- shell ---------- */
const NAV = [["home", "🏠", "Home"], ["leads", "📞", "Enquiries"], ["patients", "🧓", "Patients"], ["visits", "📅", "Visits"],
  ["tasks", "✅", "Tasks"], ["inbox", "💬", "Chats"], ["invoices", "🧾", "Billing"], ["users", "👥", "Staff"],
  ["reports", "📊", "Reports"], ["settings", "⚙️", "Settings"], ["test", "🧪", "Try chatbot"]];
const TITLES = {leads: "Enquiry", patients: "Patient", visits: "Visit", tasks: "Task", invoices: "Invoice", users: "Staff member"};

function allowed(key) {
  if (key === "home") return true;
  if (meta.access[key]) return meta.access[key].view;
  if (key === "inbox" || key === "reports") return meta.me.role !== "caregiver";
  return meta.me.role === "admin";
}
function shell(page) {
  const items = NAV.filter(n => allowed(n[0]));
  const link = ([k, i, t]) => `<a href="#${k}" class="${k === page ? "on" : ""}"><span aria-hidden="true">${i}</span> ${t}</a>`;
  const main4 = items.slice(0, 4);
  app.innerHTML = `<nav class="side"><div class="brand">${esc(meta.business)}</div>${items.map(link).join("")}
      <a href="#alerts" class="${page === "alerts" ? "on" : ""}">🔔 Alerts ${meta.unread ? `<span class="tag red">${meta.unread}</span>` : ""}</a>
      <a href="#logout">↩ Sign out</a></nav>
    <nav class="bottom">${main4.map(([k, i, t]) => `<a href="#${k}" class="${k === page ? "on" : ""}"><i>${i}</i>${t}</a>`).join("")}
      <a href="#more" class="${page === "more" ? "on" : ""}"><i>☰</i>More${meta.unread ? " •" : ""}</a></nav>
    <main id="view"></main>`;
  return $("#view");
}

async function route() {
  if (!meta) return;
  modal.hidden = true;
  const [page, id] = (location.hash.slice(1) || "home").split("/");
  if (page === "logout") { await api("logout", {}); meta = null; location.hash = ""; return loginScreen(); }
  try {
    meta = await api("meta");
    const view = shell(page);
    if (page === "home") await home(view);
    else if (meta.fields[page] && id) await detail(view, page, id);
    else if (meta.fields[page]) await list(view, page);
    else if (page === "inbox") id ? await thread(view, id) : await inbox(view);
    else if (page === "reports") await reports(view);
    else if (page === "settings") await settings(view);
    else if (page === "test") tester(view);
    else if (page === "alerts") await alerts(view);
    else more(view);
    window.scrollTo(0, 0);
  } catch (e) { fail(e); }
}

/* ---------- shared pieces ---------- */
const TONE = {New: "amber", Requested: "amber", Pending: "amber", Urgent: "red", Missed: "red", Lost: "grey",
  Cancelled: "grey", Done: "grey", Closed: "grey"};
const tag = (text, tone) => text ? `<span class="tag ${tone || TONE[text] || ""}">${esc(text)}</span>` : "";
const phoneLinks = p => p ? `<span class="actions"><a class="btn" href="tel:+${esc(p)}" aria-label="Call">📞</a><a class="btn" href="https://wa.me/${esc(p)}" target="_blank" rel="noopener" aria-label="WhatsApp">💬</a></span>` : "";

function summary(entity, r) {
  if (entity === "leads") {
    const due = r.next_followup && !["Won", "Lost"].includes(r.status) && r.next_followup <= meta.today;
    return [r.name || r.phone, [r.service, r.area, r.source].filter(Boolean).join(" · "),
      tag(r.status) + " " + (r.urgency === "Urgent" ? tag("Urgent") : "") + " " +
      (due ? tag((r.next_followup < meta.today ? "Overdue " : "Follow up ") + nice(r.next_followup), "red") : "")];
  }
  if (entity === "patients") return [r.name, [r.area, r.requirements].filter(Boolean).join(" · "),
    tag(r.status) + (r.caregiver_name ? " " + tag("👤 " + r.caregiver_name, "grey") : "")];
  if (entity === "visits") return [r.patient_name || r.lead_name, `${nice(r.visit_date)} ${r.visit_time} · ${r.service || "Visit"} · ${r.caregiver_name || "No caregiver yet"}`, tag(r.status)];
  if (entity === "tasks") return [r.title, `${r.assignee_name || "Unassigned"}${r.due_date ? " · due " + nice(r.due_date) : ""}`,
    tag(r.status) + (r.due_date && r.due_date < meta.today && ["Open", "In progress"].includes(r.status) ? " " + tag("Overdue", "red") : "")];
  if (entity === "invoices") return [`${r.patient_name} · ${money(r.amount)}`, `${r.number} · ${r.description} · ${nice(r.invoice_date)}`, tag(r.status)];
  return [r.name, [r.role, r.area, r.skills].filter(Boolean).join(" · "), tag(r.active ? r.availability : "Inactive", r.active ? (r.availability === "Available" ? "" : "amber") : "grey")];
}
function rows(entity, list, empty = "Nothing here yet.") {
  if (!list.length) return `<p class="empty">${empty}</p>`;
  return list.map(r => {
    const [title, sub, tags] = summary(entity, r);
    const quick = entity === "tasks" && ["Open", "In progress"].includes(r.status) ? `<button data-done="${r.id}">✓ Done</button>`
      : entity === "leads" || entity === "patients" ? phoneLinks(r.phone) : "";
    return `<div class="row"><a class="main" href="#${entity}/${r.id}"><b>${esc(title)}</b><small>${esc(sub)}</small>${tags}</a>${quick}</div>`;
  }).join("");
}
const bindDone = root => click("[data-done]", async el => { await api("records/tasks/" + el.dataset.done, {status: "Done"}); toast("Task done"); route(); }, root);

function field(f, value) {
  const req = f.required ? "required" : "";
  const label = esc(f.label) + (f.required ? " *" : "");
  const opts = (list, current) => list.map(([v, t]) => `<option value="${esc(v)}" ${String(v) === String(current ?? "") ? "selected" : ""}>${esc(t)}</option>`).join("");
  if (f.type === "check") return `<label class="check"><input type="checkbox" name="${f.name}" ${value ? "checked" : ""}> ${label}</label>`;
  if (f.type === "select") return `<label>${label}<select name="${f.name}">${opts(f.options.map(o => [o, o || "—"]), value)}</select></label>`;
  if (meta.options[f.type]) {
    const list = meta.options[f.type].map(p => [p.id, p.name + (p.availability && p.availability !== "Available" ? ` (${p.availability})` : "")]);
    return `<label>${label}<select name="${f.name}" ${req}>${opts([["", "— choose —"], ...list], value)}</select></label>`;
  }
  if (f.type === "textarea") return `<label class="wide">${label}<textarea name="${f.name}">${esc(value)}</textarea></label>`;
  if (f.type === "service") return `<label>${label}<input name="${f.name}" list="services" value="${esc(value)}"><datalist id="services">${meta.services.map(s => `<option value="${esc(s)}">`).join("")}</datalist></label>`;
  const type = f.type === "number" ? 'number" step="any" min="0' : f.type;
  return `<label>${label}<input type="${type}" name="${f.name}" value="${f.type === "password" ? "" : esc(value)}" ${req} ${f.type === "password" ? 'autocomplete="new-password"' : ""}></label>`;
}
const DEFAULTS = {leads: {consent: 1, status: "New", source: "Phone"}, patients: {consent: 1, status: "Active"},
  users: {active: 1, role: "caregiver"}, visits: {status: "Requested"}, invoices: {quantity: 1}, tasks: {}};

function formModal(entity, row, preset = {}) {
  const values = row || {...DEFAULTS[entity], ...preset};
  let fields = meta.fields[entity];
  if (meta.me.role === "caregiver") fields = fields.filter(f => (entity === "visits" ? ["status", "notes"] : ["status"]).includes(f.name));
  modal.innerHTML = `<form class="sheet"><h2>${row ? "Edit" : "New"} ${TITLES[entity].toLowerCase()}</h2>
    <div class="form">${fields.map(f => field(f, values[f.name])).join("")}</div>
    <p class="actions"><button class="primary" type="submit">Save</button><button type="button" data-close>Cancel</button></p></form>`;
  modal.hidden = false;
  click("[data-close]", () => modal.hidden = true, modal);
  const form = $("form", modal);
  $("input,select,textarea", form)?.focus();
  onSubmit(form, async data => {
    fields.filter(f => f.type === "check").forEach(f => data[f.name] = f.name in data);
    const saved = await api(`records/${entity}${row ? "/" + row.id : ""}`, data);
    modal.hidden = true; toast("Saved");
    if (row || location.hash.split("/")[0] === "#" + entity && !row) location.hash = `#${entity}/${saved.id}`;
    route();
  });
}

/* ---------- pages ---------- */
async function home(view) {
  const d = await api("dashboard");
  const quick = ["leads", "visits", "tasks"].filter(e => meta.access[e].create);
  const box = (title, entity, list, empty) => `<section class="panel"><h2>${title}</h2>${rows(entity, list, empty)}</section>`;
  view.innerHTML = `<div class="top"><h1>Hello, ${esc(meta.me.name)}</h1><div class="actions">${quick.map((e, i) => `<button class="${i ? "" : "primary"}" data-new="${e}">+ ${TITLES[e]}</button>`).join("")}</div></div>
    <div class="cards">${Object.entries(d.cards).map(([k, [v, link]]) => `<a class="stat" href="${link}"><b>${esc(v)}</b><span>${esc(k)}</span></a>`).join("")}</div>
    ${d.handovers.length ? `<section class="panel"><h2>💬 Customers waiting for a person</h2>${d.handovers.map(c => `<div class="row"><a class="main" href="#inbox/${c.id}"><b>${esc(c.name || "Customer")}</b><small>${esc(c.channel)}</small></a><span class="tag red">Reply</span></div>`).join("")}</section>` : ""}
    <div class="grid">${meta.access.leads.view ? box("Follow-ups due", "leads", d.followups, "All caught up 👍") + box("Appointment requests to confirm", "visits", d.requests, "No pending requests.") : ""}
    ${box("Upcoming visits", "visits", d.visits, "No confirmed visits.")}${box("Tasks due", "tasks", d.tasks, "No tasks due.")}</div>`;
  click("[data-new]", el => formModal(el.dataset.new));
  bindDone(view);
}

async function list(view, entity) {
  const status = meta.fields[entity].find(f => f.name === "status" || f.name === "role");
  view.innerHTML = `<div class="top"><h1>${NAV.find(n => n[0] === entity)[2]}</h1>${meta.access[entity].create ? `<button class="primary" data-new>+ New ${TITLES[entity].toLowerCase()}</button>` : ""}</div>
    <div class="filters"><input type="search" id="q" placeholder="Search name, mobile, area…" aria-label="Search">
    <select id="st" aria-label="Filter"><option value="">All</option>${status.options.map(o => `<option>${esc(o)}</option>`).join("")}</select></div>
    <section class="panel" id="rows"></section>`;
  let seq = 0;
  async function load() {
    const mine = ++seq;
    const params = new URLSearchParams({q: $("#q").value});
    if ($("#st").value) params.set(status.name, $("#st").value);
    const data = await api(`records/${entity}?${params}`);
    if (mine !== seq || !$("#rows")) return;
    $("#rows").innerHTML = rows(entity, data, "No records found.");
    bindDone($("#rows"));
  }
  $("#q").addEventListener("input", () => load().catch(fail));
  $("#st").addEventListener("change", () => load().catch(fail));
  click("[data-new]", () => formModal(entity));
  await load();
}

async function detail(view, entity, id) {
  const {row, notes, history, related} = await api(`records/${entity}/${id}`);
  const show = f => {
    if (f.type === "password" || f.name === "username" && !row.username) return "";
    let v = row[f.name];
    if (f.type === "check") v = v ? "Yes" : "No";
    else if (["staff", "person", "caregiver", "patient", "lead"].includes(f.type)) v = row[f.name.replace("_id", "_name")];
    else if (f.name === "rate") v = money(v);
    return v === "" || v == null ? "" : `<dt>${esc(f.label)}</dt><dd>${esc(v)}</dd>`;
  };
  const title = summary(entity, row)[0];
  const can = meta.access[entity].edit;
  const actions = [];
  if (can) actions.push(`<button class="primary" data-edit>Edit</button>`);
  if (entity === "leads" && !row.patient_id && meta.access.patients.create) actions.push(`<button data-convert>Make patient</button>`);
  if (entity === "leads" && row.patient_id) actions.push(`<a class="btn" href="#patients/${row.patient_id}">Open patient</a>`);
  if (entity === "leads" && meta.access.visits.create) actions.push(`<button data-add="visits">+ Visit</button>`);
  if (entity === "patients" && meta.access.visits.create) actions.push(`<button data-add="visits">+ Visit</button>`);
  if (entity === "patients" && meta.access.invoices.create) actions.push(`<button data-add="invoices">+ Invoice</button>`);
  if (entity === "invoices") actions.push(`<button data-print>Invoice / receipt</button>`);
  if (entity === "invoices" && can && row.status === "Pending") actions.push(`<button data-paid>Mark paid</button>`);
  if (entity === "visits" && can && row.status === "Requested" && meta.me.role !== "caregiver") actions.push(`<button data-status="Confirmed">Confirm booking</button>`);
  if (entity === "visits" && can && row.status === "Confirmed") actions.push(`<button data-status="Completed">Mark completed</button>`);
  const noteable = ["leads", "patients", "tasks", "visits"].includes(entity) && (can || entity === "patients");
  const names = {visits: "Visits", tasks: "Tasks", invoices: "Invoices"};
  view.innerHTML = `<div class="top"><h1>${esc(title)}</h1><div class="actions">${actions.join("")}${phoneLinks(row.phone)}</div></div>
    <div class="grid"><div><section class="panel"><dl>${meta.fields[entity].map(show).join("")}</dl></section>
    ${(related.chats || []).map(c => `<p><a class="btn" href="#inbox/${c.id}">Open ${esc(c.channel)} chat</a></p>`).join("")}
    ${["visits", "tasks", "invoices"].filter(k => related[k]?.length).map(k => `<section class="panel"><h2>${names[k]}</h2>${rows(k, related[k])}</section>`).join("")}</div>
    <div>${noteable ? `<section class="panel"><h2>Notes</h2><form id="note"><textarea name="text" aria-label="New note" placeholder="Write a note…" required></textarea><p><button type="submit">Add note</button></p></form>
      ${notes.map(n => `<div class="row"><div class="main">${esc(n.text)}<small>${esc(n.author)} · ${esc(n.created_at)}</small></div></div>`).join("")}</section>` : ""}
    ${history.length ? `<section class="panel"><details><summary>Update history (${history.length})</summary>${history.map(h => `<div class="row"><div class="main">${esc(h.action)}<small>${esc(h.actor)} · ${esc(h.at)}</small><small>${esc(h.detail)}</small></div></div>`).join("")}</details></section>` : ""}</div></div>`;
  click("[data-edit]", () => formModal(entity, row));
  click("[data-convert]", async () => { const r = await api(`leads/${id}/convert`, {}); toast("Patient record created"); location.hash = "#patients/" + r.patient_id; });
  click("[data-add]", el => formModal(el.dataset.add, null, entity === "leads"
    ? {lead_id: row.id, patient_id: row.patient_id, service: row.service}
    : {patient_id: row.id, caregiver_id: row.caregiver_id}));
  click("[data-status]", async el => { await api(`records/visits/${id}`, {status: el.dataset.status}); toast("Visit " + el.dataset.status.toLowerCase()); route(); });
  click("[data-paid]", () => formModal("invoices", {...row, status: "Paid", paid_date: meta.today, mode: row.mode || "Cash"}));
  click("[data-print]", () => printInvoice(id));
  bindDone(view);
  if ($("#note")) onSubmit($("#note"), async data => { await api(`records/${entity}/${id}/notes`, data); route(); });
}

async function printInvoice(id) {
  const {invoice: i, patient, business, business_phone} = await api(`invoices/${id}/print`);
  app.classList.add("printing");
  modal.innerHTML = `<div class="sheet"><h1>${esc(business)}</h1><p>${esc(business_phone)}</p>
    <h2>${i.status === "Paid" ? "RECEIPT" : "INVOICE"} ${esc(i.number)}</h2>
    <p>Date: ${esc(i.invoice_date)}<br>To: <b>${esc(patient.name)}</b><br>${esc(patient.address)}</p>
    <table><tr><th>Service</th><th>Qty</th><th>Rate</th><th>Amount</th></tr>
    <tr><td>${esc(i.description)}</td><td>${esc(i.quantity)}</td><td>${money(i.rate)}</td><td>${money(i.amount)}</td></tr></table>
    <h2 style="text-align:right;margin-top:12px">Total ${money(i.amount)}</h2>
    <p>Status: <b>${esc(i.status)}</b> ${i.paid_date ? `on ${esc(i.paid_date)} ${i.mode ? "by " + esc(i.mode) : ""}` : ""}</p>
    <p class="actions"><button class="primary" data-go>Print / save PDF</button><button data-close>Close</button></p></div>`;
  modal.hidden = false;
  click("[data-go]", () => window.print(), modal);
  click("[data-close]", () => { modal.hidden = true; app.classList.remove("printing"); }, modal);
}

async function inbox(view) {
  const list = await api("inbox");
  view.innerHTML = `<div class="top"><h1>Chats</h1></div><section class="panel">${list.map(c => `<div class="row"><a class="main" href="#inbox/${c.id}"><b>${esc(c.name || c.external_id)}</b><small>${esc(c.channel)} · ${esc(c.updated_at)}</small><small>${esc((c.last || "").slice(0, 90))}</small></a>${c.paused ? tag("Waiting for you", "red") : tag("Bot", "grey")}</div>`).join("") || '<p class="empty">No conversations yet.</p>'}</section>`;
}
const bubbles = messages => messages.map(m => `<div class="msg ${m.direction}">${esc(m.text)}<small>${esc(m.direction === "out" ? m.sender : "")} ${esc(m.created_at.slice(11))} ${m.status && m.status !== "sent" ? "· " + esc(m.status) : ""}</small></div>`).join("");

async function thread(view, id) {
  const {conversation: c, messages} = await api("inbox/" + id);
  view.innerHTML = `<div class="top"><h1>${esc(c.name || c.external_id)} ${tag(c.channel, "grey")}</h1><div class="actions">
    ${c.lead_id ? `<a class="btn" href="#leads/${c.lead_id}">Open enquiry</a>` : ""}<button data-bot>${c.paused ? "Resume chatbot" : "Pause chatbot"}</button></div></div>
    <section class="panel"><div class="chat">${bubbles(messages)}</div>
    <form class="filters"><input name="text" placeholder="Type your reply…" aria-label="Reply" required><button class="primary" type="submit">Send</button></form>
    <small>${c.paused ? "Chatbot is paused. You are handling this chat." : "Sending a reply pauses the chatbot for this chat."}</small></section>`;
  $(".chat").scrollTop = 1e9;
  click("[data-bot]", async () => { await api(`inbox/${id}/bot`, {paused: !c.paused}); route(); });
  onSubmit($("form", view), async data => { const r = await api(`inbox/${id}/reply`, data); toast("Reply " + r.status); route(); });
}

async function reports(view) {
  const names = {leads: "Enquiries", followups: "Follow-ups", patients: "Patients", visits: "Visits", ...(meta.access.invoices.view ? {payments: "Payments"} : {})};
  view.innerHTML = `<div class="top"><h1>Reports</h1></div><form class="filters">
    <label>Report<select name="name">${Object.entries(names).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select></label>
    <label>From<input type="date" name="from"></label><label>To<input type="date" name="to"></label><label>Search<input name="q"></label>
    <button class="primary" type="submit">Show</button><a class="btn" id="csv">Download CSV</a></form><section class="panel"><div class="scroll" id="out"></div></section>`;
  const form = $("form", view);
  const query = () => new URLSearchParams(new FormData(form));
  async function load() {
    const name = form.elements.name.value;
    const data = await api(`reports/${name}?${query()}`);
    const entity = {followups: "leads", payments: "invoices"}[name] || name;
    const total = name === "payments" ? ["Pending", "Paid"].map(s => `${s}: <b>${money(data.filter(r => r.status === s).reduce((a, r) => a + r.amount, 0))}</b>`).join(" · ") : "";
    $("#out").innerHTML = `<p>${data.length} record(s) ${total}</p>${rows(entity, data, "No records for these filters.")}`;
    bindDone($("#out"));
  }
  onSubmit(form, load);
  form.elements.name.addEventListener("change", () => load().catch(fail));
  $("#csv").addEventListener("click", () => $("#csv").href = `/api/reports/${form.elements.name.value}.csv?${query()}`);
  await load();
}

async function settings(view) {
  const s = await api("settings");
  const F = [["business_name", "Business name"], ["business_phone", "Business phone"], ["services", "Services (comma separated)"],
    ["service_areas", "Service areas answer", 1], ["timings", "Timings answer", 1], ["welcome", "Chatbot welcome message", 1],
    ["default_owner", "New enquiries go to (username)"], ["routing", "Routing rules, one per line: area or service = username", 1],
    ["reminder_time", "Send reminders after", 0, "time"], ["summary_time", "Daily owner summary at", 0, "time"]];
  const faq = f => `<form class="form faq" data-id="${f.id || ""}"><label>Question<input name="question" value="${esc(f.question)}" required></label>
    <label>Keywords (comma separated)<input name="keywords" value="${esc(f.keywords)}" required></label>
    <label class="wide">Approved answer<textarea name="answer" required>${esc(f.answer)}</textarea></label>
    <p class="actions wide"><button type="submit">${f.id ? "Save" : "Add answer"}</button>${f.id ? '<button type="button" class="danger" data-del>Delete</button>' : ""}</p></form>`;
  view.innerHTML = `<div class="top"><h1>Settings</h1><a class="btn" href="/api/backup">Download backup</a></div>
    <section class="panel"><h2>Connections</h2>${Object.entries(s.channels).map(([k, v]) => `<div class="row"><div class="main">${esc(k)}</div>${tag(v ? "Set up" : "Not set up", v ? "" : "amber")}</div>`).join("")}<small>Keys are kept in the server's .env file. See the setup guide.</small></section>
    <form id="main" class="panel form">${F.map(([k, l, area, type]) => area ? `<label class="wide">${l}<textarea name="${k}">${esc(s.values[k])}</textarea></label>` : `<label>${l}<input type="${type || "text"}" name="${k}" value="${esc(s.values[k])}"></label>`).join("")}
    <label class="check wide"><input type="checkbox" name="ai_enabled" ${s.values.ai_enabled === "1" ? "checked" : ""}> Use AI for questions and staff messages the menus don't understand (needs AI key)</label>
    <p class="wide"><button class="primary" type="submit">Save settings</button></p></form>
    <section class="panel"><h2>Chatbot answers (FAQ)</h2>${s.faqs.map(faq).join("<hr>")}<hr>${faq({question: "", keywords: "", answer: ""})}</section>
    <section class="panel"><details><summary>Recent activity</summary>${s.history.map(h => `<div class="row"><div class="main">${esc(h.actor)} ${esc(h.action)} ${esc(h.entity)} ${h.entity_id || ""}<small>${esc(h.at)}</small></div></div>`).join("")}</details></section>`;
  onSubmit($("#main"), async data => { data.ai_enabled = data.ai_enabled ? "1" : "0"; await api("settings", data); toast("Settings saved"); route(); });
  view.querySelectorAll("form.faq").forEach(form => onSubmit(form, async data => { await api("faqs", {...data, id: form.dataset.id}); toast("Saved"); route(); }));
  click("[data-del]", async el => { if (confirm("Delete this answer?")) { await api("faqs", {id: el.closest("form").dataset.id, delete: true}); route(); } });
}

function tester(view) {
  view.innerHTML = `<div class="top"><h1>Try the chatbot</h1></div><section class="panel">
    <p>Type as a customer. Nothing is sent outside, but enquiries and tasks are really created${meta.demo ? "" : " in your CRM"}.</p>
    <form><div class="filters"><label>Channel<select name="channel"><option>WhatsApp</option><option>Messenger</option><option>Instagram</option></select></label>
    <label>Sender (mobile number or test ID)<input name="from" value="9876500000" required></label></div>
    <div class="chat" id="chat"><p class="empty">Try: Hi, then "I need a caregiver"</p></div>
    <div class="filters"><input name="text" placeholder="Message…" aria-label="Message" autocomplete="off" required><button class="primary" type="submit">Send</button></div></form></section>`;
  const form = $("form", view);
  onSubmit(form, async data => {
    const r = await api("simulate", data);
    $("#chat").innerHTML = bubbles(r.messages.map(m => ({...m, direction: m.direction === "in" ? "out" : "in", status: ""})));
    $("#chat").scrollTop = 1e9; form.elements.text.value = ""; setTimeout(() => form.elements.text.focus());
  });
}

async function alerts(view) {
  const list = await api("notifications");
  view.innerHTML = `<div class="top"><h1>Alerts</h1></div><section class="panel">${list.map(n => `<div class="row"><a class="main" ${n.link ? `href="${esc(n.link)}"` : ""} style="white-space:pre-wrap">${esc(n.text)}<small>${esc(n.created_at)}</small></a>${n.seen ? "" : tag("New", "amber")}</div>`).join("") || '<p class="empty">No alerts.</p>'}</section>`;
}
function more(view) {
  const items = [...NAV.filter(n => allowed(n[0])).slice(4), ["alerts", "🔔", `Alerts${meta.unread ? ` (${meta.unread})` : ""}`], ["logout", "↩", "Sign out"]];
  view.innerHTML = `<div class="top"><h1>More</h1></div><section class="panel">${items.map(([k, i, t]) => `<div class="row"><a class="main" href="#${k}">${i} ${t}</a></div>`).join("")}</section>`;
}

async function start() {
  try { meta = await api("meta"); await route(); } catch (e) { if (!meta) await loginScreen(); }
}
window.addEventListener("hashchange", () => { app.classList.remove("printing"); route(); });
document.addEventListener("keydown", e => { if (e.key === "Escape") { modal.hidden = true; app.classList.remove("printing"); } });
start();
