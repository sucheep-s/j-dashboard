"use strict";

const get = (id) => document.getElementById(id);
const integer = new Intl.NumberFormat("en-US");
const amount = new Intl.NumberFormat("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const decimal = new Intl.NumberFormat("en-US", {maximumFractionDigits: 12});
const clock = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Bangkok", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
});
const tradeNames = {pending_placed: "Pending Order Placed", position_opened: "Order Filled"};
const taskNames = {ready: "Scheduled", running: "Syncing", disabled: "Disabled", missing: "Scheduled task missing", unavailable: "Unavailable", queued: "Queued"};
const calendarNames = {usable: "Usable", expired: "Expired", future: "Outside the coverage window", missing: "File missing", unreadable: "Unreadable"};
const syncNames = {source_verified: "Source verified", source_failed: "Source verification failed", coverage_unavailable: "Calendar coverage unavailable", snapshot_ready: "Calendar snapshot ready"};
const stamp = (seconds) => Number.isFinite(seconds) ? clock.format(new Date(seconds * 1000)) : "—";
const value = (number, formatter = decimal) => Number.isFinite(number) ? formatter.format(number) : "—";
const accountKey = (record) => JSON.stringify([record.server, record.login]);
const accountLabel = (record) => record.nickname || `Account ${record.login}`;
const accountReference = (record) => [record.nickname, record.login, record.server].filter(Boolean).join(" · ");
const page = {"/account": "account", "/news": "news"}[location.pathname] ?? "overview";
const params = new URLSearchParams(location.search);
const selectedAccount = {server: params.get("server"), login: params.get("login")};
const validAccount = Boolean(selectedAccount.server && /^\d+$/.test(selectedAccount.login ?? ""));
const isActive = (account) => account.fresh && account.connected;
const accountCurrency = (account) => typeof account.currency === "string" ? account.currency.trim().toUpperCase() : "";
const difference = (account) => Number.isFinite(account.balance) && Number.isFinite(account.equity)
  ? account.equity - account.balance : null;
const moneyFields = [["Balance", (account) => account.balance], ["Equity", (account) => account.equity], ["Equity − Balance", difference]];
const money = (number, currency) => Number.isFinite(number) ? `${value(number, amount)}${currency ? ` ${currency}` : ""}` : "—";

