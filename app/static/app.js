const $ = (id) => document.getElementById(id);
const LABELS = ["ВЛ", "ВП", "НЛ", "НП"];

const state = {
  geometry: {
    corners: [
      { x: 200, y: 120 },
      { x: 1480, y: 120 },
      { x: 200, y: 840 },
      { x: 1480, y: 840 },
    ],
  },
  screen: { w: 1920, h: 1080, connected: false },
  current: null,
  selected: null,
  applying: false,
  dragging: false,
  localEdit: 0,
  freeCorners: true,
  pick: null,
  lastGeomKey: "",
  lastLogId: 0,
  net: null,
  usbBusy: false,
  refreshBusy: false,
  selectedSource: "usb",
  files: [],
  presets: [],
  preset: null,
  volume: 100,
  volEdit: 0,
};

let usbTimer = null;

const PICK_CYCLE = [
  { type: "corner", i: 0 },
  { type: "edge", name: "top" },
  { type: "corner", i: 1 },
  { type: "edge", name: "right" },
  { type: "corner", i: 3 },
  { type: "edge", name: "bottom" },
  { type: "corner", i: 2 },
  { type: "edge", name: "left" },
  { type: "move" },
];

const EDGE_CORNERS = {
  top: [0, 1],
  right: [1, 3],
  bottom: [2, 3],
  left: [0, 2],
};
const CORNER_EDGES = {
  0: ["top", "left"],
  1: ["top", "right"],
  2: ["bottom", "left"],
  3: ["bottom", "right"],
};

function num(id) {
  return Number($(id).value || 0);
}

function cornersFromRect(x, y, w, h) {
  return [
    { x, y },
    { x: x + w, y },
    { x, y: y + h },
    { x: x + w, y: y + h },
  ];
}

function normalizeCorners(list) {
  if (list && list.corners) return normalizeCorners(list.corners);
  if (Array.isArray(list) && list.length >= 4) {
    return list.slice(0, 4).map((p) => ({
      x: Math.round(Number(p.x ?? p[0] ?? 0)),
      y: Math.round(Number(p.y ?? p[1] ?? 0)),
    }));
  }
  const g = list || {};
  if (g.x != null && g.w != null) return cornersFromRect(g.x, g.y, g.w, g.h);
  return state.geometry.corners;
}

function writeInputs() {
  const active = document.activeElement && document.activeElement.id;
  const c = state.geometry.corners;
  c.forEach((p, i) => {
    const x = $(`c${i}x`);
    const y = $(`c${i}y`);
    if (x && active !== x.id) x.value = p.x;
    if (y && active !== y.id) y.value = p.y;
  });
  if ($("sw") && active !== "sw") $("sw").value = state.screen.w;
  if ($("sh") && active !== "sh") $("sh").value = state.screen.h;
}

function readInputs() {
  state.geometry.corners = [0, 1, 2, 3].map((i) => ({
    x: num(`c${i}x`),
    y: num(`c${i}y`),
  }));
  state.screen.w = num("sw");
  state.screen.h = num("sh");
}

function vec(a, b) {
  return { x: b.x - a.x, y: b.y - a.y };
}

function lineOf(a, b) {
  return { p: { x: a.x, y: a.y }, d: vec(a, b) };
}

function intersectLines(l1, l2) {
  const cross = l1.d.x * l2.d.y - l1.d.y * l2.d.x;
  if (Math.abs(cross) < 1e-6) return null;
  const t = ((l2.p.x - l1.p.x) * l2.d.y - (l2.p.y - l1.p.y) * l2.d.x) / cross;
  return { x: l1.p.x + t * l1.d.x, y: l1.p.y + t * l1.d.y };
}

function edgesFromCorners(c) {
  return {
    top: lineOf(c[0], c[1]),
    right: lineOf(c[1], c[3]),
    bottom: lineOf(c[2], c[3]),
    left: lineOf(c[0], c[2]),
  };
}

function cornersFromEdges(e) {
  const tl = intersectLines(e.top, e.left);
  const tr = intersectLines(e.top, e.right);
  const bl = intersectLines(e.bottom, e.left);
  const br = intersectLines(e.bottom, e.right);
  if (!tl || !tr || !bl || !br) return null;
  return [tl, tr, bl, br];
}

function cornersOnScreen(corners) {
  return corners.every(
    (p) =>
      p.x >= 0 &&
      p.y >= 0 &&
      p.x <= state.screen.w &&
      p.y <= state.screen.h &&
      Number.isFinite(p.x) &&
      Number.isFinite(p.y)
  );
}

function roundCorners(corners) {
  return corners.map((p) => ({ x: Math.round(p.x), y: Math.round(p.y) }));
}

function moveCornerParallel(startCorners, cornerIndex, point) {
  const edges = edgesFromCorners(startCorners);
  const names = CORNER_EDGES[cornerIndex];
  edges[names[0]] = { p: { x: point.x, y: point.y }, d: edges[names[0]].d };
  edges[names[1]] = { p: { x: point.x, y: point.y }, d: edges[names[1]].d };
  const next = cornersFromEdges(edges);
  if (!next || !cornersOnScreen(next)) return null;
  return roundCorners(next);
}

function offsetEdgeParallel(startCorners, edgeName, from, to) {
  const edges = edgesFromCorners(startCorners);
  const line = edges[edgeName];
  const len = Math.hypot(line.d.x, line.d.y) || 1;
  const nx = -line.d.y / len;
  const ny = line.d.x / len;
  const dist = (to.x - from.x) * nx + (to.y - from.y) * ny;
  edges[edgeName] = {
    p: { x: line.p.x + nx * dist, y: line.p.y + ny * dist },
    d: line.d,
  };
  const next = cornersFromEdges(edges);
  if (!next || !cornersOnScreen(next)) return null;
  return roundCorners(next);
}

function freeCornersOn() {
  return $("free-corners").checked;
}

function syncModeUi() {
  state.freeCorners = freeCornersOn();
  $("stage").classList.toggle("parallel", !state.freeCorners);
  $("stage").title = state.freeCorners
    ? "Клик — выделить угол или сторону. Стрелки — сдвиг, Shift — по 10 px."
    : "Стороны параллельны. Клик — выделить угол или сторону. Стрелки — сдвиг.";
}

function pickKey(pick) {
  if (!pick) return "";
  if (pick.type === "corner") return `corner:${pick.i}`;
  if (pick.type === "edge") return `edge:${pick.name}`;
  return pick.type;
}

function setPick(pick) {
  state.pick = pick;
  paintSelection();
}

function paintSelection() {
  const svg = $("quad");
  if (!svg) return;
  svg.querySelectorAll(".selected").forEach((el) => el.classList.remove("selected"));
  $("stage").classList.toggle("picked-move", state.pick && state.pick.type === "move");
  if (!state.pick) return;
  if (state.pick.type === "corner") {
    svg.querySelectorAll(`[data-c="${state.pick.i}"]`).forEach((el) => el.classList.add("selected"));
  } else if (state.pick.type === "edge") {
    svg.querySelectorAll(`[data-edge="${state.pick.name}"]`).forEach((el) => el.classList.add("selected"));
  }
}

function nudgeBy(dx, dy) {
  const start = state.geometry.corners.map((c) => ({ ...c }));
  const pick = state.pick;
  if (!pick || pick.type === "move") {
    const shifted = start.map((p) => ({ x: p.x + dx, y: p.y + dy }));
    if (cornersOnScreen(shifted)) {
      state.geometry.corners = roundCorners(shifted);
    } else if (freeCornersOn()) {
      state.geometry.corners = start.map((p) => ({
        x: Math.max(0, Math.min(state.screen.w, p.x + dx)),
        y: Math.max(0, Math.min(state.screen.h, p.y + dy)),
      }));
    }
    return;
  }
  if (pick.type === "corner") {
    const i = pick.i;
    const target = {
      x: Math.max(0, Math.min(state.screen.w, start[i].x + dx)),
      y: Math.max(0, Math.min(state.screen.h, start[i].y + dy)),
    };
    if (freeCornersOn()) {
      state.geometry.corners = start.map((p, idx) => (idx === i ? target : { ...p }));
    } else {
      const next = moveCornerParallel(start, i, target);
      if (next) state.geometry.corners = next;
    }
    return;
  }
  if (pick.type === "edge") {
    if (freeCornersOn()) {
      const [a, b] = EDGE_CORNERS[pick.name];
      state.geometry.corners = start.map((p, idx) => {
        if (idx !== a && idx !== b) return { ...p };
        return {
          x: Math.max(0, Math.min(state.screen.w, p.x + dx)),
          y: Math.max(0, Math.min(state.screen.h, p.y + dy)),
        };
      });
    } else {
      const next = offsetEdgeParallel(start, pick.name, { x: 0, y: 0 }, { x: dx, y: dy });
      if (next) state.geometry.corners = next;
    }
  }
}

