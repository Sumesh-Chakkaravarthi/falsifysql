/* FalsifySQL Interactive Control Plane Client */

let PRESETS = [];
let SCHEMA_DATA = null;
let BENCH_DATA = null;

async function init() {
  const [pRes, sRes, cRes, bRes] = await Promise.all([
    fetch("/api/presets").then((r) => r.json()),
    fetch("/api/schema").then((r) => r.json()),
    fetch("/api/context").then((r) => r.json()),
    fetch("/api/benchmark").then((r) => r.json()).catch(() => null),
  ]);

  PRESETS = pRes.presets || [];
  SCHEMA_DATA = sRes;
  BENCH_DATA = bRes;

  renderPresets();
  renderSchema();
  renderContextRules(cRes.rules || []);
  if (BENCH_DATA) renderBenchmark(BENCH_DATA);

  if (PRESETS.length > 0) {
    selectPreset(PRESETS[0].id);
  }
}

function renderPresets() {
  const list = document.getElementById("preset-list");
  list.innerHTML = "";
  PRESETS.forEach((p) => {
    const btn = document.createElement("button");
    btn.className = "preset-btn";
    btn.dataset.id = p.id;
    btn.innerHTML = `
      <span class="preset-title">${escapeHtml(p.title)}</span>
      <span class="preset-tag sev-${p.severity}">${escapeHtml(p.tag)}</span>
    `;
    btn.onclick = () => selectPreset(p.id);
    list.appendChild(btn);
  });
}

function selectPreset(id) {
  const p = PRESETS.find((x) => x.id === id);
  if (!p) return;
  document.querySelectorAll(".preset-btn").forEach((el) => {
    el.classList.toggle("active", el.dataset.id === id);
  });
  document.getElementById("prompt-input").value = p.prompt;
  document.getElementById("sql-input").value = p.sql;
  runVerification();
}

function renderSchema() {
  if (!SCHEMA_DATA) return;
  const wrap = document.getElementById("schema-summary");
  const tables = SCHEMA_DATA.tables || {};
  document.getElementById("schema-table-count").textContent = `${Object.keys(tables).length} TABLES`;
  wrap.innerHTML = Object.entries(tables)
    .map(([name, info]) => {
      const snap = info.is_snapshot ? ` • SNAPSHOT (${info.distinct_dates}d)` : "";
      const pks = (info.pk_candidates || []).join(", ") || "composite";
      return `
        <div class="schema-tbl">
          <div class="schema-tbl-name">${escapeHtml(name)}</div>
          <div class="schema-tbl-meta">${info.row_count} rows • PK: ${escapeHtml(pks)}${snap}</div>
        </div>
      `;
    })
    .join("");
}

async function runVerification() {
  const sql = document.getElementById("sql-input").value;
  const prompt = document.getElementById("prompt-input").value;
  const tenant_id = document.getElementById("tenant-select").value;
  const btn = document.getElementById("run-btn");
  btn.disabled = true;

  try {
    const res = await fetch("/api/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql, prompt, tenant_id }),
    });
    const report = await res.json();
    renderReport(report);
  } finally {
    btn.disabled = false;
  }
}