let cursor = null;
let currentEvents = [];
let filterSignature = "";
let accountSignature = "";
let accountHeartbeats = new Map();
let eventSignature = "";
let totalsSignature = "";
let ordersSignature = "";
let writerSignature = "";
let nicknameDirty = false;
let nicknameRevision = 0;
const entryControlBusy = new Set();
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function element(name, text, className) {
  const node = document.createElement(name);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function badge(node, text, tone) {
  node.classList.remove("good", "warn", "bad", "neutral");
  node.classList.add("badge", tone);
  node.textContent = text;
}

function facts(container, entries) {
  container.replaceChildren(...entries.map(([label, data]) => {
    const item = element("div");
    item.append(element("dt", label), element("dd", data ?? "—"));
    return item;
  }));
}

function table(headers, rows, emptyMessage) {
  if (!rows.length) return element("p", emptyMessage, "empty");
  const wrapper = element("div", null, "table-wrap");
  wrapper.tabIndex = 0;
  wrapper.setAttribute("role", "region");
  wrapper.setAttribute("aria-label", headers.join(" · "));
  const result = element("table");
  const head = result.createTHead().insertRow();
  for (const heading of headers) {
    const cell = element("th", heading);
    cell.scope = "col";
    head.append(cell);
  }
  const body = result.createTBody();
  for (const row of rows) {
    const item = body.insertRow();
    for (const part of row) item.append(part instanceof Node ? part : element("td", part ?? "—"));
  }
  wrapper.append(result);
  return wrapper;
}

function renderNews(news) {
  const statuses = {ok: ["Healthy", "good"], warning: ["Check required", "warn"], down: ["Unavailable", "bad"], unknown: ["Partially verified", "neutral"]};
  const usable = news.calendars.filter((file) => file.status === "usable").length;
  const calendarSummary = `${usable} of ${news.calendars.length} calendar files usable.`;
  const detail = {
    checking: "Checking the scheduled task and calendar files", config_error: "Could not read the News Generator configuration",
    no_usable_calendar: "No calendar file covers the current time",
    some_checks_failed: `${calendarSummary} A calendar, sync, or scheduled task needs attention.`,
    calendar_only: `${calendarSummary} Scheduled task or sync log details are pending.`,
    calendar_usable: calendarSummary
  };
  const chip = get("news-link");
  const [label, tone] = news.reason === "checking" ? ["Checking", "neutral"]
    : news.reason === "calendar_only" ? ["Usable", "good"]
    : statuses[news.status];
  chip.classList.remove("good", "warn", "bad", "neutral");
  chip.classList.add(tone);
  get("news-compact-status").textContent = label;
  if (page === "overview") {
    const summary = get("overview-news-count");
    summary.hidden = !news.calendars.length;
    summary.textContent = `${usable} of ${news.calendars.length} ${news.calendars.length === 1 ? "file" : "files"} usable`;
  }
  if (page !== "news") return;
  badge(get("news-status"), ...(news.reason === "checking" ? [label, tone] : statuses[news.status]));
  get("news-description").textContent = detail[news.reason];
  const task = news.task;
  const result = task.result == null ? "" : ` · Result ${task.result}`;
  const next = stamp(task.next_run_utc);
  facts(get("news-timing"), [
    ["Scheduled Task", (taskNames[task.state] ?? task.state) + result],
    ["Last run", stamp(task.last_run_utc)], ["Next run", next],
    ["Last source check", news.sync ? `${stamp(news.sync.at)} · ${syncNames[news.sync.event] ?? news.sync.event}` : "—"],
    ["Last successful publish", stamp(news.last_publish_utc)]
  ]);
  const empty = get("news-files-empty");
  empty.hidden = Boolean(news.calendars.length);
  empty.textContent = news.reason === "checking" ? "Checking calendar files" : "No calendar file details available";
  get("news-targets").replaceChildren(...news.calendars.map((file) => {
    const row = element("li");
    const status = element("span");
    badge(status, calendarNames[file.status], file.status === "usable" ? "good" : "bad");
    const publish = file.publish ? `${file.publish.event === "publish_ok" ? "Publish succeeded" : "Publish failed"} ${stamp(file.publish.at)}` : "";
    const notes = [file.until_utc ? `Valid until ${stamp(file.until_utc)}` : "", publish].filter(Boolean);
    row.append(status, element("p", file.path, "calendar-path"));
    if (notes.length) row.append(element("p", notes.join(" · "), "muted small"));
    return row;
  }));
}

function renderTelegram(info) {
  const states = {enabled: ["Enabled", "good"], disabled: ["Disabled", "neutral"], incomplete: ["Setup incomplete", "warn"]};
  badge(get("telegram-status"), ...states[info.status]);
  const mode = info.mode === "order" ? "First fill per order" : "Every fill";
  get("telegram-description").textContent = info.status === "enabled" ? `${mode} · Delivered even when this tab is closed`
    : info.status === "incomplete" ? "Check the Bot Token and Chat ID in the server configuration" : "Set a Bot Token and Chat ID to receive Telegram alerts";
  facts(get("telegram-counts"), info.status === "disabled" && !info.sent && !info.pending && !info.failed ? [] : [
    ["Queued", integer.format(info.pending ?? 0)], ["Sent", integer.format(info.sent ?? 0)], ["Failed", integer.format(info.failed ?? 0)]
  ]);
}

function renderTotals(accounts) {
  let active = 0;
  let positions = 0;
  let pending = 0;
  let unknownCurrency = 0;
  const groups = new Map();
  for (const account of accounts) {
    if (isActive(account)) active++;
    positions += account.positions.length;
    pending += account.pending_orders.length;
    const currency = accountCurrency(account);
    if (!currency) {
      unknownCurrency++;
      continue;
    }
    if (!groups.has(currency)) groups.set(currency, []);
    groups.get(currency).push(account);
  }
  const counts = {"total-accounts": accounts.length, "active-accounts": active,
    "inactive-accounts": accounts.length - active, "total-positions": positions, "total-pending": pending};
  for (const [id, count] of Object.entries(counts)) get(id).textContent = integer.format(count);

  const totals = [...groups].sort(([left], [right]) => left.localeCompare(right)).map(([currency, members]) => [
    currency, members.length, moneyFields.map(([label, read]) => {
      const values = members.map(read).filter(Number.isFinite);
      return [label, values.length ? values.reduce((sum, number) => sum + number, 0) : null, values.length];
    })
  ]);
  const signature = JSON.stringify(totals);
  if (signature !== totalsSignature) {
    totalsSignature = signature;
    const container = get("currency-totals");
    if (totals.length) {
      container.replaceChildren(...totals.map(([currency, count, entries]) => {
        const row = element("div", null, "currency-row");
        const unit = element("div", null, "currency-unit");
        unit.append(element("strong", currency), element("span", `${integer.format(count)} ${count === 1 ? "account" : "accounts"}`, "muted small"));
        const metrics = element("dl", null, "currency-metrics");
        for (const [label, total, coverage] of entries) {
          const item = element("div");
          item.append(element("dt", label), element("dd", value(total, amount), label === "Equity − Balance" ? changeTone(total) : ""));
          if (coverage > 0 && coverage < count) item.append(element("dd", `${coverage} of ${count} accounts reporting`, "coverage"));
          metrics.append(item);
        }
        row.append(unit, metrics);
        return row;
      }));
    } else {
      container.replaceChildren(element("p", "No balances with a reported currency", "empty"));
    }
  }
  const notes = [];
  if (active < accounts.length) notes.push("Inactive accounts show the last reported values");
  if (unknownCurrency) notes.push(`Accounts without a reported currency are excluded from currency totals (${integer.format(unknownCurrency)})`);
  get("totals-note").textContent = notes.join(" · ");
  get("totals-note").hidden = !notes.length;
}

function changeTone(number) {
  if (number > 0) return "positive";
  if (number < 0) return "negative";
  return "";
}

function heartbeat(node, seconds) {
  node.dateTime = new Date(seconds * 1000).toISOString();
  node.textContent = stamp(seconds);
}

function orderSummary(cell, orders) {
  cell.firstElementChild.textContent = integer.format(orders.length);
  const symbols = [...new Set(orders.map((order) => order.symbol).filter(Boolean))];
  cell.lastElementChild.textContent = symbols.slice(0, 2).join(", ") + (symbols.length > 2 ? ` +${symbols.length - 2}` : "");
  cell.lastElementChild.title = symbols.join(", ");
}

async function setEntryPause(account, paused, button) {
  const key = accountKey(account);
  const target = accountReference(account);
  const status = get("entry-control-status");
  entryControlBusy.add(key);
  button.disabled = true;
  status.textContent = `Sending request for ${target}…`;
  try {
    const response = await fetch("/api/account-entry-control", {
      method: "POST", headers: {"Content-Type": "application/json"}, signal: AbortSignal.timeout(6000),
      body: JSON.stringify({server: account.server, login: account.login, paused})
    });
    if (!response.ok) throw new Error("Could not save entry control");
    status.textContent = "";
  } catch {
    status.textContent = `Could not confirm the request for ${target}. Check the row status before trying again.`;
  } finally {
    entryControlBusy.delete(key);
  }
}

function renderEntryControl(cell, account) {
  const button = cell.firstElementChild;
  const label = cell.lastElementChild;
  const control = account.entry_control;
  button.hidden = !control?.available;
  if (!control?.available) {
    label.textContent = control ? "Waiting for compatible EAs" : "EA update required";
    return;
  }
  const busy = entryControlBusy.has(accountKey(account));
  button.textContent = control.paused ? "Resume entries" : "Pause entries";
  button.setAttribute("aria-label", `${button.textContent} for ${accountReference(account)}`);
  button.disabled = busy;
  button.onclick = () => setEntryPause(account, !control.paused, button);
  label.textContent = busy ? "Sending…" : control.applied ? (control.paused ? "Paused by Dashboard" : "Dashboard pause off")
    : control.paused ? "Pause requested" : "Resume requested";
}

function renderAccountRows(accounts, now) {
  const list = get("account-list");
  const signature = JSON.stringify(accounts.map(accountKey));
  if (signature !== accountSignature) {
    accountSignature = signature;
    const headers = ["Account", "Status / Heartbeat", "Balance", "Equity", "Equity − Balance", "Positions", "Pending", "Entry Control"];
    const rows = accounts.map((account) => {
      const identity = element("td");
      const link = element("a", `Account ${account.login}`, "account-link");
      link.href = `/account?${new URLSearchParams({server: account.server, login: account.login})}`;
      identity.append(link, element("span", account.server, "cell-note"));
      const status = element("td", null, "account-status");
      const signal = element("span", null, "account-signal");
      const dot = element("span", null, "status-dot heartbeat-dot");
      dot.setAttribute("aria-hidden", "true");
      signal.append(dot, element("span"));
      status.append(signal, element("time", null, "cell-note"), element("span", null, "cell-note account-pause-note"));
      const control = element("td", null, "account-control");
      const toggle = element("button");
      toggle.type = "button";
      control.append(toggle, element("span", null, "cell-note"));
      const orders = () => {
        const cell = element("td", null, "mono");
        cell.append(element("strong"), element("span", null, "cell-note order-symbols"));
        return cell;
      };
      const cells = [identity, status, element("td", null, "mono"), element("td", null, "mono"),
        element("td", null, "mono"), orders(), orders(), control];
      for (const [index, cell] of cells.entries()) {
        cell.setAttribute("role", "cell");
        if (index >= 2 && index <= 6) cell.dataset.label = headers[index];
      }
      return cells;
    });
    const view = table(headers, rows, "Accounts appear here when an EA sends a heartbeat");
    if (rows.length) {
      const accountsTable = view.querySelector("table");
      accountsTable.setAttribute("role", "table");
      for (const group of [accountsTable.tHead, accountsTable.tBodies[0]]) group.setAttribute("role", "rowgroup");
      for (const row of accountsTable.rows) row.setAttribute("role", "row");
      for (const heading of accountsTable.tHead.rows[0].cells) heading.setAttribute("role", "columnheader");
    }
    list.replaceChildren(view);
  }
  const rows = list.querySelectorAll("tbody tr");
  const heartbeats = new Map();
  accounts.forEach((account, index) => {
    const [identity, status, balance, equity, delta, positions, pending, control] = rows[index].cells;
    identity.firstElementChild.textContent = accountLabel(account);
    identity.lastElementChild.textContent = [account.nickname && account.login, account.server, accountCurrency(account)].filter(Boolean).join(" · ");
    const [signal, updated, pauseNote] = status.children;
    const [dot, state] = signal.children;
    const [statusLabel, tone] = !account.connected ? ["Broker disconnected", "bad"]
      : !account.fresh ? ["Stale heartbeat", "warn"] : ["Online", "good"];
    badge(state, statusLabel, tone);
    signal.dataset.tone = tone;
    heartbeat(updated, account.heartbeat_utc);
    const age = Math.max(0, now - account.heartbeat_utc);
    updated.title = `${updated.textContent} · Bangkok time`;
    updated.textContent = age < 60 ? `${integer.format(age)} s ago`
      : age < 3600 ? `${integer.format(Math.floor(age / 60))} min ago` : `${integer.format(Math.floor(age / 3600))} h ago`;
    pauseNote.textContent = account.entries_paused ? "Entries paused" : "";
    const key = accountKey(account);
    const previousHeartbeat = accountHeartbeats.get(key);
    if (tone === "good" && previousHeartbeat != null && account.heartbeat_utc > previousHeartbeat && !reducedMotion.matches) {
      dot.animate([{transform: "scale(1)"}, {transform: "scale(1.9)", offset: .4}, {transform: "scale(1)"}],
        {duration: 720, easing: "ease-out"});
    }
    heartbeats.set(key, account.heartbeat_utc);
    renderEntryControl(control, account);
    balance.textContent = value(account.balance, amount);
    equity.textContent = value(account.equity, amount);
    const change = difference(account);
    delta.textContent = value(change, amount);
    delta.className = ["mono", changeTone(change)].filter(Boolean).join(" ");
    orderSummary(positions, account.positions);
    orderSummary(pending, account.pending_orders);
  });
  accountHeartbeats = heartbeats;
}

function renderAccounts(data) {
  renderTotals(data.accounts);
  get("entry-control-help").hidden = !data.accounts.length;
  get("account-summary").textContent = data.accounts.length ? "Active accounts have a recent heartbeat and a broker connection"
    : data.feed_present ? "Data directory found. Waiting for heartbeat" : "Waiting for data in MT5 Common Files";
  const error = get("read-errors");
  error.hidden = !data.read_errors;
  error.textContent = `Could not read MT5 files (${integer.format(data.read_errors)}). Retrying.`;
  renderAccountRows(data.accounts, data.now_utc);
}

function renderWriters(writers) {
  const signature = JSON.stringify(writers.map(({heartbeat_utc, ...writer}) => writer));
  const container = get("writers");
  if (signature !== writerSignature) {
    writerSignature = signature;
    container.replaceChildren(...writers.map((writer) => {
      const row = element("div", null, "writer");
      const line = element("div", null, "writer-line");
      line.append(element("strong", [writer.ea, writer.chart_symbol].filter(Boolean).join(" · ") || "EA"));
      if (writer.magic != null) line.append(element("span", "Magic " + writer.magic, "muted small"));
      const connection = element("span");
      badge(connection, !writer.fresh ? "Stale heartbeat" : writer.connected ? "Broker connected" : "Disconnected",
        !writer.fresh ? "bad" : writer.connected ? "good" : "warn");
      line.append(connection);
      if (writer.fresh) {
        const pause = element("span");
        badge(pause, writer.entries_paused ? "Entries paused" : "Entries enabled", writer.entries_paused ? "warn" : "neutral");
        line.append(pause);
      }
      const notes = element("p", "Updated ", "muted small");
      notes.append(element("time"), document.createTextNode([writer.pause_reason, writer.news_status].filter(Boolean).map((item) => ` · ${item}`).join("")));
      row.append(line, notes);
      const settings = Object.entries(writer.settings ?? {});
      if (settings.length) {
        if (!writer.fresh) row.append(element("p", "Last reported settings", "muted small"));
        const details = element("dl", null, "facts writer-settings");
        facts(details, settings.map(([label, setting]) =>
          [label, typeof setting === "boolean" ? (setting ? "Yes" : "No") : setting === "" ? "—" : setting]));
        row.append(details);
      } else {
        row.append(element("p", "Settings not reported", "muted small"));
      }
      return row;
    }));
  }
  container.querySelectorAll("time").forEach((node, index) => heartbeat(node, writers[index].heartbeat_utc));
}

function renderNickname(nickname) {
  const heading = accountLabel({...selectedAccount, nickname});
  if (get("page-title").textContent !== heading) {
    get("page-title").textContent = heading;
    document.title = `${heading} | J-INVESTECH Dashboard`;
  }
  get("page-description").textContent = nickname ? `Account ${selectedAccount.login} · ${selectedAccount.server}` : selectedAccount.server;
  if (!nicknameDirty) get("account-nickname").value = nickname;
}

async function saveNickname(event) {
  event.preventDefault();
  const input = get("account-nickname");
  const button = get("save-nickname");
  const status = get("nickname-status");
  input.readOnly = true;
  button.disabled = true;
  status.textContent = "Saving…";
  try {
    const response = await fetch("/api/account-nickname", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...selectedAccount, nickname: input.value}), signal: AbortSignal.timeout(6000)
    });
    if (!response.ok) throw new Error("Save failed");
    const {nickname} = await response.json();
    nicknameRevision++;
    nicknameDirty = false;
    renderNickname(nickname);
    status.textContent = nickname ? "Nickname saved." : "Nickname removed.";
  } catch {
    status.textContent = "Could not save the nickname. Try again.";
  } finally {
    input.readOnly = false;
    button.disabled = false;
  }
}