function layoutWindow() {
  const svg = $("quad");
  const poly = $("quad-poly");
  const c = state.geometry.corners;
  svg.setAttribute("viewBox", `0 0 ${state.screen.w} ${state.screen.h}`);
  const pts = `${c[0].x},${c[0].y} ${c[1].x},${c[1].y} ${c[3].x},${c[3].y} ${c[2].x},${c[2].y}`;
  poly.setAttribute("points", pts);
  Object.entries(EDGE_CORNERS).forEach(([name, [a, b]]) => {
    const line = svg.querySelector(`line[data-edge="${name}"]`);
    if (!line) return;
    line.setAttribute("x1", c[a].x);
    line.setAttribute("y1", c[a].y);
    line.setAttribute("x2", c[b].x);
    line.setAttribute("y2", c[b].y);
  });
  const r = Math.max(22, Math.round(Math.min(state.screen.w, state.screen.h) * 0.04));
  c.forEach((p, i) => {
    const circle = svg.querySelector(`circle[data-c="${i}"]`);
    if (circle) {
      circle.setAttribute("cx", p.x);
      circle.setAttribute("cy", p.y);
      circle.setAttribute("r", r);
    }
    const sq = svg.querySelector(`rect.corner-sq[data-c="${i}"]`);
    if (!sq) return;
    const side = Math.round(r * 1.55);
    sq.setAttribute("x", p.x - side / 2);
    sq.setAttribute("y", p.y - side / 2);
    sq.setAttribute("width", side);
    sq.setAttribute("height", side);
  });
  Object.entries(EDGE_CORNERS).forEach(([name, [a, b]]) => {
    const mark = svg.querySelector(`rect.edge-mark[data-edge="${name}"]`);
    if (!mark) return;
    const mx = (c[a].x + c[b].x) / 2;
    const my = (c[a].y + c[b].y) / 2;
    const ang = (Math.atan2(c[b].y - c[a].y, c[b].x - c[a].x) * 180) / Math.PI;
    const w = r * 2.3;
    const h = r * 0.72;
    mark.setAttribute("x", mx - w / 2);
    mark.setAttribute("y", my - h / 2);
    mark.setAttribute("width", w);
    mark.setAttribute("height", h);
    mark.setAttribute("transform", `rotate(${ang} ${mx} ${my})`);
  });
  const midX = (c[0].x + c[1].x + c[2].x + c[3].x) / 4;
  const midY = (c[0].y + c[1].y + c[2].y + c[3].y) / 4;
  const label = $("win-label");
  label.setAttribute("x", midX);
  label.setAttribute("y", midY);
  label.textContent = state.freeCorners ? "4 угла" : "стороны ∥";
  syncModeUi();
  paintSelection();
}

