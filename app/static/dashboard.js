/* Data center dashboard: loads /monitor/api/overview every 10 seconds and redraws the page.
 * All text from the API is inserted with textContent, never with innerHTML. */
(() => {
  "use strict";
  const REFRESH_MS = 10_000;
  const SVG_NS = "http://www.w3.org/2000/svg";
  const $ = (id) => document.getElementById(id);
  let last = null;

  // ------------------------------------------------------------------ small helpers
  function h(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else node.setAttribute(k, v);
    }
    for (const c of children.flat()) {
      if (c == null || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }
  function s(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  }
  const pad = (n) => String(n).padStart(2, "0");
  const fmtNum = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));
  // Local time as "YYYY-MM-DD HH:MM:SS" (clear in every country)
  function fmtAbs(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
  const fmtClock = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  function fmtRel(iso) {
    if (!iso) return "—";
    const sec = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
    const a = Math.abs(sec);
    if (a < 5) return "just now";
    let text;
    if (a < 60) text = `${a} s`;
    else if (a < 3600) text = `${Math.round(a / 60)} min`;
    else if (a < 86400) text = `${Math.round(a / 3600)} h`;
    else { const d = Math.round(a / 86400); text = `${d} day${d > 1 ? "s" : ""}`; }
    return sec >= 0 ? `${text} ago` : `in ${text}`;
  }
  const timeCell = (iso) => h("td", { title: fmtAbs(iso), class: "num" }, fmtRel(iso));
  function fmtBytes(b) {
    if (b == null) return "—";
    const u = ["B", "KB", "MB", "GB"]; let i = 0;
    while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
    return `${b.toFixed(i ? 1 : 0)} ${u[i]}`;
  }
  function fmtDuration(sec) {
    if (sec < 60) return `${sec} s`;
    if (sec < 3600) return `${Math.floor(sec / 60)} min`;
    if (sec < 86400) return `${Math.floor(sec / 3600)} h ${Math.floor((sec % 3600) / 60)} min`;
    return `${Math.floor(sec / 86400)} d ${Math.floor((sec % 86400) / 3600)} h`;
  }
  const fmtDays = (d) => (d > 0 ? `${d} days` : "forever");

  // State -> (tone, icon, label). Color only helps; the icon and the label carry the meaning.
  const STATES = {
    ok: ["good", "✓", "OK"], online: ["good", "✓", "Online"],
    degraded: ["warning", "!", "Some problems"], stale: ["warning", "!", "Data is old"], offline: ["warning", "!", "Offline"],
    down: ["critical", "✕", "All failing"], error: ["critical", "✕", "Failed"],
    pending: ["neutral", "…", "Waiting for first poll"], push_only: ["neutral", "↓", "Push only"],
    disabled: ["neutral", "–", "Turned off"], never: ["neutral", "–", "Never sent data"],
    fresh: ["good", "✓", "New data"], unchanged: ["neutral", "=", "No new data"], failed: ["critical", "✕", "Failed"],
  };
  function pill(state, labelOverride) {
    const [tone, icon, label] = STATES[state] || ["neutral", "?", state];
    return h("span", { class: `pill pill-${tone}` }, h("span", { class: "pill-icon", "aria-hidden": "true" }, icon),
      h("span", {}, labelOverride || label));
  }
  function table(el, headers, rows, emptyText) {
    el.replaceChildren();
    el.append(h("thead", {}, h("tr", {}, headers.map((x) =>
      typeof x === "string" ? h("th", {}, x) : h("th", { class: x.cls }, x.text)))));
    const body = h("tbody");
    if (!rows.length) body.append(h("tr", {}, h("td", { colspan: headers.length, class: "empty" }, emptyText)));
    else rows.forEach((r) => body.append(r));
    el.append(body);
  }

  // ------------------------------------------------------------------ page sections
  function renderHeader(d) {
    const overall = $("overall");
    const label = { ok: "All systems OK", degraded: "Some sources have problems", down: "All sources are failing" }[d.status];
    overall.replaceWith(Object.assign(pill(d.status, label), { id: "overall" }));
    $("updated").textContent = `Updated ${fmtClock(new Date())}`;
    $("footer").textContent = `Data Center v${d.version} · running for ${fmtDuration(d.uptime_seconds)} · this page refreshes every ${REFRESH_MS / 1000} s`;

    const bad = d.sources.filter((x) => x.state === "error" || x.state === "stale");
    const banner = $("banner");
    if (bad.length) {
      banner.hidden = false;
      banner.replaceChildren(h("strong", {}, `${bad.length} source(s) with problems: `),
        bad.map((x) => `${x.name} (${STATES[x.state][2]}${x.last_error ? ": " + x.last_error : ""})`).join("; "));
    } else banner.hidden = true;
  }

  function renderTiles(d) {
    const db = d.database;
    const online = d.devices.filter((x) => x.status === "online").length;
    const tiles = [
      ["Measurements", fmtNum(db.tables.reading), `+${fmtNum(db.ingested_24h)} in the last 24 h`],
      ["Devices online", `${online} / ${d.devices.length}`, `Offline after ${d.config.device_offline_after_minutes} min without data`],
      ["Newest measurement", fmtRel(db.last_ts), fmtAbs(db.last_ts)],
      ["Last stored", fmtRel(db.last_ingested_at), fmtAbs(db.last_ingested_at)],
      ["Database size", fmtBytes(db.size_bytes), `${db.engine} · schema v${db.schema_version}`],
    ];
    $("tiles").replaceChildren(...tiles.map(([label, value, sub]) =>
      h("div", { class: "tile" }, h("div", { class: "label" }, label), h("div", { class: "value" }, value),
        h("div", { class: "sub" }, sub))));
  }

  function renderSources(d) {
    const rows = d.sources.map((x) => {
      const rate = x.fetches_24h ? `${(((x.fetches_24h - x.failures_24h) / x.fetches_24h) * 100).toFixed(1)}%` : "—";
      return h("tr", {},
        h("td", {}, h("div", {}, x.name), h("div", { class: "muted small mono" }, `${x.id} · ${x.parser}`),
          x.url ? h("div", { class: "small" }, h("a", { href: `/monitor/api/raw/${encodeURIComponent(x.id)}/latest`,
            target: "_blank", rel: "noopener" }, "View last raw data")) : null),
        h("td", {}, pill(x.state)),
        timeCell(x.last_success_at),
        h("td", { class: "r num" }, fmtNum(x.consecutive_failures)),
        h("td", { class: "r num", title: `${x.fetches_24h} polls, ${x.failures_24h} failed` }, rate),
        h("td", { class: "r num" }, x.avg_duration_ms_24h == null ? "—" : `${x.avg_duration_ms_24h} ms`),
        h("td", { class: "num" }, x.polling ? `every ${x.interval_seconds} s` : "—",
          x.next_poll_at ? h("div", { class: "muted small" }, `next ${fmtRel(x.next_poll_at)}`) : null),
        h("td", {}, x.last_error ? h("div", { class: "err", title: fmtAbs(x.last_error_at) },
          `${fmtRel(x.last_error_at)}: ${x.last_error}`) : h("span", { class: "muted" }, "—")));
    });
    table($("sources"), ["Source", "Status", "Last success", { text: "Failures in a row", cls: "r" },
      { text: "24 h success", cls: "r" }, { text: "Avg. time", cls: "r" }, "Polling", "Last error"], rows,
      "No sources in config.yaml yet");
  }

  function renderDevices(d) {
    $("device-note").textContent = `${d.devices.length} device(s)`;
    const rows = d.devices.map((x) => h("tr", {},
      h("td", {}, h("div", {}, x.name || x.device_id), h("div", { class: "muted small mono" }, x.device_id)),
      h("td", {}, [x.team, x.location].filter(Boolean).join(" · ") || h("span", { class: "muted" }, "—")),
      h("td", {}, pill(x.status)),
      timeCell(x.last_message_at),
      h("td", { class: "r num" }, fmtNum(x.readings)),
      h("td", {}, x.latest.length ? h("div", { class: "chips" }, x.latest.map((m) =>
        h("span", { class: "chip", title: `${m.metric} · ${fmtAbs(m.ts)}` }, h("span", { class: "muted" }, m.label),
          h("b", {}, typeof m.value === "number" ? fmtNum(m.value) : String(m.value)), m.unit ? ` ${m.unit}` : ""))) :
        h("span", { class: "muted" }, "No data yet"))));
    table($("devices"), ["Device", "Team / location", "Status", "Last data", { text: "Measurements", cls: "r" },
      "Newest values"], rows, "No data from any device yet");
  }

  function renderUnmapped(d) {
    $("unmapped-card").hidden = !d.unmapped_fields.length;
    table($("unmapped"), ["Upstream field", "Stored as", { text: "Rows", cls: "r" }, "Last measurement"],
      d.unmapped_fields.map((u) =>
        h("tr", {}, h("td", { class: "mono" }, u.upstream_field), h("td", { class: "mono" }, u.metric),
          h("td", { class: "r num" }, fmtNum(u.readings)), timeCell(u.last_ts))), "");
  }

  function kv(el, pairs) {
    el.replaceChildren(...pairs.map(([k, v]) => h("tr", {}, h("th", {}, k), h("td", {}, v))));
  }
  function renderDatabase(d) {
    const db = d.database, t = db.tables;
    kv($("database"), [
      ["Engine", db.engine], ["File size", fmtBytes(db.size_bytes)], ["Schema version", `v${db.schema_version}`],
      ["Measurements (reading)", fmtNum(t.reading)], ["Devices (device)", fmtNum(t.device)],
      ["Raw upstream data (raw_payload)", fmtNum(t.raw_payload)], ["Poll log (fetch_log)", fmtNum(t.fetch_log)],
      ["Oldest measurement", fmtAbs(db.first_ts)], ["Newest measurement", fmtAbs(db.last_ts)],
    ]);
    const c = d.config, r = c.retention;
    kv($("config"), [
      ["Data API key", c.api_key_required ? "Required" : "Not required (anyone can read)"],
      ["Push intake", c.push_ingest_enabled ? "On" : "Off"],
      ["Device offline after", `${c.device_offline_after_minutes} min`],
      ["Keep measurements", fmtDays(r.readings_days)], ["Keep raw upstream data", fmtDays(r.raw_payload_days)],
      ["Keep poll log", fmtDays(r.fetch_log_days)], ["Version", `v${d.version}`],
    ]);
  }

  function renderFetches(d) {
    const mode = { poll: "Poll", push: "Push", reparse: "Re-parse", generate: "Generated" };
    const rows = d.recent_fetches.map((f) => {
      const state = !f.ok ? "failed" : f.readings_new > 0 ? "fresh" : "unchanged";
      const note = f.error || (f.warnings.length ? `${f.warnings.length} warning(s): ${f.warnings[0]}` : "");
      return h("tr", {}, timeCell(f.started_at), h("td", { class: "mono" }, f.source_id),
        h("td", {}, mode[f.mode] || f.mode), h("td", {}, pill(state)),
        h("td", { class: "r num" }, f.http_status ?? "—"),
        h("td", { class: "r num" }, f.duration_ms == null ? "—" : `${f.duration_ms} ms`),
        h("td", { class: "r num" }, fmtNum(f.readings_new)),
        h("td", {}, note ? h("span", { class: f.error ? "err" : "muted small" }, note) : ""));
    });
    table($("fetches"), ["Time", "Source", "Type", "Result", { text: "HTTP", cls: "r" }, { text: "Time taken", cls: "r" },
      { text: "Added", cls: "r" }, "Notes"], rows, "No polls yet");
  }

  // ------------------------------------------------------------------ bar chart
  function niceStep(raw) {
    if (raw <= 1) return 1;
    const p = 10 ** Math.floor(Math.log10(raw)), n = raw / p;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
  }
  const hourLabel = (iso) => { const d = new Date(iso); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };

  function renderChart(hours) {
    const box = $("chart"), tip = $("tooltip");
    box.replaceChildren();
    const W = Math.max(box.clientWidth, 320), H = box.clientHeight || 220;
    const m = { top: 8, right: 4, bottom: 40, left: 44 };
    const iw = W - m.left - m.right, ih = H - m.top - m.bottom;
    const max = Math.max(0, ...hours.map((x) => x.readings));
    const step = niceStep(max / 4), yMax = Math.max(step, Math.ceil(max / step) * step);
    const y = (v) => m.top + ih - (v / yMax) * ih;
    const svg = s("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}` });

    const axis = s("g", { class: "axis" });
    for (let v = 0; v <= yMax; v += step) {
      axis.append(s("line", { class: v === 0 ? "baseline" : "gridline", x1: m.left, x2: W - m.right, y1: y(v), y2: y(v) }));
      const t = s("text", { x: m.left - 8, y: y(v) + 4, "text-anchor": "end" }); t.textContent = fmtNum(v); axis.append(t);
    }
    svg.append(axis);

    const slot = iw / hours.length, gap = 2, bw = Math.max(1, slot - gap);
    const labelEvery = W < 560 ? 6 : 3;
    hours.forEach((d, i) => {
      const x0 = m.left + i * slot, bx = x0 + gap / 2, top = y(d.readings), hgt = m.top + ih - top;
      const label = `Hour starting ${hourLabel(d.hour)}: ${d.readings} measurements stored, ${d.fetches} polls, ${d.failures} failed`;
      const hit = s("rect", { class: "hit", x: x0, y: m.top, width: slot, height: ih, tabindex: 0, "aria-label": label });
      svg.append(hit);
      // Bar: 4px round top, flat bottom on the baseline
      const bar = s("path", { class: "bar" });
      if (hgt > 0.5) {
        const r = Math.min(4, bw / 2, hgt);
        bar.setAttribute("d", `M${bx},${top + hgt}V${top + r}A${r},${r} 0 0 1 ${bx + r},${top}H${bx + bw - r}` +
          `A${r},${r} 0 0 1 ${bx + bw},${top + r}V${top + hgt}Z`);
      }
      svg.append(bar);
      if (d.failures > 0) {
        const cx = x0 + slot / 2, cy = m.top + ih + 9;
        svg.append(s("circle", { class: "fail-mark", cx, cy, r: 6 }));
        const t = s("text", { class: "fail-mark-text", x: cx, y: cy + 3, "text-anchor": "middle" }); t.textContent = "!";
        svg.append(t);
      }
      if (i % labelEvery === 0) {
        const t = s("text", { x: x0 + slot / 2, y: m.top + ih + 30, "text-anchor": "middle" });
        t.textContent = hourLabel(d.hour);
        axis.append(t);
      }
      const show = () => {
        tip.replaceChildren(
          h("div", {}, h("span", { class: "tt-key" }), h("span", { class: "tt-value" }, `${fmtNum(d.readings)} stored`)),
          h("div", { class: "muted" }, `${hourLabel(d.hour)} – ${hourLabel(new Date(new Date(d.hour).getTime() + 3600e3).toISOString())}`),
          h("div", { class: "muted" }, `${d.fetches} polls · ${d.failures} failed`));
        tip.hidden = false;
        const card = box.parentElement.getBoundingClientRect(), r = hit.getBoundingClientRect();
        const left = Math.min(r.left - card.left + slot / 2 + 8, card.width - tip.offsetWidth - 8);
        tip.style.left = `${Math.max(8, left)}px`;
        tip.style.top = `${Math.max(8, top + box.offsetTop - tip.offsetHeight - 8)}px`;
      };
      const hide = () => { tip.hidden = true; };
      hit.addEventListener("pointerenter", show); hit.addEventListener("focus", show);
      hit.addEventListener("pointerleave", hide); hit.addEventListener("blur", hide);
    });
    box.append(svg);

    const total = hours.reduce((a, x) => a + x.readings, 0), fails = hours.reduce((a, x) => a + x.failures, 0);
    $("chart-note").textContent = total ? `Total ${fmtNum(total)}` + (fails ? ` · hours marked ! had failed polls (${fails} in total)` : "")
      : "No new measurements in the last 24 hours";

    table($("hourly-table"), ["Hour", { text: "Stored", cls: "r" }, { text: "Polls", cls: "r" }, { text: "Failed", cls: "r" }],
      hours.slice().reverse().map((x) => h("tr", {}, h("td", { class: "num" }, fmtAbs(x.hour)),
        h("td", { class: "r num" }, fmtNum(x.readings)), h("td", { class: "r num" }, fmtNum(x.fetches)),
        h("td", { class: "r num" }, fmtNum(x.failures)))), "");
  }

  // ------------------------------------------------------------------ main loop
  function render(d) {
    renderHeader(d); renderTiles(d); renderSources(d); renderChart(d.hourly);
    renderDevices(d); renderUnmapped(d); renderDatabase(d); renderFetches(d);
  }

  async function refresh() {
    try {
      const res = await fetch("/monitor/api/overview", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      last = await res.json();
      render(last);
    } catch (err) {
      const banner = $("banner");
      banner.hidden = false;
      banner.replaceChildren(h("strong", {}, "Cannot reach the data center service: "), String(err.message || err),
        last ? " (the page shows older data)" : "");
    }
  }

  let resizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => last && renderChart(last.hourly), 150);
  });
  refresh();
  setInterval(refresh, REFRESH_MS);
})();