function renderAccountDetail(data, requestNicknameRevision) {
  const account = validAccount && data.accounts.find((item) => accountKey(item) === accountKey(selectedAccount));
  const notice = get("account-detail-notice");
  notice.hidden = Boolean(account && isActive(account));
  notice.textContent = account ? "Showing the last data received from this account"
    : validAccount ? "No heartbeat has been received for this account" : "The account link is incomplete";
  get("account-detail").hidden = !account;
  get("writers-panel").hidden = !account;
  get("account-log").parentElement.hidden = !validAccount;
  if (account) {
    if (requestNicknameRevision === nicknameRevision) renderNickname(account.nickname ?? "");
    const currency = accountCurrency(account);
    get("detail-balance").textContent = money(account.balance, currency);
    get("detail-equity").textContent = money(account.equity, currency);
    const change = difference(account);
    get("detail-difference").textContent = money(change, currency);
    get("detail-difference").className = changeTone(change);
    badge(get("detail-status"), isActive(account) ? "Active" : "Inactive", isActive(account) ? "good" : "bad");
    facts(get("detail-facts"), [["Currency", currency || "—"],
      ["Broker connection", account.fresh ? account.connected ? "Connected" : "Disconnected" : "Waiting for heartbeat"],
      ["Last heartbeat", stamp(account.heartbeat_utc)]]);
    const signature = JSON.stringify([account.positions, account.pending_orders]);
    if (signature !== ordersSignature) {
      ordersSignature = signature;
      get("positions-title").textContent = `Positions (${integer.format(account.positions.length)})`;
      get("pending-title").textContent = `Pending Orders (${integer.format(account.pending_orders.length)})`;
      get("positions-panel").replaceChildren(table(["Symbol", "Side", "Lot", "Open Price", "Ticket"], account.positions.map((row) =>
        [row.symbol, row.side?.toUpperCase(), value(row.volume), value(row.price), row.ticket]), "No open positions"));
      get("pending-panel").replaceChildren(table(["Symbol", "Type", "Lot", "Price", "Ticket"], account.pending_orders.map((row) =>
        [row.symbol, row.type?.replaceAll("_", " "), value(row.volume), value(row.price), row.ticket]), "No pending orders"));
    }
    renderWriters(account.writers);
  }
  if (!validAccount) return;
  const events = data.account_events;
  const signature = JSON.stringify(events.map((event) => event.seq));
  if (signature !== eventSignature) {
    eventSignature = signature;
    get("account-log").replaceChildren(tradeTable(events, false, "No order events for this account"));
  }
}