function fmtTime(ts) {
  const d = new Date((ts || 0) * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

function appendLog(events) {
  const box = $("log");
  if (!box || !events || !events.length) return;
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  for (const ev of events) {
    if (!ev || ev.id <= state.lastLogId) continue;
    state.lastLogId = ev.id;
    const li = document.createElement("li");
    li.className = ev.level || "info";
    li.innerHTML = `<span class="t">${fmtTime(ev.ts)}</span><span class="lvl">${ev.level || "info"}</span><span class="msg"></span>`;
    li.querySelector(".msg").textContent = ev.msg || "";
    box.appendChild(li);
  }
  while (box.children.length > 400) box.removeChild(box.firstChild);
  if (atBottom) box.scrollTop = box.scrollHeight;
}

async function refreshLogs() {
  try {
    const data = await api(`/api/logs?since=${state.lastLogId}`);
    appendLog(data.events || []);
  } catch (err) {
    console.error(err);
  }
}

async function api(path, options = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 8000);
  try {
    const res = await fetch(path, { credentials: "same-origin", signal: ctrl.signal, ...options });
    if (res.status === 401) {
      location.replace("/login.html");
      throw new Error("нужен вход");
    }
    const text = await res.text();
    try {
      return JSON.parse(text);
    } catch (err) {
      throw new Error(`Ответ не JSON (${res.status}) ${path}`);
    }
  } catch (err) {
    if (err && err.name === "AbortError") throw new Error("нет ответа от плеера");
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function hostHint() {
  return `${location.protocol}//${location.host}`;
}

function deskUrl(port) {
  const n = Number(port);
  if (!n || n === 80) return `${location.protocol}//${location.hostname}/`;
  return `${location.protocol}//${location.hostname}:${n}/`;
}

function fillDeskPort(port) {
  const n = Number(port) || 8080;
  if ($("desk-port") && document.activeElement !== $("desk-port")) $("desk-port").value = String(n);
  if ($("desk-url")) {
    const href = deskUrl(n);
    $("desk-url").innerHTML = `открыть: <a href="${href}" target="_blank" rel="noopener">${href}</a>`;
  }
}

async function loadAuth() {
  try {
    const me = await api("/api/auth/me");
    if ($("auth-user")) $("auth-user").textContent = `вход: ${me.user || "—"}${me.via ? " · " + me.via : ""}`;
    if ($("api-token")) $("api-token").value = me.token || "";
    fillDeskPort(me.desk_port);
    if ($("api-help")) {
      const token = $("api-token") && $("api-token").value ? $("api-token").value : "TOKEN";
      $("api-help").textContent = `curl -s -H "Authorization: Bearer ${token}" ${hostHint()}/api/status`;
    }
  } catch (err) {
    console.error(err);
  }
}

function netMethod() {
  const btn = document.querySelector("#net-method-seg .iptv-seg__btn.is-active");
  return btn ? btn.dataset.value : "dhcp";
}

function selectedAdapter() {
  const btn = document.querySelector("#net-adapter .net-tab.active");
  return btn ? btn.dataset.value : "eth";
}

function isWifiIface(iface) {
  if (!iface) return false;
  return iface.kind === "wifi" || String(iface.name || "").startsWith("wlan");
}

function ifaceForAdapter(data) {
  const list = (data && data.interfaces) || [];
  if (selectedAdapter() === "wifi") {
    return list.find((item) => isWifiIface(item)) || null;
  }
  return list.find((item) => !isWifiIface(item)) || list[0] || null;
}

function setSeg(root, value) {
  if (window.IptvSeg) {
    const id = typeof root === "string" ? String(root).replace(/^#/, "") : root;
    IptvSeg.set(id, value);
    return;
  }
  const el = typeof root === "string" ? document.querySelector(root.startsWith("#") ? root : `#${root}`) : root;
  if (!el) return;
  el.querySelectorAll(".iptv-seg__btn").forEach((btn) => {
    const on = btn.dataset.value === value;
    btn.classList.toggle("is-active", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
  });
}

function bindSeg(root, onChange) {
  const el = typeof root === "string" ? document.querySelector(root) : root;
  if (!el || el.dataset.boundSeg) return;
  el.dataset.boundSeg = "1";
  el.addEventListener("click", (ev) => {
    const btn = ev.target.closest(".iptv-seg__btn");
    if (!btn || btn.disabled || !el.contains(btn)) return;
    setSeg(el, btn.dataset.value);
    if (onChange) onChange(btn.dataset.value);
  });
}

function showAdapter(name) {
  if (name !== "wifi") name = "eth";
  document.querySelectorAll("#net-adapter .net-tab").forEach((btn) => {
    const on = btn.dataset.value === name;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  applyIfaceToForm(state.net || { interfaces: [] });
  syncAdapterUi();
}

function syncAdapterUi() {
  const wifi = selectedAdapter() === "wifi";
  const ethPanel = $("adapter-eth");
  const wifiPanel = $("adapter-wifi");
  const ip = $("net-ip-block");
  if (ethPanel) {
    ethPanel.classList.toggle("hidden", wifi);
    ethPanel.hidden = wifi;
  }
  if (wifiPanel) {
    wifiPanel.classList.toggle("hidden", !wifi);
    wifiPanel.hidden = !wifi;
  }
  if (ip) {
    const dest = wifi ? wifiPanel : ethPanel;
    if (dest && ip.parentElement !== dest) dest.appendChild(ip);
  }
  const iface = ifaceForAdapter(state.net);
  if ($("net-adapter-now")) {
    if (!iface) $("net-adapter-now").textContent = "адаптер не найден";
    else {
      const ipText = iface.address ? `${iface.address}/${iface.prefix}` : "нет адреса";
      $("net-adapter-now").textContent = `${iface.name} · ${ipText}${iface.gateway ? " · gw " + iface.gateway : ""}`;
    }
  }
}

function syncNetMethod() {
  const box = $("net-static");
  if (box) box.classList.toggle("is-disabled", netMethod() !== "static");
}

function isValidIPv4(value) {
  const parts = String(value || "").trim().split(".");
  if (parts.length !== 4) return false;
  return parts.every((part) => /^(0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255);
}

function netmaskToPrefix(mask) {
  if (!isValidIPv4(mask)) return null;
  const octets = mask.split(".").map(Number);
  let bits = 0;
  let seenZero = false;
  for (const octet of octets) {
    for (let i = 7; i >= 0; i -= 1) {
      const bit = (octet >> i) & 1;
      if (bit) {
        if (seenZero) return null;
        bits += 1;
      } else {
        seenZero = true;
      }
    }
  }
  return bits;
}

function formatIPv4(value, deleting) {
  const slash = String(value || "").indexOf("/");
  let host = slash >= 0 ? String(value).slice(0, slash) : String(value || "");
  let suffix = slash >= 0 ? String(value).slice(slash) : "";
  host = host.replace(/[^\d.]/g, "").replace(/\.{2,}/g, ".");
  if (host.startsWith(".")) host = host.slice(1);
  const raw = host.split(".");
  const octets = [];
  for (const part of raw) {
    if (octets.length >= 4) break;
    let rest = part;
    if (rest === "") {
      octets.push("");
      continue;
    }
    while (rest.length > 3 && octets.length < 3) {
      octets.push(String(Math.min(255, parseInt(rest.slice(0, 3), 10))));
      rest = rest.slice(3);
    }
    if (octets.length >= 4) break;
    const num = parseInt(rest, 10);
    octets.push(Number.isNaN(num) ? "" : String(Math.min(255, num)));
  }
  if (octets.length > 4) octets.length = 4;
  let out = octets.join(".");
  const last = octets[octets.length - 1] || "";
  if (!deleting && octets.length && octets.length < 4 && last !== "") {
    if (last.length === 3 || (last.length === 2 && Number(last) > 25)) out += ".";
  }
  if (suffix.startsWith("/")) {
    const pref = suffix.slice(1).replace(/\D/g, "").slice(0, 2);
    out += `/${pref}`;
  }
  return out;
}

function formatIPv4List(value, deleting) {
  const text = String(value || "");
  const match = text.match(/^(.*?)([^\s,]*)$/);
  const head = (match ? match[1] : "").replace(/[^\d.,\s]/g, "");
  const tail = match ? match[2] : text;
  if (!tail) return head;
  return head + formatIPv4(tail, deleting);
}

function formatPrefixInput(value, deleting) {
  const digits = String(value || "").replace(/[^\d.]/g, "");
  if (digits.includes(".") || digits.replace(/\D/g, "").length > 2) {
    return formatIPv4(digits, deleting);
  }
  return digits.replace(/\D/g, "").slice(0, 2);
}

function parsePrefixValue(raw) {
  const text = String(raw || "").trim().replace(/\.$/, "");
  if (!text) return { ok: false, error: "укажите префикс" };
  if (text.includes(".")) {
    const mask = formatIPv4(text, true).replace(/\.$/, "");
    const bits = netmaskToPrefix(mask);
    if (bits == null || bits < 8 || bits > 32) return { ok: false, error: "некорректная маска" };
    return { ok: true, value: bits, display: String(bits) };
  }
  const num = Number(text.replace(/\D/g, ""));
  if (!Number.isInteger(num) || num < 8 || num > 32) return { ok: false, error: "префикс 8–32" };
  return { ok: true, value: num, display: String(num) };
}

function parseAddressValue(raw) {
  let text = String(raw || "").trim();
  let prefix = null;
  if (text.includes("/")) {
    const [ip, pref] = text.split("/");
    text = ip;
    const parsed = parsePrefixValue(pref);
    if (parsed.ok) prefix = parsed.value;
  }
  const address = formatIPv4(text, true).replace(/\.$/, "");
  if (!isValidIPv4(address)) return { ok: false, error: "некорректный адрес" };
  return { ok: true, address, prefix };
}

function parseDnsValue(raw) {
  const tokens = String(raw || "").split(/[,\s]+/).filter(Boolean);
  if (!tokens.length) return { ok: false, error: "укажите DNS" };
  const ips = [];
  for (const token of tokens) {
    const ip = formatIPv4(token, true).replace(/\.$/, "");
    if (!isValidIPv4(ip)) return { ok: false, error: "некорректный DNS" };
    ips.push(ip);
  }
  return { ok: true, value: ips.join(" ") };
}

function markField(el, ok) {
  if (!el) return;
  el.classList.toggle("is-bad", !ok);
}

function bindAutoIp(el, kind) {
  if (!el || el.dataset.autoIp) return;
  el.dataset.autoIp = "1";
  el.addEventListener("input", (ev) => {
    const deleting = Boolean(ev.inputType && ev.inputType.startsWith("delete"));
    const pos = el.selectionStart;
    const before = el.value;
    const next = kind === "list"
      ? formatIPv4List(before, deleting)
      : kind === "prefix"
        ? formatPrefixInput(before, deleting)
        : formatIPv4(before, deleting);
    if (next !== before) {
      el.value = next;
      const extra = next.length - before.length;
      const caret = Math.max(0, (pos || 0) + extra);
      try { el.setSelectionRange(caret, caret); } catch (err) { /* ignore */ }
    }
    if (kind === "list") markField(el, !el.value.trim() || parseDnsValue(el.value).ok);
    else if (kind === "prefix") markField(el, !el.value.trim() || parsePrefixValue(el.value).ok);
    else markField(el, !el.value.trim() || parseAddressValue(el.value).ok);
  });
  el.addEventListener("blur", () => {
    if (kind === "prefix" && el.value.includes(".")) {
      const parsed = parsePrefixValue(el.value);
      if (parsed.ok) el.value = parsed.display;
      markField(el, parsed.ok || !el.value.trim());
      return;
    }
    if (kind === "ip" && el.value.includes("/")) {
      const parsed = parseAddressValue(el.value);
      if (parsed.ok) {
        el.value = parsed.address;
        if (parsed.prefix != null && $("net-prefix")) $("net-prefix").value = String(parsed.prefix);
      }
      markField(el, parsed.ok || !el.value.trim());
    }
  });
}

function fillNetwork(data) {
  state.net = data;
  if ($("net-hostname") && document.activeElement !== $("net-hostname")) {
    $("net-hostname").value = data.hostname || "";
  }
  if ($("net-now")) $("net-now").textContent = `хост ${data.hostname || "—"}`;
  const list = $("net-ifaces");
  if (list) {
    list.innerHTML = "";
    for (const iface of data.interfaces || []) {
      const li = document.createElement("li");
      const ip = iface.address ? `${iface.address}/${iface.prefix}` : "нет адреса";
      const gw = iface.gateway ? ` · gw ${iface.gateway}` : "";
      const kind = isWifiIface(iface) ? "Wi‑Fi" : "кабель";
      li.innerHTML = `<span>${kind} ${iface.name} · ${ip}${gw}</span><span class="meta">${iface.state} · ${iface.method} · ${iface.mac || ""}</span>`;
      list.appendChild(li);
    }
  }
  const wifiBtn = document.querySelector('#net-adapter [data-value="wifi"]');
  const hasWifi = ((data.interfaces) || []).some((item) => isWifiIface(item));
  if (wifiBtn) {
    wifiBtn.disabled = !hasWifi;
    if (!hasWifi && selectedAdapter() === "wifi") showAdapter("eth");
  }
  applyIfaceToForm(data);
  fillWifi(data);
  syncAdapterUi();
}

function applyIfaceToForm(data) {
  const el = document.activeElement;
  if (el && ["net-hostname", "net-address", "net-prefix", "net-gateway", "net-dns"].includes(el.id)) {
    return;
  }
  const iface = ifaceForAdapter(data);
  if (!iface) return;
  setSeg("#net-method-seg", iface.method === "static" ? "static" : "dhcp");
  if ($("net-address")) $("net-address").value = iface.address || "";
  if ($("net-prefix")) $("net-prefix").value = iface.prefix || "";
  if ($("net-gateway")) $("net-gateway").value = iface.gateway || "";
  if ($("net-dns")) $("net-dns").value = (iface.dns || []).join(" ");
  syncNetMethod();
}

function fillWifi(data) {
  const wifi = (data && data.wifi) || {};
  if ($("wifi-on")) $("wifi-on").checked = !!wifi.radio;
  let text = "Wi‑Fi";
  if (!wifi.hardware) text = "адаптер не найден";
  else if (wifi.blocked) text = "заблокирован (rfkill)";
  else if (!wifi.radio) text = "адаптер выключен";
  else if (wifi.ssid) text = `подключено: ${wifi.ssid}`;
  else text = wifi.state ? `включён · ${wifi.state}` : "включён, нет сети";
  if ($("wifi-now")) $("wifi-now").textContent = text;
  if (wifi.ssid && $("wifi-ssid") && document.activeElement !== $("wifi-ssid")) {
    $("wifi-ssid").value = wifi.ssid;
  }
  if (!wifi.radio) clearWifiNets();
}

function clearWifiNets() {
  const list = $("wifi-nets");
  const dl = $("wifi-ssids");
  if (list) {
    list.innerHTML = "";
    list.hidden = true;
    list.classList.add("hidden");
  }
  if (dl) dl.innerHTML = "";
}

function renderWifiNets(networks) {
  const list = $("wifi-nets");
  const dl = $("wifi-ssids");
  if (!list) return;
  list.innerHTML = "";
  if (dl) dl.innerHTML = "";
  list.hidden = false;
  list.classList.remove("hidden");
  if (!networks || !networks.length) {
    const empty = document.createElement("li");
    empty.textContent = "сети не найдены";
    list.appendChild(empty);
    return;
  }
  for (const net of networks) {
    if (dl) {
      const opt = document.createElement("option");
      opt.value = net.ssid;
      dl.appendChild(opt);
    }
    const li = document.createElement("li");
    if (net.active) li.classList.add("active");
    const name = document.createElement("span");
    name.textContent = net.ssid;
    const meta = document.createElement("span");
    meta.className = "meta";
    meta.textContent = `${net.signal}% · ${net.security}${net.active ? " · сейчас" : ""}`;
    li.appendChild(name);
    li.appendChild(meta);
    li.addEventListener("click", () => {
      if ($("wifi-ssid")) $("wifi-ssid").value = net.ssid;
      if ($("wifi-ssid")) $("wifi-ssid").dataset.security = net.security || "";
      list.querySelectorAll("li").forEach((item) => item.classList.remove("active"));
      li.classList.add("active");
      if ($("wifi-password")) $("wifi-password").focus();
    });
    list.appendChild(li);
  }
}

async function wifiApi(body, waitText) {
  if ($("wifi-status")) $("wifi-status").textContent = waitText || "…";
  try {
    const data = await api("/api/network/wifi", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (data.ok) fillNetwork(data);
    if ($("wifi-status")) {
      $("wifi-status").textContent = data.ok
        ? ((data.changed || []).join(", ") || "готово")
        : (data.error || "ошибка");
    }
    return data;
  } catch (err) {
    if ($("wifi-status")) $("wifi-status").textContent = err.message || "ошибка";
    return { ok: false, error: err.message || "ошибка" };
  }
}

async function loadNetwork() {
  try {
    const data = await api("/api/network");
    fillNetwork(data);
    if ($("net-status")) {
      $("net-status").textContent = data.error ? data.error : "актуально";
    }
  } catch (err) {
    if ($("net-status")) $("net-status").textContent = err.message || "ошибка сети";
  }
}

function setUsbBadge(id, on, okText, offText) {
  const el = $(id);
  if (!el) return;
  el.textContent = on ? okText : offText;
  el.classList.remove("warn");
  el.classList.toggle("on", on);
  el.classList.toggle("off", !on);
}

function applyUsbHead(usb) {
  const el = $("nav-stat-usb");
  const wrap = el && el.closest(".site-stat--usb");
  if (!el) return;
  const mounted = !!(usb && usb.mounted);
  const present = !!(usb && (usb.present || usb.connected || (usb.devices && usb.devices.length)));
  let text = "нет";
  let tone = "is-off";
  if (mounted) {
    text = "есть";
    tone = "is-on";
  } else if (present) {
    text = "не смнт";
    tone = "is-warn";
  }
  el.textContent = text;
  if (wrap) {
    wrap.classList.remove("is-on", "is-off", "is-warn");
    if (tone) wrap.classList.add(tone);
  }
}

function fillUsb(data) {
  const stick = (data && data.stick) || {};
  const rs232 = (data && data.rs232) || {};
  const sticks = stick.devices || [];
  applyUsbHead({
    mounted: !!stick.mounted,
    present: !!sticks.length,
    connected: !!stick.connected,
    devices: sticks,
  });
  setUsbBadge("usb-stick-badge", !!stick.mounted, stick.mounted ? "смонтирована" : "есть", "нет");
  if (!sticks.length) {
    setUsbBadge("usb-stick-badge", false, "смонтирована", "нет");
    if ($("usb-stick-now")) $("usb-stick-now").textContent = "флешка не подключена — вставьте USB, смонтируется сама";
  } else if (stick.mounted) {
    const bits = ["ролики"];
    if (stick.config_path) bits.push("геометрия");
    if (stick.logs_path) bits.push("журнал");
    if ($("usb-stick-now")) {
      $("usb-stick-now").textContent = `готово · ${bits.join(", ")} на флешке`;
    }
  } else {
    setUsbBadge("usb-stick-badge", false, "смонтирована", "не смонтирована");
    const badge = $("usb-stick-badge");
    if (badge) {
      badge.classList.remove("off");
      badge.classList.add("warn");
    }
    if ($("usb-stick-now")) $("usb-stick-now").textContent = "носитель виден, но не смонтирован";
  }
  const list = $("usb-sticks");
  if (list) {
    list.innerHTML = "";
    for (const item of sticks) {
      const li = document.createElement("li");
      const where = item.mounted ? item.mountpoint : "не смонтирована";
      li.innerHTML = `<span>${item.name || item.device} · ${item.size_h} · ${item.fstype || "?"}</span><span class="meta">${where}</span>`;
      list.appendChild(li);
    }
  }

  const adapters = rs232.adapters || [];
  const ws = adapters.filter((item) => item.waveshare);
  setUsbBadge("usb-rs232-badge", !!rs232.connected, "подключено", "нет");
  if ($("usb-rs232-now")) {
    if (rs232.connected) {
      $("usb-rs232-now").textContent = `${rs232.title} · ${rs232.device}`;
    } else if (adapters.length) {
      $("usb-rs232-now").textContent = "есть другой USB-serial, это не WaveShare";
    } else {
      $("usb-rs232-now").textContent = "переходник не найден";
    }
  }
  const slist = $("usb-serial");
  if (slist) {
    slist.innerHTML = "";
    for (const item of adapters) {
      const li = document.createElement("li");
      const chip = item.chipset ? ` · ${item.chipset}` : "";
      li.innerHTML = `<span>${item.title}${chip} · ${item.device}</span><span class="meta">${item.vendor_id}:${item.product_id} · ${item.serial || "без s/n"}</span>`;
      slist.appendChild(li);
    }
  }
}

async function loadUsb() {
  if (state.usbBusy) return;
  try {
    const data = await api("/api/usb");
    fillUsb(data);
  } catch (err) {
    if ($("usb-stick-now")) $("usb-stick-now").textContent = err.message || "ошибка USB";
    if ($("usb-rs232-now")) $("usb-rs232-now").textContent = err.message || "ошибка USB";
  }
}

function projHasCmd(data, key) {
  if (!data) return false;
  if (key === "on" && data.has_on != null) return !!data.has_on;
  if (key === "off" && data.has_off != null) return !!data.has_off;
  return !!(String(data[key] || "").trim());
}

function projStateText(data) {
  const st = (data && data.state) || {};
  if (st.label) return st.label;
  if (st.text) return st.text;
  return "";
}

function projStateFrom(data) {
  if (!data) return {};
  if (data.state) return data.state;
  return {
    request: data.request || "",
    text: data.reply_text || "",
    code: data.reply_code || "",
    label: data.reply_label || "",
    hex: data.reply || "",
    error: data.reply_error || data.error || "",
  };
}

function projReplyCaption(st) {
  st = st || {};
  if (st.error) {
    const raw = st.text || "";
    return raw ? `${raw} · ${st.error}` : st.error;
  }
  const code = st.code || st.text || "";
  const label = st.label || "";
  if (code && label && label !== code) return `${code} (${label})`;
  if (label) return label;
  if (code) return code;
  if (st.hex) return st.hex;
  return "—";
}

function fillProjIo(data) {
  const st = projStateFrom(data);
  const req = st.request || "—";
  const rep = projReplyCaption(st);
  document.querySelectorAll(".proj-io").forEach((box) => {
    const reqEl = box.querySelector("[data-proj='req']");
    const repEl = box.querySelector("[data-proj='rep']");
    if (reqEl) reqEl.textContent = req;
    if (repEl) repEl.textContent = rep;
  });
}

function setProjStateBadge(data) {
  const el = $("proj-state-badge");
  if (!el) return;
  const hasStatus = !!(data && (data.has_status || String(data.status || "").trim()));
  const connected = !!(data && data.connected);
  const st = (data && data.state) || {};
  const label = projStateText(data);
  if (!hasStatus) {
    el.textContent = "нет опроса";
    el.className = "badge off";
    return;
  }
  if (!connected) {
    el.textContent = st.error || "нет RS232";
    el.className = "badge off";
    return;
  }
  if (st.error && !label) {
    el.textContent = st.error;
    el.className = "badge warn";
    return;
  }
  el.textContent = label || "опрос…";
  el.className = `badge ${label ? "on" : "muted"}`;
}

function applyProjHead(data) {
  const el = $("nav-stat-proj");
  const wrap = el && el.closest(".site-stat--proj");
  if (!el) return;
  const connected = !!(data && data.connected);
  const st = (data && data.state) || {};
  const code = String(st.code || st.text || "").toUpperCase();
  const label = projStateText(data);
  let text = "—";
  let tone = "";
  if (!connected) {
    text = "нет";
    tone = "is-off";
  } else if (st.error && !label) {
    text = "ошибка";
    tone = "is-warn";
  } else if (label) {
    text = label;
    if (code === "OK1") tone = "is-on";
    else if (code === "OK0" || code === "INFO0") tone = "is-off";
    else if (code.startsWith("INFO")) tone = "is-warn";
    else tone = "is-on";
  } else {
    text = "RS232";
    tone = "is-on";
  }
  el.textContent = text;
  if (wrap) {
    wrap.classList.remove("is-on", "is-off", "is-warn");
    if (tone) wrap.classList.add(tone);
  }
}

function updateProjQuick(data) {
  const connected = !!(data && data.connected);
  const baud = data && data.baud ? data.baud : 9600;
  const hasOn = projHasCmd(data, "on");
  const hasOff = projHasCmd(data, "off");
  const stateText = projStateText(data);
  setUsbBadge("proj-badge", connected, stateText || `RS232 · ${baud}`, "нет RS232");
  setProjStateBadge(data);
  fillProjIo(data);
  applyProjHead(data);
  if ($("proj-on")) {
    $("proj-on").disabled = !connected || !hasOn;
    $("proj-on").title = !connected ? "подключите USB-RS232" : (hasOn ? "" : "задайте команду на вкладке Проектор");
  }
  if ($("proj-off")) {
    $("proj-off").disabled = !connected || !hasOff;
    $("proj-off").title = !connected ? "подключите USB-RS232" : (hasOff ? "" : "задайте команду на вкладке Проектор");
  }
}

function refreshProjSelect(sel) {
  if (sel && window.IptvDropdown && typeof IptvDropdown.refresh === "function") {
    IptvDropdown.refresh(sel);
  }
}

function projDropdownOpen() {
  return !!document.querySelector("#tab-projector .iptv-dd.is-open");
}

function fillProjector(data, overwriteCommands) {
  const adapters = (data && data.adapters) || [];
  const connected = !!(data && data.connected);
  const sel = $("proj-device");
  if (sel && !projDropdownOpen()) {
    const preferred = data.device || data.active_device || "";
    sel.innerHTML = "";
    if (!adapters.length) {
      const empty = document.createElement("option");
      empty.value = "";
      empty.textContent = "нет COM-порта";
      sel.appendChild(empty);
      sel.value = "";
      sel.disabled = true;
    } else {
      sel.disabled = false;
      const seen = new Set();
      for (const item of adapters) {
        const opt = document.createElement("option");
        opt.value = item.device || "";
        const chip = item.chipset ? ` · ${item.chipset}` : "";
        opt.textContent = `${item.title || item.device}${chip} · ${item.device}`;
        sel.appendChild(opt);
        seen.add(item.device);
      }
      if (preferred && !seen.has(preferred)) {
        const missing = document.createElement("option");
        missing.value = preferred;
        missing.textContent = `${preferred} (не найден)`;
        sel.appendChild(missing);
      }
      sel.value = seen.has(preferred) ? preferred : (adapters[0].device || "");
    }
    refreshProjSelect(sel);
  }
  const baud = $("proj-baud");
  if (baud && document.activeElement !== baud && !projDropdownOpen()) {
    baud.value = String((data && data.baud) || 9600);
    refreshProjSelect(baud);
  }
  if (overwriteCommands) {
    if ($("proj-on-cmd") && document.activeElement !== $("proj-on-cmd")) {
      $("proj-on-cmd").value = (data && data.on) || "";
    }
    if ($("proj-off-cmd") && document.activeElement !== $("proj-off-cmd")) {
      $("proj-off-cmd").value = (data && data.off) || "";
    }
    if ($("proj-status-cmd") && document.activeElement !== $("proj-status-cmd")) {
      $("proj-status-cmd").value = (data && data.status) || "";
    }
    if ($("proj-status-interval") && document.activeElement !== $("proj-status-interval")) {
      $("proj-status-interval").value = String((data && data.status_interval) || 5);
    }
    if ($("proj-codes") && document.activeElement !== $("proj-codes")) {
      $("proj-codes").value = (data && data.codes) || "";
    }
  }
  setUsbBadge("proj-port-badge", connected, "подключено", "нет");
  if ($("proj-port-now")) {
    if (connected) {
      const where = data.persist ? "persist" : "локально (persist не смонтирован)";
      $("proj-port-now").textContent = `${data.title || data.active_device} · ${data.baud || 9600} бод · ${where}`;
    } else {
      $("proj-port-now").textContent = (data && data.error) || "USB-RS232 не подключён";
    }
  }
  updateProjQuick({
    ...(data || {}),
    has_on: projHasCmd(data, "on"),
    has_off: projHasCmd(data, "off"),
  });
}

function setProjLine(id, text) {
  const el = $(id);
  if (!el) return;
  el.textContent = text || "—";
  el.classList.remove("hidden");
}

async function loadProjector(overwriteCommands) {
  try {
    const data = await api("/api/projector");
    fillProjector(data, overwriteCommands);
    return data;
  } catch (err) {
    if ($("proj-port-now")) $("proj-port-now").textContent = err.message || "ошибка проектора";
  }
}

async function saveProjector() {
  setProjLine("proj-status", "сохраняю…");
  try {
    const data = await api("/api/projector", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        device: $("proj-device") ? $("proj-device").value : "",
        baud: Number(($("proj-baud") && $("proj-baud").value) || 9600),
        on: $("proj-on-cmd") ? $("proj-on-cmd").value : "",
        off: $("proj-off-cmd") ? $("proj-off-cmd").value : "",
        status: $("proj-status-cmd") ? $("proj-status-cmd").value : "",
        status_interval: Number(($("proj-status-interval") && $("proj-status-interval").value) || 5),
        codes: $("proj-codes") ? $("proj-codes").value : "",
      }),
    });
    if (!data.ok) {
      setProjLine("proj-status", data.error || "ошибка сохранения");
      return;
    }
    fillProjector(data, true);
    setProjLine("proj-status", data.persist ? "сохранено на persist" : "сохранено локально (persist не смонтирован)");
  } catch (err) {
    setProjLine("proj-status", err.message || "ошибка сохранения");
  }
}

async function projectorPower(action, opts) {
  const confirmOff = !!(opts && opts.confirmOff);
  const statusId = (opts && opts.statusId) || "proj-status";
  if (action === "off" && confirmOff) {
    const ok = window.IptvConfirm
      ? await IptvConfirm.ask("Выключить проектор?", "Выключить")
      : window.confirm("Выключить проектор?");
    if (!ok) return;
  }
  const pending = action === "on" ? "включаю…" : "выключаю…";
  fillProjIo({
    request: action === "on"
      ? ($("proj-on-cmd") && $("proj-on-cmd").value)
      : ($("proj-off-cmd") && $("proj-off-cmd").value),
    reply_label: pending,
  });
  if (statusId === "proj-status") setProjLine("proj-status", pending);
  try {
    const data = await api("/api/projector/power", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    });
    if (!data.ok) {
      fillProjIo({ request: data.request, error: data.error || "ошибка" });
      if (statusId === "proj-status") setProjLine("proj-status", data.error || "ошибка");
      return;
    }
    fillProjIo(data);
    if (statusId === "proj-status") setProjLine("proj-status", action === "on" ? "включение отправлено" : "выключение отправлено");
    await loadProjector(false);
  } catch (err) {
    fillProjIo({ error: err.message || "ошибка" });
    if (statusId === "proj-status") setProjLine("proj-status", err.message || "ошибка");
  }
}

async function projectorSend(command, label) {
  const text = String(command || "").trim();
  if (!text) {
    setProjLine("proj-status", `не задана команда ${label}`);
    return;
  }
  fillProjIo({ request: text, reply_label: "отправка…" });
  setProjLine("proj-status", "отправка…");
  try {
    const data = await api("/api/projector/send", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ command: text }),
    });
    if (!data.ok) {
      fillProjIo({ request: text, error: data.error || "ошибка" });
      setProjLine("proj-status", data.error || "ошибка");
      return;
    }
    fillProjIo(data);
    setProjLine("proj-status", `${label} отправлено (не сохранено)`);
    await loadProjector(false);
  } catch (err) {
    fillProjIo({ request: text, error: err.message || "ошибка" });
    setProjLine("proj-status", err.message || "ошибка");
  }
}

function uploadWithProgress(url, file, noteId) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.withCredentials = true;
    xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));
    xhr.setRequestHeader("Content-Type", file.type || "application/octet-stream");
    const note = noteId;
    const show = (text, kind, progress) => {
      if (!window.IptvNote) return;
      const opts = { el: note, progress };
      if (!kind) opts.sticky = true;
      IptvNote.show(text, kind || "", opts);
    };
    xhr.upload.onprogress = (ev) => {
      if (!ev.lengthComputable) return;
      const pct = Math.round((ev.loaded / ev.total) * 100);
      show(`загрузка ${file.name} · ${pct}%`, "", pct);
    };
    xhr.onload = () => {
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch (err) {
        data = {};
      }
      if (xhr.status >= 200 && xhr.status < 300 && data.ok) {
        show(`загружено: ${data.uploaded || file.name}`, "ok", 100);
        resolve(data);
        return;
      }
      const err = data.error || `ошибка ${xhr.status}`;
      show(err, "err", 100);
      reject(new Error(err));
    };
    xhr.onerror = () => {
      show("сеть оборвалась", "err", null);
      reject(new Error("сеть оборвалась"));
    };
    xhr.timeout = 600000;
    xhr.ontimeout = () => {
      show("время загрузки вышло", "err", null);
      reject(new Error("время загрузки вышло"));
    };
    show(`загрузка ${file.name} · 0%`, "", 0);
    xhr.send(file);
  });
}

