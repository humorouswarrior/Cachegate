"use strict";

const $ = (s) => document.querySelector(s);
const state = { key: sessionStorage.getItem("cg_key") || "", role: null, timer: null };

// ---------- theme ----------
const savedTheme = localStorage.getItem("cg_theme");
if (savedTheme) document.documentElement.dataset.theme = savedTheme;
$("#theme").onclick = () => {
  const cur = document.documentElement.dataset.theme ||
    (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("cg_theme", next);
  refresh();
};

// ---------- formatting ----------
const fmtInt = (n) => Number(n).toLocaleString();
const fmtUsd = (n) => {
  n = Number(n);
  if (n === 0) return "$0";
  if (Math.abs(n) < 0.0001) return "<$0.0001";
  if (Math.abs(n) < 0.01) return "$" + n.toFixed(4);
  return "$" + n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
};
const fmtPct = (x) => (x * 100).toFixed(1) + "%";
const fmtMs = (n) => (n >= 1000 ? (n / 1000).toFixed(2) + " s" : Math.round(n) + " ms");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---------- API ----------
async function api(path, opts = {}) {
  const headers = { "content-type": "application/json", ...(opts.headers || {}) };
  if (state.role === "admin" || opts.admin) headers["X-Admin-Key"] = state.key;
  else headers["Authorization"] = "Bearer " + state.key;
  const res = await fetch(path, { ...opts, headers });
  if (res.status === 204) return null;
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(body?.error?.message || res.statusText), { status: res.status, res });
  return body;
}

// ---------- login ----------
async function login(key) {
  state.key = key.trim();
  state.role = state.key.startsWith("cg_") ? "tenant" : "admin";
  try {
    if (state.role === "admin") await api("/admin/usage?days=1");
    else await api("/v1/usage?days=1");
  } catch (e) {
    state.role = null;
    $("#login-error").textContent = e.status === 401 ? "That key was not accepted." : e.message;
    return;
  }
  sessionStorage.setItem("cg_key", state.key);
  $("#login").classList.add("hidden");
  $("#app").classList.remove("hidden");
  $("#logout").classList.remove("hidden");
  $("#playground").classList.toggle("hidden", state.role !== "tenant");
  $("#quota-card").classList.toggle("hidden", state.role !== "tenant");
  $("#tenants-card").classList.toggle("hidden", state.role !== "admin");
  if (state.role === "tenant") await loadModels();
  await refresh();
  clearInterval(state.timer);
  state.timer = setInterval(refresh, 5000);
}
$("#login-form").onsubmit = (e) => { e.preventDefault(); login($("#key").value); };

// ---------- public demo: a visitor's own short-lived key ----------
fetch("/api/config").then((r) => r.json()).then((cfg) => {
  if (cfg.demo_signup) $("#demo-signup").classList.remove("hidden");
}).catch(() => {});
$("#demo-btn").onclick = async () => {
  $("#demo-btn").disabled = true;
  try {
    const res = await fetch("/demo/key", { method: "POST" });
    const body = await res.json();
    if (!res.ok) throw new Error(body?.error?.message || res.statusText);
    $("#demo-key").innerHTML =
      `<p>Your key (valid ${esc(body.expires_in_hours)} hours; ${esc(body.rpm)} requests/minute, ` +
      `${fmtInt(body.daily_token_limit)} tokens/day). Keep it to use the API too:</p>` +
      `<code>${esc(body.api_key)}</code>` +
      `<p class="muted">Models: ${body.models.map(esc).join(", ")}. Ask the same question twice, ` +
      `then reworded, in the playground below and watch the cache.</p>`;
    $("#demo-key").classList.remove("hidden");
    await login(body.api_key);
    $("#login").classList.remove("hidden");
    $("#login-form").classList.add("hidden");
    $("#demo-btn").classList.add("hidden");
    $("#login h1").textContent = "Your demo key";
    document.querySelectorAll("#login > p.muted, #demo-signup > p.muted").forEach((el) => el.classList.add("hidden"));
  } catch (e) {
    $("#login-error").textContent = e.message;
    $("#demo-btn").disabled = false;
  }
};
$("#logout").onclick = () => { sessionStorage.removeItem("cg_key"); location.reload(); };
$("#range").onchange = () => refresh();