function tradeTable(events, includeAccount, emptyMessage) {
  const headers = ["Bangkok time", "Events", ...(includeAccount ? ["Account"] : []), "Symbol", "Side", "Lot", "Price", "Order", "Deal"];
  return table(headers, events.map((event) => {
    const kindCell = element("td");
    const label = element("span");
    badge(label, tradeNames[event.type], event.type === "position_opened" ? "good" : "neutral");
    kindCell.append(label);
    return [event.event_utc_msc == null ? "Trade time unavailable" : stamp(event.event_utc_msc / 1000), kindCell,
      ...(includeAccount ? [accountReference(event)] : []), event.symbol, event.side?.toUpperCase(),
      value(event.volume), value(event.price), event.order_ticket, event.deal_ticket];
  }), emptyMessage);
}

function renderEvents() {
  const account = get("account-filter").value;
  const kind = get("event-filter").value;
  const signature = JSON.stringify([account, kind, currentEvents.map((event) => [event.seq, event.nickname])]);
  if (eventSignature === signature) return;
  eventSignature = signature;
  const rows = currentEvents.filter((event) => (!account || account === accountKey(event)) && (!kind || kind === event.type));
  get("event-panel").replaceChildren(tradeTable(rows, true, account || kind ? "No events match the filters" : "No order events from the EA yet"));
}