function showTab(name) {
  const allowed = ["player", "usb", "projector", "security", "network"];
  if (!allowed.includes(name)) name = "player";
  document.querySelectorAll("#page-tabs .tab").forEach((btn) => {
    const on = btn.dataset.tab === name;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-selected", on ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((el) => {
    const on = el.id === `tab-${name}`;
    el.classList.toggle("hidden", !on);
    el.hidden = !on;
  });
  const hash = `#${name}`;
  if (location.hash !== hash) history.replaceState(null, "", hash);
  if (usbTimer) {
    clearInterval(usbTimer);
    usbTimer = null;
  }
  if (name === "player") requestAnimationFrame(() => layoutWindow());
  if (name === "security") loadAuth();
  if (name === "network") loadNetwork();
  if (name === "usb") {
    loadUsb();
    usbTimer = setInterval(loadUsb, 3000);
  }
  if (name === "projector") {
    loadProjector(true);
    usbTimer = setInterval(() => loadProjector(false), 3000);
  }
}

async function askDelete(message) {
  if (window.IptvConfirm) return IptvConfirm.ask(message, "Удалить");
  return window.confirm(message);
}

async function deleteUsbMedia(name) {
  const ok = await askDelete(`Удалить «${name}» с флешки?`);
  if (!ok) return;
  try {
    const data = await api(`/api/usb/files/${encodeURIComponent(name)}`, { method: "DELETE" });
    if (data.ok === false) throw new Error(data.error || "не удалено");
    if (state.selected === name) state.selected = null;
    await refresh();
  } catch (err) {
    if ($("status")) $("status").textContent = err.message || "не удалено";
  }
}