function renderReport(rep) {
  // Action badge & final SQL
  const badge = document.getElementById("final-action-badge");
  badge.textContent = rep.action;
  badge.className = `action-badge action-${rep.action}`;

  const finalView = document.getElementById("final-sql-view");
  if (rep.action === "REFUSED") {
    finalView.textContent = rep.explanation || "REFUSE(Unanswerable on schema)";
    finalView.style.color = "#fcd34d";
  } else if (rep.action === "BLOCKED") {
    finalView.textContent = "-- BLOCKED BY AST SECURITY GATE\n-- " + (rep.explanation || "");
    finalView.style.color = "#fca5a5";
  } else {
    finalView.textContent = rep.final_sql || rep.original_sql;
    finalView.style.color = "#a7f3d0";
  }

  // Raw vs Verified Delta Banner
  const deltaBanner = document.getElementById("delta-banner");
  const delta = rep.raw_vs_verified_delta || {};
  if (delta.inflation_prevented !== undefined && delta.inflation_prevented !== null) {
    const mult = delta.inflation_multiplier ? ` (${delta.inflation_multiplier}x silent inflation prevented)` : "";
    deltaBanner.classList.remove("hidden");
    deltaBanner.innerHTML = `
      <div><strong>SILENT ERROR CAUGHT:</strong> Raw unguarded SQL returned <span class="crimson">${fmtNum(delta.raw_scalar)}</span> vs. FalsifySQL verified <span class="emerald">${fmtNum(delta.verified_scalar)}</span>${mult}</div>
      <div class="mono-tag">${escapeHtml(rep.receipt?.receipt_id || "")}</div>
    `;
  } else if (rep.action === "BLOCKED" || rep.action === "REFUSED") {
    deltaBanner.classList.remove("hidden");
    deltaBanner.innerHTML = `
      <div><strong>${rep.action}:</strong> ${escapeHtml(rep.explanation)}</div>
      <div class="mono-tag">${escapeHtml(rep.receipt?.receipt_id || "")}</div>
    `;
  } else {
    deltaBanner.classList.add("hidden");
  }

  // Gate strip
  const gateStrip = document.getElementById("gate-strip");
  const gates = rep.gate_verdicts || [];
  gateStrip.innerHTML = gates
    .map(
      (g) => `
      <div class="gate-card ${g.status}">
        <div class="gate-name">${escapeHtml(g.gate_name)}</div>
        <div class="gate-status-row">
          <span>${g.status}</span>
          <span class="muted">${g.latency_ms} ms</span>
        </div>
      </div>
    `
    )
    .join("");

  // Repair chip inside strip if present
  if (rep.repair && rep.repair.attempted) {
    gateStrip.innerHTML += `
      <div class="gate-card ${rep.repair.succeeded ? "PASS" : "FAIL"}">
        <div class="gate-name">Layer4_RLVR_Repair</div>
        <div class="gate-status-row">
          <span>${rep.repair.abstained ? "REFUSED" : rep.repair.succeeded ? "REPAIRED" : "FAILED"}</span>
          <span class="muted">${rep.repair.latency_ms} ms</span>
        </div>
      </div>
    `;
  }

  // Topbar KPIs
  if (rep.receipt) {
    document.getElementById("kpi-latency").textContent = `${rep.receipt.total_latency_ms} ms run`;
  }
  if (rep.billing) {
    document.getElementById("kpi-billing").textContent =
      `${rep.billing.verified_queries_used} calls · $${rep.billing.estimated_monthly_bill_usd}/mo`;
    renderBilling(rep.billing);
  }

  // Findings & Receipt
  const allFindings = gates.flatMap((g) => g.findings || []);
  const fList = document.getElementById("findings-list");
  fList.innerHTML = allFindings.length
    ? allFindings
        .map(
          (f) => `
        <div class="finding-item">
          <div class="finding-code ${f.severity === "info" ? "cyan" : f.severity === "medium" ? "amber" : "crimson"}">[${escapeHtml(f.code)}] ${escapeHtml(f.gate)}</div>
          <div style="margin-top:3px;">${escapeHtml(f.message)}</div>
          ${f.suggestion ? `<div class="finding-sug">Fix: ${escapeHtml(f.suggestion)}</div>` : ""}
        </div>
      `
        )
        .join("")
    : `<div class="finding-item"><div class="finding-code emerald">[ALL_GATES_CLEAN]</div><div>No semantic, grain, regime, or security anomalies detected.</div></div>`;

  const rc = rep.receipt || {};
  document.getElementById("receipt-box").innerHTML = `
    receipt_id: ${escapeHtml(rc.receipt_id || "-")}<br/>
    tenant_id:  ${escapeHtml(rc.tenant_id || "-")}<br/>
    action:     ${escapeHtml(rc.action || "-")}<br/>
    latency_ms: ${rc.total_latency_ms ?? "-"}<br/>
    sha256:     ${escapeHtml((rc.checksum_sha256 || "").slice(0, 36))}...
  `;

  renderRowsTable(rep.rows || []);
  renderGrainGraph(rep);
  renderConformalAndShap(rep);
  renderCounterexample(rep.repair);
  renderCausal(rep.causal);
}