function renderFilters(accounts, events) {
  const records = new Map([...accounts, ...events].map((record) => [accountKey(record), record]));
  const sorted = [...records].sort(([left], [right]) => left.localeCompare(right));
  const signature = JSON.stringify(sorted.map(([key, record]) => [key, record.nickname]));
  if (filterSignature === signature) return;
  filterSignature = signature;
  const select = get("account-filter");
  const previous = select.value;
  select.replaceChildren(new Option("All accounts", ""), ...sorted.map(([key, record]) => new Option(accountReference(record), key)));
  if (records.has(previous)) select.value = previous;
}

function showAlert(event) {
  const title = `${tradeNames[event.type]} · ${event.symbol ?? "—"}`;
  const message = `Account ${event.login} · ${value(event.volume)} lot @ ${value(event.price)}`;
  const alerts = get("toasts");
  const item = element("article", null, "toast");
  item.append(element("strong", title), element("p", message));
  if (alerts.children.length >= 4) alerts.firstElementChild.remove();
  alerts.append(item);
  window.setTimeout(() => item.remove(), 6500);
  if ("Notification" in window && Notification.permission === "granted") {
    try {
      new Notification(title, {body: message, tag: event.event_id});
    } catch {
      // The in-page alert remains active on browsers that restrict desktop notifications.
    }
  }
}