async function deletePresetFile(name) {
  const ok = await askDelete(`Удалить настройку «${name}»?`);
  if (!ok) return;
  try {
    const data = await api(`/api/presets/${encodeURIComponent(name)}`, { method: "DELETE" });
    if (data.ok === false) throw new Error(data.error || "не удалено");
    if (state.preset === name) state.preset = data.preset || null;
    if (data.presets) renderPresets(data.presets);
    else await refresh();
  } catch (err) {
    if ($("status")) $("status").textContent = err.message || "не удалено";
  }
}

function renderFiles(files) {
  const box = $("files");
  if (!box) return;
  state.files = files || [];
  box.innerHTML = "";
  const test = state.files.filter((file) => file.locked || file.source === "test");
  const usb = state.files.filter((file) => file.source === "usb");
  const add = (file) => {
    const li = document.createElement("li");
    const src = file.source || "usb";
    if (file.name === state.selected && src === state.selectedSource) li.classList.add("active");
    if (file.locked) li.classList.add("locked");
    const mb = (file.size / 1048576).toFixed(1);
    const title = file.label || file.name;
    const del = file.locked
      ? `<span class="badge muted">тест</span>`
      : `<button data-del="${encodeURIComponent(file.name)}" type="button" aria-label="Удалить">×</button>`;
    li.innerHTML = `<span></span><span class="meta">${file.kind} · ${mb} МБ ${del}</span>`;
    li.querySelector("span").textContent = title;
    const delBtn = li.querySelector("[data-del]");
    if (delBtn) {
      delBtn.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        deleteUsbMedia(file.name);
      });
    }
    li.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-del]")) return;
      state.selected = file.name;
      state.selectedSource = src;
      renderFiles(state.files);
    });
    box.appendChild(li);
  };
  test.forEach(add);
  if (!usb.length) {
    const empty = document.createElement("li");
    empty.className = "empty";
    empty.textContent = "на флешке пока нет роликов";
    box.appendChild(empty);
  } else {
    usb.forEach(add);
  }
}