// ---------- refresh ----------
async function refresh() {
  if (!state.role) return;
  const days = $("#range").value;
  try {
    if (state.role === "admin") {
      const [u, ev, tenants] = await Promise.all([
        api(`/admin/usage?days=${days}`), api("/admin/events?limit=15"), api("/admin/tenants"),
      ]);
      $("#whoami").textContent = `Admin · ${u.tenants} tenants · ${fmtInt(u.cache_entries)} cached responses`;
      renderKpis(u.totals, null);
      renderCharts(u.daily);
      renderEvents(ev.data, true);
      renderTenants(tenants.data);
    } else {
      const [u, ev] = await Promise.all([api(`/v1/usage?days=${days}`), api("/v1/usage/events?limit=15")]);
      $("#whoami").textContent = `${u.tenant.name} (${u.tenant.id})`;
      renderKpis(u.totals, u.quota);
      renderCharts(u.daily);
      renderEvents(ev.data, false);
      renderQuota(u.quota);
    }
  } catch (e) {
    if (e.status === 401) { sessionStorage.removeItem("cg_key"); location.reload(); }
    console.error(e);
  }
}

// ---------- KPI tiles ----------
function renderKpis(t, quota) {
  const hits = t.cache_hits_exact + t.cache_hits_semantic;
  const gross = t.cost_usd + t.saved_usd;
  const tiles = [
    ["Requests", fmtInt(t.requests), `${fmtInt(t.rate_limited)} rate-limited · ${fmtInt(t.errors)} errors`],
    ["Cache hit rate", fmtPct(t.cache_hit_rate), `${fmtInt(t.cache_hits_exact)} exact · ${fmtInt(t.cache_hits_semantic)} semantic`],
    ["Spend", fmtUsd(t.cost_usd), `${fmtInt(t.prompt_tokens + t.completion_tokens)} tokens upstream`],
    ["Saved by cache", fmtUsd(t.saved_usd), gross > 0 ? `${fmtPct(t.saved_usd / gross)} of gross cost` : "no traffic yet"],
    ["Avg latency", fmtMs(t.avg_latency_ms), `${fmtMs(t.latency_saved_ms)} saved by ${fmtInt(hits)} hits`],
  ];
  $("#kpis").innerHTML = tiles.map(([l, v, s]) =>
    `<div class="kpi"><div class="label">${l}</div><div class="value">${v}</div><div class="sub">${s}</div></div>`).join("");
}

// ---------- charts ----------
const css = (v) => getComputedStyle($(".viz-root")).getPropertyValue(v).trim();
const REQ_SERIES = [
  { key: "upstream", label: "Upstream (miss)", color: "--series-1" },
  { key: "cache_hits_exact", label: "Exact hit", color: "--series-2" },
  { key: "cache_hits_semantic", label: "Semantic hit", color: "--series-3" },
];
const COST_SERIES = [
  { key: "cost_usd", label: "Spend", color: "--series-1", fmt: fmtUsd },
  { key: "saved_usd", label: "Saved", color: "--series-2", fmt: fmtUsd },
];

function legend(el, series) {
  el.innerHTML = series.map((s) => `<span><i style="background:var(${s.color})"></i>${s.label}</span>`).join("");
}

// Round tick step (1, 2 or 5 x 10^n) giving about four gridlines; the axis max is a whole number of steps.
function niceScale(v) {
  if (v <= 0) return { max: 1, step: 0.25 };
  const raw = v / 4, p = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 5, 10].map((m) => m * p).find((s) => s >= raw);
  return { max: Math.ceil(v / step) * step, step };
}