function renderRowsTable(rows) {
  const wrap = document.getElementById("rows-table-wrap");
  if (!rows.length) {
    wrap.innerHTML = `<div style="padding:14px;" class="muted">No result rows returned (query blocked, abstained, or filtered empty).</div>`;
    return;
  }
  const cols = Object.keys(rows[0]);
  const head = cols.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
  const body = rows
    .slice(0, 20)
    .map(
      (r) =>
        `<tr>${cols
          .map((c) => `<td>${escapeHtml(typeof r[c] === "number" ? Number(r[c]).toLocaleString() : String(r[c] ?? ""))}</td>`)
          .join("")}</tr>`
    )
    .join("");
  wrap.innerHTML = `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

function renderGrainGraph(rep) {
  const svg = document.getElementById("grain-svg");
  const touched = new Set((rep.gate_verdicts?.[0]?.telemetry?.tables_touched) || []);
  const findings = (rep.gate_verdicts || []).flatMap((g) => g.findings || []);
  const hasFanout = findings.some((f) => f.code === "FAN_OUT_TRAP");
  const hasSnap = findings.some((f) => f.code === "SNAPSHOT_SUM_TRAP");
  const repaired = rep.action === "REPAIRED";

  const nodes = [
    { id: "orders", x: 140, y: 120, sub: "PK: order_id (1:1)" },
    { id: "payments", x: 430, y: 55, sub: "1:N installments (~2.0x)" },
    { id: "order_items", x: 430, y: 185, sub: "1:N line items (~2.5x)" },
    { id: "inventory_snapshots", x: 740, y: 75, sub: "Snapshot (90d x 5 SKUs)" },
    { id: "leads", x: 740, y: 185, sub: "PELT Break: 2026-10-15" },
    { id: "subscriptions", x: 740, y: 280, sub: "Causal Panel (600 rows)" },
  ];

  const edges = [
    { from: "orders", to: "payments", label: "1:N (order_id)" },
    { from: "orders", to: "order_items", label: "1:N (order_id)" },
  ];

  let html = `<defs>
    <marker id="arr-red" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L0,6 L8,3 z" fill="#ef4444"/></marker>
    <marker id="arr-em" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L0,6 L8,3 z" fill="#22c55e"/></marker>
    <marker id="arr-dim" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L0,6 L8,3 z" fill="#475569"/></marker>
  </defs>`;

  edges.forEach((e) => {
    const a = nodes.find((n) => n.id === e.from);
    const b = nodes.find((n) => n.id === e.to);
    const active = touched.has(e.from) && touched.has(e.to);
    const col = active ? (repaired ? "#22c55e" : hasFanout ? "#ef4444" : "#38bdf8") : "#334155";
    const marker = active ? (repaired ? "url(#arr-em)" : "url(#arr-red)") : "url(#arr-dim)";
    html += `<line x1="${a.x + 85}" y1="${a.y}" x2="${b.x - 90}" y2="${b.y}" stroke="${col}" stroke-width="${active ? 3 : 1.5}" marker-end="${marker}" />`;
    html += `<text x="${(a.x + b.x) / 2}" y="${(a.y + b.y) / 2 - 8}" fill="${col}" font-size="11" font-family="monospace" text-anchor="middle">${e.label}${active && repaired ? " -> CTE 1:1" : ""}</text>`;
  });

  nodes.forEach((n) => {
    const isHit = touched.has(n.id);
    let stroke = isHit ? "#38bdf8" : "#334155";
    if (isHit && hasSnap && n.id === "inventory_snapshots") stroke = repaired ? "#22c55e" : "#ef4444";
    if (isHit && hasFanout && (n.id === "payments" || n.id === "order_items")) stroke = repaired ? "#22c55e" : "#ef4444";
    html += `
      <g>
        <rect x="${n.x - 90}" y="${n.y - 28}" width="180" height="56" rx="10" fill="#0d1424" stroke="${stroke}" stroke-width="${isHit ? 2.5 : 1.3}" />
        <text x="${n.x}" y="${n.y - 4}" fill="#f8fafc" font-size="13" font-weight="bold" font-family="monospace" text-anchor="middle">${n.id}</text>
        <text x="${n.x}" y="${n.y + 15}" fill="#94a3b8" font-size="10.5" text-anchor="middle">${n.sub}</text>
      </g>
    `;
  });
  svg.innerHTML = html;
}

function renderConformalAndShap(rep) {
  const pl = rep.plausibility || {};
  const canvas = document.getElementById("conformal-canvas");
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#070c17";
  ctx.fillRect(0, 0, W, H);

  const pts = pl.series_points || [];
  const padL = 58, padR = 24, padT = 26, padB = 34;

  if (pts.length > 2) {
    const vals = pts.map((p) => Number(p.value));
    const minV = Math.min(...vals) * 0.85;
    const maxV = Math.max(...vals) * 1.15 || 1;

    // Grid
    ctx.strokeStyle = "#1e293b";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = padT + ((H - padT - padB) * i) / 4;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      const lbl = maxV - ((maxV - minV) * i) / 4;
      ctx.fillStyle = "#94a3b8"; ctx.font = "11px monospace";
      ctx.fillText(fmtCompact(lbl), 6, y + 4);
    }

    // Conformal / Rolling band
    const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
    const std = Math.sqrt(vals.reduce((a, b) => a + (b - mean) ** 2, 0) / vals.length) || 1;
    const yLo = padT + ((maxV - Math.max(minV, mean - 1.96 * std)) / (maxV - minV)) * (H - padT - padB);
    const yHi = padT + ((maxV - Math.min(maxV, mean + 1.96 * std)) / (maxV - minV)) * (H - padT - padB);
    ctx.fillStyle = "rgba(56, 189, 248, 0.12)";
    ctx.fillRect(padL, yHi, W - padL - padR, Math.max(4, yLo - yHi));

    // Series line
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const x = padL + (idx / (pts.length - 1)) * (W - padL - padR);
      const y = padT + ((maxV - Number(p.value)) / (maxV - minV)) * (H - padT - padB);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // PELT Changepoints
    (pl.regime_alerts || []).forEach((al) => {
      const x = padL + (al.changepoint_index / (pts.length - 1)) * (W - padL - padR);
      ctx.strokeStyle = "#f59e0b";
      ctx.setLineDash([5, 4]);
      ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, H - padB); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "#f59e0b";
      ctx.font = "bold 11px monospace";
      ctx.fillText(`PELT BREAK ${al.changepoint_date} (${al.magnitude_pct}%)`, Math.min(x + 6, W - 220), padT + 14);
    });
  } else {
    ctx.fillStyle = "#94a3b8";
    ctx.font = "13px monospace";
    ctx.fillText(
      pl.predicted_value !== null && pl.predicted_value !== undefined
        ? `95% Conformal Interval: [${fmtNum(pl.lower_bound)}, ${fmtNum(pl.upper_bound)}] | Observed: ${fmtNum(pl.observed_value)}`
        : "Conformal interval idle for blocked / non-numeric query.",
      28,
      140
    );
  }

  // SHAP Slice Attributions
  const shapWrap = document.getElementById("shap-bars");
  const items = pl.shap_attributions || [];
  const maxImp = Math.max(1, ...items.map((x) => Math.abs(Number(x.abs_impact || 0))));
  shapWrap.innerHTML = items.length
    ? items
        .map(
          (it) => `
      <div class="shap-row">
        <div style="display:flex;justify-content:space-between;">
          <span class="mono-tag">${escapeHtml(it.feature)} = ${it.value}</span>
          <span>SHAP: ${it.shap_contribution >= 0 ? "+" : ""}${it.shap_contribution}</span>
        </div>
        <div class="shap-track"><div class="shap-fill" style="width:${Math.min(100, (Math.abs(it.abs_impact) / maxImp) * 100)}%"></div></div>
      </div>
    `
        )
        .join("")
    : `<div class="muted">No SHAP slice divergence computed for this query.</div>`;

  // Shadow invariants
  const invWrap = document.getElementById("invariants-box");
  const invs = pl.invariants_checked || [];
  invWrap.innerHTML = invs
    .map(
      (i) => `<div class="shap-row"><strong class="${i.passed ? "emerald" : "crimson"}">${i.passed ? "PASS" : "FAIL"}</strong> ${escapeHtml(i.invariant)}: <span class="muted">${escapeHtml(i.detail)}</span></div>`
    )
    .join("");
}

function renderCounterexample(repair) {
  const expl = document.getElementById("ce-explanation");
  const origDiv = document.getElementById("ce-orig-diff");
  const repDiv = document.getElementById("ce-rep-diff");
  const rwBar = document.getElementById("rlvr-reward-bar");

  if (!repair || !repair.attempted) {
    expl.textContent = "No repair needed — query passed Gate 1 deterministic checks.";
    origDiv.innerHTML = "<span class='muted'>Idle</span>";
    repDiv.innerHTML = "<span class='muted'>Idle</span>";
    rwBar.innerHTML = "";
    return;
  }

  const ce = repair.counterexample_check;
  if (!ce) {
    expl.textContent = repair.abstention_reason || "Calibrated abstention triggered.";
    origDiv.innerHTML = "<span class='amber'>Abstained on unanswerable schema</span>";
    repDiv.innerHTML = "<span class='emerald'>REFUSE() issued cleanly</span>";
  } else {
    expl.textContent = ce.explanation;
    origDiv.innerHTML = `
      <div>Base DB: <span class="amber">${escapeHtml(JSON.stringify(ce.base_original_rows[0] || {}))}</span></div>
      <div style="margin-top:6px;">Counterexample DB: <span class="crimson">${escapeHtml(JSON.stringify(ce.counterexample_original_rows[0] || {}))}</span></div>
    `;
    repDiv.innerHTML = `
      <div>Base DB: <span class="emerald">${escapeHtml(JSON.stringify(ce.base_repaired_rows[0] || {}))}</span></div>
      <div style="margin-top:6px;">Counterexample DB: <span class="emerald">${escapeHtml(JSON.stringify(ce.counterexample_repaired_rows[0] || {}))}</span></div>
    `;
  }

  const bd = repair.reward_breakdown || {};
  rwBar.innerHTML = `
    <div class="reward-chip cyan">Total RLVR Reward: <strong>${repair.reward_score}</strong></div>
    <div class="reward-chip">R_syntax+safe: ${bd.R_syntax_safe ?? "-"}</div>
    <div class="reward-chip">R_grain_clean: ${bd.R_grain_clean ?? "-"}</div>
    <div class="reward-chip">R_counterexample_EX: ${bd.R_counterexample_EX ?? "-"}</div>
    <div class="reward-chip">R_abstention: ${bd.R_abstention ?? "-"}</div>
  `;
}

function renderCausal(causal) {
  const card = document.getElementById("causal-card");
  if (!causal || !causal.triggered) {
    card.innerHTML = `<div class="muted">Gate 3 inactive (non-causal analytical query). Select the "Causal Refutation" scenario to inspect DoWhy/AIPW placebo testing.</div>`;
    return;
  }
  card.innerHTML = `
    <div><strong>Treatment:</strong> ${escapeHtml(causal.treatment)} &rarr; <strong>Outcome:</strong> ${escapeHtml(causal.outcome)}</div>
    <div><strong>Confounders Adjusted:</strong> ${escapeHtml((causal.confounders || []).join(", "))}</div>
    <div style="margin-top:8px;">
      Naive Observational Delta: <span class="amber">${causal.naive_diff}</span><br/>
      Backdoor AIPW ATE: <span class="cyan">${causal.ate_estimate}</span><br/>
      Placebo Permutation p-value: <span class="${causal.refuted ? "crimson" : "emerald"}">${causal.placebo_pvalue}</span><br/>
      Unobserved Confounder Sensitivity: <span>${causal.confounder_sensitivity}</span>
    </div>
    <div style="margin-top:10px;padding:8px;border-radius:6px;background:#0d1424;" class="${causal.refuted ? "crimson" : "emerald"}">
      ${escapeHtml(causal.verdict_summary)}
    </div>
  `;
}

function renderContextRules(rules) {
  const wrap = document.getElementById("context-rules");
  wrap.innerHTML = rules
    .map(
      (r) => `
    <div class="ctx-rule">
      <div><span class="mono-tag">[${escapeHtml(r.kind)}]</span> <strong>${escapeHtml(r.rule_key)}</strong></div>
      <div class="muted">${escapeHtml(r.note)}</div>
    </div>
  `
    )
    .join("");
}

function renderBenchmark(b) {
  const full = b.systems?.falsifysql_full_pipeline || {};
  const raw = b.systems?.raw_unguarded_sql || {};
  document.getElementById("kpi-btr").textContent = `${((full.business_truth_rate || 0) * 100).toFixed(1)}% BTR`;
  document.getElementById("kpi-fsr").textContent = `${((full.false_success_rate || 0) * 100).toFixed(1)}% FSR`;

  const cats = Object.entries(b.per_category || {})
    .map(
      ([name, s]) =>
        `<tr><td>${escapeHtml(name)}</td><td>${s.tasks}</td><td class="emerald">${(s.falsifysql_btr * 100).toFixed(0)}%</td><td class="crimson">${(s.raw_btr * 100).toFixed(0)}%</td></tr>`
    )
    .join("");

  document.getElementById("bench-summary").innerHTML = `
    <div style="margin-bottom:10px;">
      Raw Unguarded SQL: <span class="crimson">${((raw.false_success_rate || 0) * 100).toFixed(1)}% Silent Failure Rate</span><br/>
      FalsifySQL Control Plane: <span class="emerald">${((full.business_truth_rate || 0) * 100).toFixed(1)}% Business Truth Rate</span> •
      <span class="cyan">${full.p50_latency_ms} ms P50 / ${full.p95_latency_ms} ms P95</span>
    </div>
    <table><thead><tr><th>Category</th><th>Tasks</th><th>FalsifySQL BTR</th><th>Raw BTR</th></tr></thead><tbody>${cats}</tbody></table>
  `;
}

function renderBilling(b) {
  const evts = (b.recent_events || [])
    .slice(-5)
    .reverse()
    .map((e) => `<div>${escapeHtml(e.event_id)} • ${escapeHtml(e.action)} • +${e.units} unit</div>`)
    .join("");
  document.getElementById("billing-panel").innerHTML = `
    <div><strong>Plan:</strong> ${escapeHtml(b.tier.toUpperCase())} ($${b.monthly_base_usd}/mo base)</div>
    <div><strong>Verified Queries Used:</strong> ${b.verified_queries_used} / ${b.included_queries}</div>
    <div><strong>Estimated Monthly Bill:</strong> <span class="amber">$${b.estimated_monthly_bill_usd}</span></div>
    <div style="margin-top:10px;"><strong>Recent Stripe Meter Events:</strong></div>
    <div class="muted" style="font-family:var(--mono);margin-top:4px;">${evts || "No events yet"}</div>
  `;
}

// Tabs
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(btn.dataset.tab).classList.add("active");
  };
});

document.getElementById("run-btn").onclick = runVerification;
document.getElementById("sql-input").addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") runVerification();
});

document.getElementById("context-form").onsubmit = async (e) => {
  e.preventDefault();
  const rule_key = document.getElementById("ctx-key").value.trim();
  const note = document.getElementById("ctx-note").value.trim();
  if (!rule_key || !note) return;
  const res = await fetch("/api/context", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind: "synonym", rule_key, note }),
  }).then((r) => r.json());
  renderContextRules(res.rules || []);
  document.getElementById("ctx-key").value = "";
  document.getElementById("ctx-note").value = "";
};

function fmtNum(v) {
  if (v === null || v === undefined) return "-";
  return Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 });
}
function fmtCompact(v) {
  if (Math.abs(v) >= 1e6) return (v / 1e6).toFixed(1) + "M";
  if (Math.abs(v) >= 1e3) return (v / 1e3).toFixed(1) + "K";
  return v.toFixed(0);
}
function escapeHtml(s) {
  return String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

init();