function renderPresets(items) {
  const box = $("presets");
  if (!box) return;
  state.presets = items || [];
  box.innerHTML = "";
  if (!state.presets.length) {
    const empty = document.createElement("li");
    empty.className = "empty";
    empty.textContent = "пока нет сохранённых настроек";
    box.appendChild(empty);
    return;
  }
  state.presets.forEach((item) => {
    const li = document.createElement("li");
    if (item.name === state.preset) li.classList.add("active");
    const where = item.source === "usb" ? "USB" : "плата";
    li.innerHTML = `<span></span><span class="meta">${where} <button data-preset-del="${encodeURIComponent(item.name)}" type="button" aria-label="Удалить">×</button></span>`;
    li.querySelector("span").textContent = item.name;
    const delBtn = li.querySelector("[data-preset-del]");
    if (delBtn) {
      delBtn.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        deletePresetFile(item.name);
      });
    }
    li.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-preset-del]")) return;
      state.preset = item.name;
      renderPresets(state.presets);
    });
    box.appendChild(li);
  });
}

function setVolumeUi(vol, fromUser) {
  const n = Math.max(0, Math.min(100, Number(vol) || 0));
  state.volume = n;
  if ($("vol-now")) $("vol-now").textContent = String(n);
  if ($("volume") && (fromUser || Date.now() >= state.volEdit)) $("volume").value = String(n);
}

let volFadeRaf = 0;
function stopVolumeFade() {
  if (volFadeRaf) {
    cancelAnimationFrame(volFadeRaf);
    volFadeRaf = 0;
  }
}

function animateVolumeUi(to, ms) {
  const from = state.volume;
  const target = Math.max(0, Math.min(100, Number(to) || 0));
  const dur = Math.max(0, Number(ms) || 0);
  stopVolumeFade();
  if (from === target || dur <= 0) {
    setVolumeUi(target, true);
    return;
  }
  const t0 = performance.now();
  state.volEdit = Date.now() + dur + 500;
  const tick = (now) => {
    const p = Math.min(1, (now - t0) / dur);
    const eased = 0.5 - 0.5 * Math.cos(Math.PI * p);
    setVolumeUi(Math.round(from + (target - from) * eased), true);
    state.volEdit = Date.now() + 400;
    if (p < 1) volFadeRaf = requestAnimationFrame(tick);
    else {
      volFadeRaf = 0;
      setVolumeUi(target, true);
    }
  };
  volFadeRaf = requestAnimationFrame(tick);
}

function setStatus(data) {
  const hdmi = $("hdmi");
  hdmi.textContent = data.screen.connected
    ? `HDMI ${data.screen.w}×${data.screen.h}`
    : `HDMI нет · экран ${data.screen.w}×${data.screen.h}`;
  hdmi.className = `badge ${data.screen.connected ? "on" : "off"}`;
  const play = data.playing ? "играет" : "стоп";
  const err = data.error ? ` · ${data.error}` : "";
  const warn = data.config_warn ? ` · ${data.config_warn}` : "";
  $("status").textContent = `${play}${data.current ? " · " + data.current : ""}${data.source === "usb" && data.current ? " · USB" : ""}${data.source === "test" && data.current ? " · тест" : ""}${err}${warn}`;
}

function formatEthMbps(raw) {
  const s = String(raw || "").trim();
  if (!s || s === "—") return "—";
  const parts = s.split("/");
  if (parts.length >= 2) {
    return `↓${parts[0].trim()} ↑${parts[1].trim()} Мбит/с`;
  }
  return `${s} Мбит/с`;
}

function applyHostStats(stats) {
  if (!stats) return;
  if ($("nav-stat-eth-k") && stats.iface) $("nav-stat-eth-k").textContent = stats.iface;
  if ($("nav-stat-eth")) $("nav-stat-eth").textContent = formatEthMbps(stats.eth_mbps);
  if ($("nav-stat-cpu")) {
    $("nav-stat-cpu").textContent = stats.cpu != null ? `${stats.cpu}%` : "—";
  }
  if ($("nav-stat-ram")) {
    const used = stats.ram_used != null ? stats.ram_used : "—";
    const total = stats.ram_total != null ? stats.ram_total : "—";
    $("nav-stat-ram").textContent = `${used} / ${total} МБ`;
  }
}

function startHostStats() {
  if (!$("nav-stat-cpu")) return;
  let busy = false;
  const tick = () => {
    if (busy) return;
    busy = true;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 5000);
    fetch("/api/hoststats", { signal: ctrl.signal, cache: "no-store", credentials: "same-origin" })
      .then((res) => {
        if (!res.ok) throw new Error(String(res.status));
        return res.json();
      })
      .then((data) => applyHostStats(data.stats))
      .catch(() => {})
      .finally(() => {
        clearTimeout(timer);
        busy = false;
      });
  };
  tick();
  setInterval(tick, 2000);
}

async function refresh() {
  if (state.dragging || Date.now() < state.localEdit || state.refreshBusy) return;
  state.refreshBusy = true;
  try {
    const data = await api("/api/status");
    if (!data || !data.screen) throw new Error("нет данных экрана");
    state.geometry.corners = normalizeCorners(data.geometry);
    state.screen = data.screen;
    state.current = data.current;
    if (!state.selected && data.current) {
      state.selected = data.current;
      state.selectedSource = data.source === "test" ? "test" : "usb";
    }
    const usbOn = !!(data.usb && data.usb.mounted);
    applyUsbHead(data.usb);
    if ($("files-now")) {
      $("files-now").textContent = usbOn
        ? (data.usb.media_dir ? `флешка · ${data.usb.media_dir}` : "ролики с флешки · тестовый ролик встроен")
        : "флешка не подключена · можно запустить тестовый ролик";
    }
    if ($("presets-now")) {
      $("presets-now").textContent = usbOn
        ? "только геометрия и громкость · на флешке в exib/presets/"
        : "флешка не вставлена · настройки только на USB";
    }
    if ($("preset-save")) $("preset-save").disabled = !usbOn;
    if ($("preset-load")) $("preset-load").disabled = !usbOn;
    if ($("file-upload-btn")) $("file-upload-btn").classList.toggle("is-disabled", !usbOn);
    if ($("file")) $("file").disabled = !usbOn;
    writeInputs();
    layoutWindow();
    renderFiles(data.files || []);
    setStatus(data);
    if (data.projector) updateProjQuick(data.projector);
    if (!state.preset && data.preset) state.preset = data.preset;
    if (data.presets) renderPresets(data.presets);
    if (data.volume != null) setVolumeUi(data.volume);
    return data;
  } catch (err) {
    const status = $("status");
    if (status) status.textContent = `панель: ${err.message || err}`;
    console.error(err);
  } finally {
    state.refreshBusy = false;
  }
}

async function applyGeometry() {
  if (state.applying) return;
  const key = state.geometry.corners.map((p) => `${p.x},${p.y}`).join(";");
  if (key === state.lastGeomKey) return;
  state.applying = true;
  try {
    const data = await api("/api/geometry", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        corners: state.geometry.corners,
        screen_w: state.screen.w,
        screen_h: state.screen.h,
      }),
    });
    if (data.geometry) state.geometry.corners = normalizeCorners(data.geometry);
    state.lastGeomKey = key;
    state.localEdit = Date.now() + 800;
    writeInputs();
    layoutWindow();
    setStatus(data);
    if (data.error) throw new Error(data.error);
  } catch (err) {
    const status = $("status");
    if (status) status.textContent = `геометрия: ${err.message || err}`;
  } finally {
    state.applying = false;
  }
}

function maybeLive() {
  layoutWindow();
  applyGeometry();
}

function pointerToScreen(ev) {
  const svg = $("quad");
  if (!svg || !svg.createSVGPoint || !svg.getScreenCTM) {
    return { x: 0, y: 0 };
  }
  const pt = svg.createSVGPoint();
  pt.x = ev.clientX;
  pt.y = ev.clientY;
  const ctm = svg.getScreenCTM();
  if (!ctm) return { x: 0, y: 0 };
  const loc = pt.matrixTransform(ctm.inverse());
  return {
    x: Math.max(0, Math.min(state.screen.w, Math.round(loc.x))),
    y: Math.max(0, Math.min(state.screen.h, Math.round(loc.y))),
  };
}