function updateDesktopButton() {
  const button = get("desktop-alerts");
  const permission = "Notification" in window ? Notification.permission : "unsupported";
  const labels = {granted: "Desktop alerts enabled", denied: "Desktop alerts blocked",
    unsupported: "Desktop alerts unavailable", default: "Enable desktop alerts"};
  button.textContent = labels[permission];
  button.disabled = permission !== "default";
}

async function poll() {
  const requestNicknameRevision = nicknameRevision;
  try {
    const query = new URLSearchParams();
    if (cursor != null) query.set("after", cursor);
    if (page === "account" && validAccount) {
      query.set("server", selectedAccount.server);
      query.set("login", selectedAccount.login);
    }
    const response = await fetch(`/api/overview?${query}`, {signal: AbortSignal.timeout(6000)});
    if (!response.ok) throw new Error("Request failed");
    const data = await response.json();
    renderNews(data.news);
    if (page === "overview") {
      renderTelegram(data.telegram);
      renderAccounts(data);
      renderFilters(data.accounts, data.events);
      currentEvents = data.events;
      renderEvents();
    } else if (page === "account") {
      renderAccountDetail(data, requestNicknameRevision);
    }
    for (const event of data.updates) showAlert(event);
    cursor = data.cursor;
    badge(get("connection"), "Dashboard connected", "good");
    get("last-update").textContent = `Updated ${stamp(data.now_utc)} · Bangkok time`;
    get("connection-error").hidden = true;
  } catch {
    badge(get("connection"), "Disconnected", "bad");
    get("news-link").classList.remove("good", "warn", "neutral");
    get("news-link").classList.add("bad");
    get("news-compact-status").textContent = "Unavailable";
    const notice = get("connection-error");
    notice.hidden = false;
    notice.textContent = "Unable to reach the dashboard. Retrying. Displayed data may be stale.";
  } finally {
    window.setTimeout(poll, 2000);
  }
}

get(`${page}-view`).hidden = false;
if (page === "overview") {
  document.body.classList.add("page-overview");
  get("overview-link").setAttribute("aria-current", "page");
  get("account-filter").addEventListener("change", renderEvents);
  get("event-filter").addEventListener("change", renderEvents);
} else {
  get("headline-actions").prepend(get("news-link"));
  const heading = page === "news" ? "News Calendar Status" : validAccount ? `Account ${selectedAccount.login}` : "Account Details";
  get("page-title").textContent = heading;
  document.title = `${heading} | J-INVESTECH Dashboard`;
  get("back-link").hidden = false;
  if (page === "news") get("news-link").setAttribute("aria-current", "page");
  if (page === "account") {
    get("back-link").href = "/#accounts";
    get("nickname-form").addEventListener("submit", saveNickname);
    get("account-nickname").addEventListener("input", () => {
      nicknameDirty = true;
      get("nickname-status").textContent = "";
    });
    if (validAccount) {
      get("page-description").textContent = selectedAccount.server;
      get("page-description").hidden = false;
    }
  }
}
get("desktop-alerts").addEventListener("click", async () => {
  try {
    await Notification.requestPermission();
  } finally {
    updateDesktopButton();
  }
});
updateDesktopButton();
poll();