// A bar whose top corners are rounded (4px) and whose bottom sits square on the baseline.
function topRounded(x, y, w, h, r) {
  r = Math.min(r, w / 2, h);
  if (h <= 0) return "";
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

function barChart(el, rows, series, { stacked, fmt }) {
  const W = el.clientWidth || 520, H = 220, m = { t: 10, r: 8, b: 24, l: 52 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  const totals = rows.map((r) => stacked ? series.reduce((a, s) => a + r[s.key], 0) : Math.max(...series.map((s) => r[s.key])));
  const { max, step } = niceScale(Math.max(...totals, 0));
  const y = (v) => m.t + ih - (v / max) * ih;
  const band = iw / rows.length;
  const barW = Math.min(36, band * 0.6);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${series.map((s) => s.label).join(", ")} per day">`;
  for (let i = 0; i * step <= max + step / 1e6; i++) {
    const v = i * step, yy = y(v);
    svg += `<line class="gridline" x1="${m.l}" x2="${W - m.r}" y1="${yy}" y2="${yy}"/>`;
    svg += `<text x="${m.l - 6}" y="${yy + 4}" text-anchor="end">${fmt(v)}</text>`;
  }
  const labelEvery = Math.ceil(rows.length / 10);
  rows.forEach((r, i) => {
    const cx = m.l + band * i + band / 2;
    if (stacked) {
      let acc = 0;
      const visible = series.filter((s) => r[s.key] > 0);
      visible.forEach((s, j) => {
        const v = r[s.key];
        const y0 = y(acc), y1 = y(acc + v);
        const h = Math.max(0, y0 - y1 - (j > 0 ? 2 : 0)); // 2px surface gap above the segment below
        const top = j === visible.length - 1;
        const yTop = y1, x = cx - barW / 2;
        svg += top
          ? `<path d="${topRounded(x, yTop, barW, h, 4)}" fill="var(${s.color})"/>`
          : `<rect x="${x}" y="${yTop}" width="${barW}" height="${h}" fill="var(${s.color})"/>`;
        acc += v;
      });
    } else {
      const w = (barW - 2) / series.length;
      series.forEach((s, j) => {
        const v = r[s.key], yy = y(v), x = cx - barW / 2 + j * (w + 2);
        svg += `<path d="${topRounded(x, yy, w, m.t + ih - yy, 4)}" fill="var(${s.color})"/>`;
      });
    }
    if (i % labelEvery === 0) svg += `<text x="${cx}" y="${H - 6}" text-anchor="middle">${r.day.slice(5)}</text>`;
    svg += `<rect class="hit" data-i="${i}" x="${m.l + band * i}" y="${m.t}" width="${band}" height="${ih}"/>`;
  });
  svg += `<line class="baseline" x1="${m.l}" x2="${W - m.r}" y1="${m.t + ih}" y2="${m.t + ih}"/></svg>`;
  el.innerHTML = svg;
  const tip = $("#tooltip");
  el.querySelectorAll(".hit").forEach((h) => {
    h.onmousemove = (ev) => {
      const r = rows[+h.dataset.i];
      tip.innerHTML = `<strong>${r.day}</strong>` + series.map((s) =>
        `<div class="t-row"><span><i style="background:var(${s.color})"></i>${s.label}</span><span>${(s.fmt || fmt)(r[s.key])}</span></div>`).join("");
      tip.classList.remove("hidden");
      tip.style.left = Math.min(ev.clientX + 14, innerWidth - 200) + "px";
      tip.style.top = ev.clientY + 14 + "px";
    };
    h.onmouseleave = () => tip.classList.add("hidden");
  });
}

function renderCharts(daily) {
  const rows = daily.map((d) => ({ ...d, upstream: Math.max(0, d.requests - d.cache_hits_exact - d.cache_hits_semantic) }));
  legend($("#legend-req"), REQ_SERIES);
  legend($("#legend-cost"), COST_SERIES);
  barChart($("#chart-req"), rows, REQ_SERIES, { stacked: true, fmt: (v) => fmtInt(Math.round(v)) });
  barChart($("#chart-cost"), rows, COST_SERIES, { stacked: false, fmt: fmtUsd });
  $("#daily-table").innerHTML = `<table><tr><th>Day</th><th class="num">Requests</th><th class="num">Upstream</th>
    <th class="num">Exact hits</th><th class="num">Semantic hits</th><th class="num">Spend</th><th class="num">Saved</th></tr>` +
    rows.map((r) => `<tr><td>${r.day}</td><td class="num">${fmtInt(r.requests)}</td><td class="num">${fmtInt(r.upstream)}</td>
      <td class="num">${fmtInt(r.cache_hits_exact)}</td><td class="num">${fmtInt(r.cache_hits_semantic)}</td>
      <td class="num">${fmtUsd(r.cost_usd)}</td><td class="num">${fmtUsd(r.saved_usd)}</td></tr>`).join("") + "</table>";
}

// ---------- tables ----------
const CACHE_BADGE = {
  miss: ["Upstream", "--series-1"], bypass: ["Bypass", "--series-1"],
  exact: ["Exact hit", "--series-2"], semantic: ["Semantic hit", "--series-3"],
};
function badge(kind) {
  const [label, color] = CACHE_BADGE[kind] || [kind, "--text-secondary"];
  return `<span class="badge"><i style="background:var(${color})"></i>${label}</span>`;
}

function renderEvents(evs, showTenant) {
  if (!evs.length) { $("#events").innerHTML = `<tr><td class="muted">No requests yet.</td></tr>`; return; }
  $("#events").innerHTML = `<tr><th>Time</th>${showTenant ? "<th>Tenant</th>" : ""}<th>Model</th><th>Cache</th>
    <th class="num">Similarity</th><th class="num">Tokens</th><th class="num">Cost</th><th class="num">Saved</th>
    <th class="num">Latency</th><th class="num">Status</th></tr>` +
    evs.map((e) => `<tr><td>${new Date(e.ts * 1000).toLocaleTimeString()}</td>${showTenant ? `<td>${esc(e.tenant_id)}</td>` : ""}
      <td>${esc(e.model)}${e.stream ? ' <span class="muted small">stream</span>' : ""}</td><td>${badge(e.cache)}</td>
      <td class="num">${e.cache === "semantic" ? e.similarity.toFixed(3) : "–"}</td>
      <td class="num">${fmtInt(e.prompt_tokens + e.completion_tokens)}</td><td class="num">${fmtUsd(e.cost_usd)}</td>
      <td class="num">${fmtUsd(e.saved_usd)}</td><td class="num">${fmtMs(e.latency_ms)}</td>
      <td class="num">${e.status >= 400 ? `⚠ ${e.status}` : e.status}</td></tr>`).join("");
}

function renderTenants(ts) {
  $("#tenants").innerHTML = !ts.length ? `<p class="muted">No tenants yet.</p>` :
    `<table><tr><th>Name</th><th>ID</th><th class="num">RPM</th><th class="num">Requests (7d)</th><th class="num">Hit rate</th><th class="num">Saved</th></tr>` +
    ts.map((t) => `<tr><td>${esc(t.name)}</td><td class="muted">${esc(t.id)}</td><td class="num">${t.rpm}</td>
      <td class="num">${fmtInt(t.usage_7d.requests)}</td><td class="num">${fmtPct(t.usage_7d.cache_hit_rate)}</td>
      <td class="num">${fmtUsd(t.usage_7d.saved_usd)}</td></tr>`).join("") + "</table>";
}

function renderQuota(q) {
  const pct = Math.min(1, q.tokens_used_today / q.daily_token_limit);
  $("#quota").innerHTML = `<div class="muted small">Tokens today</div>
    <div><strong>${fmtInt(q.tokens_used_today)}</strong> of ${fmtInt(q.daily_token_limit)} (${fmtPct(pct)})</div>
    <div class="meter" role="meter" aria-valuenow="${q.tokens_used_today}" aria-valuemax="${q.daily_token_limit}"><div style="width:${pct * 100}%"></div></div>
    <div class="muted small">Rate limit</div><div><strong>${q.rpm}</strong> requests / minute</div>`;
}

$("#tenant-form").onsubmit = async (e) => {
  e.preventDefault();
  const body = { name: $("#t-name").value };
  if ($("#t-rpm").value) body.rpm = +$("#t-rpm").value;
  const r = await api("/admin/tenants", { method: "POST", body: JSON.stringify(body) });
  $("#new-key").innerHTML = `New key for <strong>${esc(r.tenant.name)}</strong>. Copy it now, it is shown once:<br><code>${esc(r.api_key)}</code>`;
  $("#new-key").classList.remove("hidden");
  $("#t-name").value = ""; $("#t-rpm").value = "";
  refresh();
};

// ---------- playground ----------
async function loadModels() {
  const cfg = await fetch("/api/config").then((r) => r.json());
  $("#pg-model").innerHTML = cfg.models.map((m) => `<option>${esc(m)}</option>`).join("");
  $("#pg-hint").textContent += ` Semantic threshold: ${cfg.semantic_threshold} (${cfg.embedding_backend} embeddings).`;
}

$("#pg-form").onsubmit = async (e) => {
  e.preventDefault();
  const btn = $("#pg-send"); btn.disabled = true;
  const stream = $("#pg-stream").checked;
  const body = { model: $("#pg-model").value, stream, messages: [{ role: "user", content: $("#pg-prompt").value }] };
  const headers = { "content-type": "application/json", Authorization: "Bearer " + state.key };
  if ($("#pg-nocache").checked) headers["X-Cache-Control"] = "bypass";
  const t0 = performance.now();
  $("#pg-out").classList.remove("hidden"); $("#pg-text").textContent = ""; $("#pg-meta").innerHTML = "";
  try {
    const res = await fetch("/v1/chat/completions", { method: "POST", headers, body: JSON.stringify(body) });
    if (!res.ok) { const b = await res.json(); throw new Error(b.error?.message || res.statusText); }
    let meta = null;
    if (stream) {
      const reader = res.body.getReader(); const dec = new TextDecoder(); let buf = "";
      for (;;) {
        const { value, done } = await reader.read(); if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          const line = buf.slice(0, idx).replace(/^data: /, ""); buf = buf.slice(idx + 2);
          if (line === "[DONE]") continue;
          const d = JSON.parse(line);
          if (d.error) throw new Error(d.error.message);
          if (d.cachegate) meta = d.cachegate;
          const delta = d.choices?.[0]?.delta?.content; if (delta) $("#pg-text").textContent += delta;
        }
      }
    } else {
      const d = await res.json(); meta = d.cachegate; $("#pg-text").textContent = d.choices[0].message.content;
    }
    const ms = performance.now() - t0;
    $("#pg-meta").innerHTML = badge(meta?.cache) +
      (meta?.cache === "semantic" ? `<span class="badge">similarity ${meta.similarity.toFixed(3)}</span>` : "") +
      `<span class="badge">${fmtMs(ms)}</span>` +
      `<span class="badge">${meta?.saved_usd ? "saved " + fmtUsd(meta.saved_usd) : "cost " + fmtUsd(meta?.cost_usd || 0)}</span>`;
  } catch (err) {
    $("#pg-meta").innerHTML = `<span class="badge">⚠ ${esc(err.message)}</span>`;
  } finally { btn.disabled = false; refresh(); }
};

if (state.key) login(state.key);