function bindDrag() {
  const svg = $("quad");
  let mode = null;
  let start = null;

  const onMove = (ev) => {
    if (!mode || !start) return;
    const now = pointerToScreen(ev);
    const dx = now.x - start.px;
    const dy = now.y - start.py;
    if (mode === "move") {
      const shifted = start.corners.map((p) => ({ x: p.x + dx, y: p.y + dy }));
      if (cornersOnScreen(shifted)) {
        state.geometry.corners = roundCorners(shifted);
      } else if (freeCornersOn()) {
        state.geometry.corners = start.corners.map((p) => ({
          x: Math.max(0, Math.min(state.screen.w, p.x + dx)),
          y: Math.max(0, Math.min(state.screen.h, p.y + dy)),
        }));
      }
    } else if (String(mode).startsWith("edge:")) {
      const name = mode.slice(5);
      if (freeCornersOn()) {
        const [a, b] = EDGE_CORNERS[name];
        state.geometry.corners = start.corners.map((p, idx) => {
          if (idx !== a && idx !== b) return { ...p };
          return {
            x: Math.max(0, Math.min(state.screen.w, p.x + dx)),
            y: Math.max(0, Math.min(state.screen.h, p.y + dy)),
          };
        });
      } else {
        const next = offsetEdgeParallel(start.corners, name, { x: start.px, y: start.py }, now);
        if (next) state.geometry.corners = next;
      }
    } else if (!freeCornersOn()) {
      const next = moveCornerParallel(start.corners, Number(mode), now);
      if (next) state.geometry.corners = next;
    } else {
      const i = Number(mode);
      state.geometry.corners = start.corners.map((p, idx) =>
        idx === i ? { x: now.x, y: now.y } : { ...p }
      );
    }
    writeInputs();
    layoutWindow();
  };

  const onUp = () => {
    if (!mode || !start) {
      mode = null;
      return;
    }
    state.dragging = false;
    const moved = JSON.stringify(state.geometry.corners) !== JSON.stringify(start.corners);
    mode = null;
    if (moved) maybeLive();
    else paintSelection();
  };

  $("quad-poly").addEventListener("pointerdown", (ev) => {
    ev.preventDefault();
    $("stage").focus();
    setPick({ type: "move" });
    state.dragging = true;
    mode = "move";
    const p = pointerToScreen(ev);
    start = { px: p.x, py: p.y, corners: state.geometry.corners.map((c) => ({ ...c })) };
    ev.currentTarget.setPointerCapture(ev.pointerId);
  });

  svg.querySelectorAll("[data-c]").forEach((handle) => {
    handle.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      $("stage").focus();
      setPick({ type: "corner", i: Number(handle.dataset.c) });
      state.dragging = true;
      mode = handle.dataset.c;
      const p = pointerToScreen(ev);
      start = { px: p.x, py: p.y, corners: state.geometry.corners.map((c) => ({ ...c })) };
      handle.setPointerCapture(ev.pointerId);
    });
  });

  svg.querySelectorAll("line.quad-edge, rect.edge-mark").forEach((edge) => {
    edge.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      $("stage").focus();
      setPick({ type: "edge", name: edge.dataset.edge });
      state.dragging = true;
      mode = `edge:${edge.dataset.edge}`;
      const p = pointerToScreen(ev);
      start = { px: p.x, py: p.y, corners: state.geometry.corners.map((c) => ({ ...c })) };
      edge.setPointerCapture(ev.pointerId);
    });
  });

  svg.addEventListener("pointermove", onMove);
  svg.addEventListener("pointerup", onUp);
  svg.addEventListener("pointercancel", onUp);
}

$("play").onclick = async () => {
  if (!state.selected) {
    $("status").textContent = "Выберите файл";
    return;
  }
  $("status").textContent = "запуск на HDMI…";
  readInputs();
  clearTimeout(volTimer);
  const volume = $("volume") ? Number($("volume").value) : state.volume;
  setVolumeUi(volume, true);
  try {
    await applyGeometry();
    const source = state.selectedSource === "test" ? "test" : "usb";
    const data = await api("/api/play", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file: state.selected, source, volume }),
    });
    if (data.volume != null) setVolumeUi(data.volume, true);
    if (data.ok === false) throw new Error(data.error || "не запустилось");
    setStatus(data);
  } catch (err) {
    $("status").textContent = err.message || "ошибка запуска";
  }
};

$("stop").onclick = async () => {
  try {
    const data = await api("/api/stop", { method: "POST" });
    if (data.ok === false) throw new Error(data.error || "стоп не удался");
    setStatus(data);
  } catch (err) {
    $("status").textContent = err.message || "стоп";
  }
};

let volTimer = 0;
function applyVolumeSoon(vol) {
  stopVolumeFade();
  setVolumeUi(vol, true);
  state.volEdit = Date.now() + 800;
  clearTimeout(volTimer);
  volTimer = setTimeout(async () => {
    try {
      const data = await api("/api/volume", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ volume: state.volume }),
      });
      setStatus(data);
      if (data.volume != null) setVolumeUi(data.volume);
    } catch (err) {
      $("status").textContent = err.message || "громкость";
    }
  }, 180);
}
if ($("volume")) {
  $("volume").addEventListener("input", () => applyVolumeSoon($("volume").value));
  $("volume").addEventListener("change", () => applyVolumeSoon($("volume").value));
}

async function askPresetName() {
  const suggested = state.preset || "зал";
  if (window.IptvPrompt) {
    return IptvPrompt.ask({
      title: "Сохранить настройку",
      message: "Имя файла на флешке (геометрия и громкость).",
      label: "Имя",
      value: suggested,
      okLabel: "Сохранить",
    });
  }
  return window.prompt("Имя настройки", suggested);
}

if ($("preset-save")) {
  $("preset-save").onclick = async () => {
    const name = await askPresetName();
    if (name == null || !String(name).trim()) return;
    readInputs();
    clearTimeout(volTimer);
    const volume = $("volume") ? Number($("volume").value) : state.volume;
    setVolumeUi(volume, true);
    try {
      const data = await api("/api/presets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: String(name).trim(),
          corners: state.geometry.corners,
          screen_w: state.screen.w,
          screen_h: state.screen.h,
          volume,
        }),
      });
      if (data.ok === false) throw new Error(data.error || "не сохранено");
      state.preset = data.saved || String(name).trim();
      if (data.geometry) state.geometry.corners = normalizeCorners(data.geometry);
      if (data.volume != null) setVolumeUi(data.volume, true);
      if (data.presets) renderPresets(data.presets);
      writeInputs();
      layoutWindow();
      setStatus(data);
    } catch (err) {
      $("status").textContent = err.message || "не сохранено";
    }
  };
}

if ($("preset-load")) {
  $("preset-load").onclick = async () => {
    if (!state.preset) {
      $("status").textContent = "Выберите настройку";
      return;
    }
    try {
      const data = await api("/api/presets/restore", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: state.preset }),
      });
      if (data.ok === false) throw new Error(data.error || "не восстановлено");
      if (data.geometry) state.geometry.corners = normalizeCorners(data.geometry);
      if (data.volume != null) animateVolumeUi(data.volume, data.volume_fade_ms || 1200);
      if (data.preset) state.preset = data.preset;
      writeInputs();
      layoutWindow();
      renderFiles(data.files || state.files);
      if (data.presets) renderPresets(data.presets);
      setStatus(data);
    } catch (err) {
      $("status").textContent = err.message || "не восстановлено";
    }
  };
}

$("reset").onclick = () => {
  const m = Math.round(Math.min(state.screen.w, state.screen.h) * 0.08);
  state.geometry.corners = cornersFromRect(
    m,
    m,
    state.screen.w - m * 2,
    state.screen.h - m * 2
  );
  writeInputs();
  maybeLive();
};

["c0x", "c0y", "c1x", "c1y", "c2x", "c2y", "c3x", "c3y"].forEach((id) => {
  $(id).addEventListener("focus", () => {
    setPick({ type: "corner", i: Number(id[1]) });
    state.localEdit = Date.now() + 8000;
  });
  $(id).addEventListener("input", () => {
    state.localEdit = Date.now() + 8000;
  });
  $(id).addEventListener("blur", () => {
    state.localEdit = Date.now() + 1500;
  });
  $(id).addEventListener("change", () => {
    const prev = state.geometry.corners.map((c) => ({ ...c }));
    const corner = Number(id[1]);
    readInputs();
    if (!freeCornersOn()) {
      const next = moveCornerParallel(prev, corner, state.geometry.corners[corner]);
      if (next) state.geometry.corners = next;
      else state.geometry.corners = prev;
      writeInputs();
    }
    maybeLive();
  });
});

$("free-corners").addEventListener("change", () => {
  syncModeUi();
  layoutWindow();
});

$("log-clear").onclick = async () => {
  try {
    const data = await api("/api/logs/clear", { method: "POST" });
    $("log").innerHTML = "";
    state.lastLogId = 0;
    appendLog(data.events || []);
  } catch (err) {
    if ($("status")) $("status").textContent = err.message || "журнал";
  }
};

$("file").addEventListener("change", async () => {
  const file = $("file").files[0];
  if (!file) return;
  state.usbBusy = true;
  try {
    const data = await uploadWithProgress("/api/usb/upload", file, "file-note");
    state.selected = data.uploaded || file.name;
    state.selectedSource = "usb";
  } catch (err) {
    $("status").textContent = err.message || "ошибка загрузки";
  }
  $("file").value = "";
  state.usbBusy = false;
  await refresh();
});

if ($("logout")) {
  $("logout").onclick = async () => {
    try {
      await api("/api/logout", { method: "POST" });
    } catch (err) {
      console.error(err);
    }
    location.replace("/login.html");
  };
}

