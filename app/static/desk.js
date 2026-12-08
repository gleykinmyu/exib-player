const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 8000);
  try {
    const res = await fetch(path, { credentials: "same-origin", signal: ctrl.signal, ...options });
    const text = await res.text();
    let data = {};
    try {
      data = JSON.parse(text);
    } catch (err) {
      throw new Error(`Ответ не JSON (${res.status})`);
    }
    return data;
  } catch (err) {
    if (err && err.name === "AbortError") throw new Error("нет ответа от плеера");
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function setTone(wrap, tone) {
  if (!wrap) return;
  wrap.classList.remove("is-on", "is-off", "is-warn");
  if (tone) wrap.classList.add(tone);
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

function applyUsbHead(usb) {
  const el = $("nav-stat-usb");
  const wrap = el && el.closest(".site-stat--usb");
  if (!el) return;
  const mounted = !!(usb && usb.mounted);
  const present = !!(usb && (usb.present || usb.connected));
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
  setTone(wrap, tone);
}

function applyProjHead(data) {
  const el = $("nav-stat-proj");
  const wrap = el && el.closest(".site-stat--proj");
  if (!el) return;
  const connected = !!(data && data.connected);
  const st = (data && data.state) || {};
  const code = String(st.code || st.text || "").toUpperCase();
  const label = st.label || st.text || "";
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
  setTone(wrap, tone);
}

function setBadge(id, on, okText, offText) {
  const el = $(id);
  if (!el) return;
  el.textContent = on ? okText : offText;
  el.classList.toggle("on", on);
  el.classList.toggle("off", !on);
  el.classList.remove("muted", "warn");
}

function fill(data) {
  const screen = (data && data.screen) || {};
  const hdmi = $("hdmi");
  if (hdmi) {
    hdmi.textContent = screen.connected
      ? `HDMI ${screen.w}×${screen.h}`
      : `HDMI нет · ${screen.w || "—"}×${screen.h || "—"}`;
    hdmi.className = `badge ${screen.connected ? "on" : "off"}`;
  }

  const playing = !!(data && data.playing);
  const current = (data && data.current) || "";
  const source = (data && data.source) || "";
  setBadge("play-badge", playing, "играет", "стоп");
  if ($("now-file")) {
    if (current) {
      const src = source === "usb" ? " · USB" : source === "test" ? " · тест" : "";
      $("now-file").textContent = current + src;
    } else {
      $("now-file").textContent = "ролик не выбран — задайте в админке";
    }
  }
  if ($("play")) $("play").disabled = !current;

  const proj = (data && data.projector) || {};
  const connected = !!proj.connected;
  const st = proj.state || {};
  const stateText = st.label || st.text || "";
  setBadge("proj-badge", connected, stateText || `RS232 · ${proj.baud || 9600}`, "нет RS232");
  const reqEl = document.querySelector("#proj-now [data-proj='req']");
  const repEl = document.querySelector("#proj-now [data-proj='rep']");
  if (reqEl && repEl) {
    if (!connected && !st.request) {
      reqEl.textContent = "—";
      repEl.textContent = st.error || "переходник не найден";
    } else {
      const code = st.code || st.text || "";
      const label = st.label || "";
      let reply = "—";
      if (st.error) {
        reply = st.text ? `${st.text} · ${st.error}` : st.error;
      } else if (code && label && label !== code) reply = `${code} (${label})`;
      else if (label) reply = label;
      else if (code) reply = code;
      else if (st.hex) reply = st.hex;
      reqEl.textContent = st.request || "—";
      repEl.textContent = reply;
    }
  }
  if ($("proj-on")) {
    $("proj-on").disabled = !connected || !proj.has_on;
    $("proj-on").title = !connected
      ? "подключите USB-RS232"
      : proj.has_on
        ? ""
        : "задайте команду в админке";
  }
  if ($("proj-off")) {
    $("proj-off").disabled = !connected || !proj.has_off;
    $("proj-off").title = !connected
      ? "подключите USB-RS232"
      : proj.has_off
        ? ""
        : "задайте команду в админке";
  }
  applyProjHead(proj);
  applyUsbHead((data && data.usb) || {});
  applyHostStats((data && data.stats) || {});

  const bits = [playing ? "играет" : "стоп"];
  if (current) bits.push(current);
  if (data && data.error) bits.push(data.error);
  $("status").textContent = bits.join(" · ");
}

let refreshBusy = false;

async function refresh() {
  if (refreshBusy) return;
  refreshBusy = true;
  try {
    const data = await api("/api/desk");
    if (!data || data.ok === false) throw new Error((data && data.error) || "нет данных");
    fill(data);
    return data;
  } catch (err) {
    $("status").textContent = err.message || "ошибка пульта";
  } finally {
    refreshBusy = false;
  }
}

async function post(path, body) {
  $("status").textContent = "отправка…";
  const data = await api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  if (data && data.ok === false) {
    $("status").textContent = data.error || "ошибка";
    if (data.playing != null || data.projector) fill(data);
    return data;
  }
  fill(data);
  return data;
}

$("play").onclick = () => post("/api/play", {});
$("stop").onclick = () => post("/api/stop", {});
$("proj-on").onclick = () => post("/api/projector/power", { action: "on" });
$("proj-off").onclick = async () => {
  const ok = window.IptvConfirm
    ? await IptvConfirm.ask("Выключить проектор?", "Выключить")
    : window.confirm("Выключить проектор?");
  if (!ok) return;
  post("/api/projector/power", { action: "off" });
};

refresh();
startHostStats();
setInterval(refresh, 3000);