if ($("pw-save")) {
  $("pw-save").onclick = async () => {
    const box = $("sec-status") || $("status");
    try {
      const data = await api("/api/auth/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old: $("pw-old").value, new: $("pw-new").value }),
      });
      const text = data.ok ? "пароль изменён" : (data.error || "ошибка пароля");
      if (box) box.textContent = text;
      if (data.ok) {
        $("pw-old").value = "";
        $("pw-new").value = "";
      }
    } catch (err) {
      if (box) box.textContent = err.message || "ошибка пароля";
    }
  };
}

if ($("desk-port-save")) {
  $("desk-port-save").onclick = async () => {
    const box = $("sec-status") || $("status");
    try {
      const data = await api("/api/access", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ desk_port: Number($("desk-port").value) }),
      });
      if (data.ok) {
        fillDeskPort(data.desk_port);
        if (box) box.textContent = `пульт на порту ${data.desk_port}`;
      } else if (box) {
        box.textContent = data.error || "порт не сохранён";
      }
    } catch (err) {
      if (box) box.textContent = err.message || "ошибка порта пульта";
    }
  };
}

if ($("token-copy")) {
  $("token-copy").onclick = async () => {
    const token = $("api-token").value;
    if (!token) return;
    try {
      await navigator.clipboard.writeText(token);
      if ($("sec-status")) $("sec-status").textContent = "токен скопирован";
    } catch (err) {
      $("api-token").select();
      document.execCommand("copy");
      if ($("sec-status")) $("sec-status").textContent = "токен выделен";
    }
  };
}

if ($("token-rotate")) {
  $("token-rotate").onclick = async () => {
    const ok = window.IptvConfirm
      ? await IptvConfirm.ask("Старый токен сразу перестанет работать. Перевыпустить?", "Сбросить")
      : window.confirm("Старый токен сразу перестанет работать. Перевыпустить?");
    if (!ok) return;
    try {
      const data = await api("/api/auth/token", { method: "POST" });
      if (data.token) {
        $("api-token").value = data.token;
        await loadAuth();
        if ($("sec-status")) $("sec-status").textContent = "токен перевыпущен";
      } else if ($("sec-status")) {
        $("sec-status").textContent = data.error || "не перевыпущен";
      }
    } catch (err) {
      if ($("sec-status")) $("sec-status").textContent = err.message || "ошибка токена";
    }
  };
}

if ($("proj-save")) $("proj-save").onclick = () => saveProjector();
if ($("proj-test-on")) {
  $("proj-test-on").onclick = () => projectorSend($("proj-on-cmd") && $("proj-on-cmd").value, "вкл");
}
if ($("proj-test-off")) {
  $("proj-test-off").onclick = async () => {
    const ok = window.IptvConfirm
      ? await IptvConfirm.ask("Отправить команду выключения на проектор?", "Выключить")
      : window.confirm("Отправить команду выключения на проектор?");
    if (!ok) return;
    projectorSend($("proj-off-cmd") && $("proj-off-cmd").value, "выкл");
  };
}
if ($("proj-test-status")) {
  $("proj-test-status").onclick = () => projectorSend($("proj-status-cmd") && $("proj-status-cmd").value, "статус");
}
if ($("proj-on")) $("proj-on").onclick = () => projectorPower("on", { statusId: "proj-quick-status" });
if ($("proj-off")) {
  $("proj-off").onclick = () => projectorPower("off", { confirmOff: true, statusId: "proj-quick-status" });
}

document.querySelectorAll("#page-tabs .tab").forEach((btn) => {
  btn.addEventListener("click", () => showTab(btn.dataset.tab));
});
window.addEventListener("hashchange", () => showTab((location.hash || "#player").slice(1)));

document.querySelectorAll("#net-adapter .net-tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.disabled) return;
    showAdapter(btn.dataset.value);
  });
});
if (window.IptvSeg) {
  IptvSeg.bind("net-method-seg", { onChange() { syncNetMethod(); } });
} else {
  bindSeg("#net-method-seg", () => syncNetMethod());
}
if ($("net-reload")) $("net-reload").onclick = () => loadNetwork();
bindAutoIp($("net-address"), "ip");
bindAutoIp($("net-gateway"), "ip");
bindAutoIp($("net-dns"), "list");
bindAutoIp($("net-prefix"), "prefix");
if ($("net-save")) {
  $("net-save").onclick = async () => {
    const iface = ifaceForAdapter(state.net || { interfaces: [] });
    const payload = {
      hostname: $("net-hostname").value,
      interface: iface ? iface.name : "",
      method: netMethod(),
    };
    if (payload.method === "static") {
      const address = parseAddressValue($("net-address").value);
      const prefix = parsePrefixValue($("net-prefix").value);
      const gateway = parseAddressValue($("net-gateway").value);
      const dns = parseDnsValue($("net-dns").value);
      markField($("net-address"), address.ok);
      markField($("net-prefix"), prefix.ok);
      markField($("net-gateway"), gateway.ok);
      markField($("net-dns"), dns.ok);
      const first = [address, prefix, gateway, dns].find((item) => !item.ok);
      if (first) {
        $("net-status").textContent = first.error;
        return;
      }
      payload.address = address.address;
      payload.prefix = address.prefix != null ? address.prefix : prefix.value;
      payload.gateway = gateway.address;
      payload.dns = dns.value;
      $("net-address").value = address.address;
      $("net-prefix").value = String(payload.prefix);
      $("net-gateway").value = gateway.address;
      $("net-dns").value = dns.value;
    }
    $("net-status").textContent = "применяю…";
    try {
      const data = await api("/api/network", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (data.ok) {
        fillNetwork(data);
        $("net-status").textContent = data.changed && data.changed.length
          ? `готово: ${data.changed.join(", ")}`
          : "без изменений";
      } else {
        $("net-status").textContent = data.error || "ошибка";
      }
    } catch (err) {
      $("net-status").textContent = err.message || "ошибка";
    }
  };
}

if ($("wifi-on")) {
  $("wifi-on").addEventListener("change", () => {
    const on = $("wifi-on").checked;
    if (!on) clearWifiNets();
    wifiApi({ enabled: on }, on ? "включаю адаптер…" : "выключаю…");
  });
}
if ($("wifi-scan")) {
  $("wifi-scan").onclick = async () => {
    $("wifi-status").textContent = "сканирование…";
    try {
      const data = await api("/api/network/wifi");
      if (data.ok) {
        fillNetwork(data);
        renderWifiNets(data.networks || []);
        $("wifi-status").textContent = `найдено ${(data.networks || []).length}`;
      } else {
        $("wifi-status").textContent = data.error || "ошибка сканирования";
      }
    } catch (err) {
      $("wifi-status").textContent = err.message || "ошибка сканирования";
    }
  };
}
if ($("wifi-ssid")) {
  $("wifi-ssid").addEventListener("input", () => {
    $("wifi-ssid").dataset.security = "";
  });
}
if ($("wifi-connect")) {
  $("wifi-connect").onclick = () => wifiApi(
    {
      ssid: $("wifi-ssid").value,
      password: $("wifi-password").value,
      security: ($("wifi-ssid") && $("wifi-ssid").dataset.security) || "",
    },
    "подключаюсь…"
  );
}
if ($("wifi-disconnect")) {
  $("wifi-disconnect").onclick = () => wifiApi({ disconnect: true }, "отключаюсь…");
}

function isTypingTarget(el) {
  if (!el) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || el.isContentEditable;
}

function arrowDelta(ev) {
  const step = ev.shiftKey ? 10 : 1;
  if (ev.key === "ArrowLeft") return { x: -step, y: 0 };
  if (ev.key === "ArrowRight") return { x: step, y: 0 };
  if (ev.key === "ArrowUp") return { x: 0, y: -step };
  if (ev.key === "ArrowDown") return { x: 0, y: step };
  return null;
}

function cyclePick(back) {
  const cur = pickKey(state.pick);
  let idx = PICK_CYCLE.findIndex((item) => pickKey(item) === cur);
  if (idx < 0) idx = back ? 0 : -1;
  idx = (idx + (back ? -1 : 1) + PICK_CYCLE.length) % PICK_CYCLE.length;
  setPick({ ...PICK_CYCLE[idx] });
}

let nudgeApplyTimer = null;
function scheduleNudgeApply() {
  writeInputs();
  layoutWindow();
  state.localEdit = Date.now() + 1500;
  clearTimeout(nudgeApplyTimer);
  nudgeApplyTimer = setTimeout(() => applyGeometry(), 80);
}

window.addEventListener("keydown", (ev) => {
  if (isTypingTarget(ev.target)) return;
  if (ev.key === "Escape") {
    setPick(null);
    return;
  }
  if (ev.key === "Tab" && document.activeElement === $("stage")) {
    ev.preventDefault();
    cyclePick(ev.shiftKey);
    return;
  }
  const delta = arrowDelta(ev);
  if (!delta) return;
  ev.preventDefault();
  if (!state.pick) setPick({ type: "move" });
  nudgeBy(delta.x, delta.y);
  scheduleNudgeApply();
});

try {
  bindDrag();
  showTab((location.hash || "#player").slice(1));
  refresh();
  refreshLogs();
  loadAuth();
  startHostStats();
  setInterval(refresh, 4000);
  setInterval(refreshLogs, 2000);
  window.addEventListener("resize", layoutWindow);
} catch (err) {
  const status = document.getElementById("status");
  if (status) status.textContent = `ошибка скрипта: ${err.message || err}`;
  console.error(err);
}
