const state = {
  account: null,
  cards: [],
  leaderboard: [],
  diagnostics: [],
  positions: [],
  journal: [],
  activeView: "overview",
  diagnosticMode: "scheduled",
  previewId: 0,
  strategyTier: "all",
  strategyPage: 1,
  strategyPageSize: 6,
  selectedStrategyName: null,
  isRefreshing: false,
};

const DASHBOARD_REFRESH_MS = 15000;
const DISPLAY_TIMEZONE = "Asia/Shanghai";
let refreshTimer = null;
let refreshCountdownTimer = null;
let nextRefreshAt = null;

const els = {
  runtimeStatus: document.getElementById("runtime-status"),
  runtimeMode: document.getElementById("runtime-mode"),
  runtimeUpdated: document.getElementById("runtime-updated"),
  runtimeRefresh: document.getElementById("runtime-refresh"),
  heroEquity: document.getElementById("hero-equity"),
  heroAvailable: document.getElementById("hero-available"),
  heroPnl24h: document.getElementById("hero-pnl-24h"),
  heroOpenPending: document.getElementById("hero-open-pending"),
  heroWinRate: document.getElementById("hero-win-rate"),
  heroWinRateTarget: document.getElementById("hero-win-rate-target"),
  heroFees: document.getElementById("hero-fees"),
  overviewCapitalInUse: document.getElementById("overview-capital-in-use"),
  overviewRealized: document.getElementById("overview-realized"),
  overviewUnrealized: document.getElementById("overview-unrealized"),
  overviewClosed: document.getElementById("overview-closed"),
  overviewCardCount: document.getElementById("overview-card-count"),
  overviewLeaderboard: document.getElementById("overview-leaderboard"),
  overviewJournal: document.getElementById("overview-journal"),
  equityChart: document.getElementById("equity-chart"),
  equityLog: document.getElementById("equity-log"),
  positions: document.getElementById("positions"),
  diagnostics: document.getElementById("diagnostics"),
  journal: document.getElementById("journal"),
  cards: document.getElementById("cards"),
  strategyPagination: document.getElementById("strategy-pagination"),
  strategyDetailName: document.getElementById("strategy-detail-name"),
  strategyDetailTier: document.getElementById("strategy-detail-tier"),
  strategyDetailBody: document.getElementById("strategy-detail-body"),
  search: document.getElementById("search"),
  sort: document.getElementById("sort"),
  diagModeCandidateOnly: document.getElementById("diag-mode-candidate-only"),
  diagScheduled: document.getElementById("diag-mode-scheduled"),
  diagSource: document.getElementById("diag-source"),
  scanRounds: document.getElementById("scan-rounds"),
  scanSince: document.getElementById("scan-since"),
  scanTotals: document.getElementById("scan-totals"),
  scanLast: document.getElementById("scan-last"),
  scanTime: document.getElementById("scan-time"),
  scanReasons: document.getElementById("scan-reasons"),
  diagModeCoreCandidate: document.getElementById("diag-mode-core-candidate"),
  diagModeCoreOnly: document.getElementById("diag-mode-core-only"),
  diagModeAll: document.getElementById("diag-mode-all"),
  posActive: document.getElementById("pos-active"),
  posPending: document.getElementById("pos-pending"),
  posRealized: document.getElementById("pos-realized"),
  posUnrealized: document.getElementById("pos-unrealized"),
  diagTradeable: document.getElementById("diag-tradeable"),
  diagBlocked: document.getElementById("diag-blocked"),
  diagOnchain: document.getElementById("diag-onchain"),
  diagHoneypot: document.getElementById("diag-honeypot"),
  journalCount: document.getElementById("journal-count"),
  journalWarnings: document.getElementById("journal-warnings"),
  journalClosed: document.getElementById("journal-closed"),
  journalCircuits: document.getElementById("journal-circuits"),
  tabButtons: Array.from(document.querySelectorAll(".tab-button")),
  views: Array.from(document.querySelectorAll(".view")),
  tierButtons: Array.from(document.querySelectorAll(".subtab-button")),
};

function fmtNum(value, digits = 2) {
  if (value == null || Number.isNaN(Number(value))) return Number(0).toFixed(digits);
  return Number(value).toFixed(digits);
}

function fmtPct(value) {
  if (value == null || Number.isNaN(Number(value))) return "0%";
  return `${(Number(value) * 100).toFixed(1)}%`;
}

function fmtTime(value) {
  if (!value) return "-";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return String(value).slice(0, 19).replace("T", " ");
  }
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: DISPLAY_TIMEZONE,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(parsed);
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function pnlClass(value) {
  if (Number(value) > 0) return "pnl-positive";
  if (Number(value) < 0) return "pnl-negative";
  return "pnl-flat";
}

function strategyDisplayName(item) {
  if (item?.primary_strategy_name) return item.primary_strategy_name;
  if (Array.isArray(item?.matched_strategy_names) && item.matched_strategy_names.length) {
    return item.matched_strategy_names[0];
  }
  return "unattributed";
}

function badgeClassByTier(tier) {
  if (tier === "core") return "good";
  if (tier === "candidate") return "warn";
  return "bad";
}

function badgeClassByTradeable(item) {
  if (item.tradeable) return "good";
  if (item.snapshot?.onchain_honeypot) return "bad";
  return "warn";
}

function scoreCard(card) {
  const win = card.historical_win_rate || 0;
  const rr = card.historical_rr || 0;
  const sample = card.sample_size || 0;
  const tp2 = card.tp2_hit_rate || 0;
  const drawdownPenalty = Math.abs(Math.min(card.max_drawdown_rr || 0, 0));
  return win * 100 + rr * 12 + tp2 * 20 + Math.min(sample, 50) * 0.8 - drawdownPenalty * 4;
}

async function fetchJson(path) {
  const separator = path.includes("?") ? "&" : "?";
  const cacheBustPath = `${path}${separator}_ts=${Date.now()}`;
  const response = await fetch(cacheBustPath, {
    cache: "no-store",
    headers: {
      "Cache-Control": "no-cache, no-store, max-age=0",
      Pragma: "no-cache",
    },
  });
  if (!response.ok) throw new Error(`HTTP ${response.status} for ${path}`);
  return response.json();
}

async function loadAccount() {
  state.account = await fetchJson("/account/summary");
  renderAccount();
  renderOverview();
}

async function loadCards() {
  state.cards = await fetchJson("/strategy-cards");
  state.leaderboard = await fetchJson("/strategy-cards/leaderboard?limit=8");
  if (!state.selectedStrategyName && state.cards.length) {
    state.selectedStrategyName = state.cards[0].name;
  }
  renderStrategies();
  renderOverview();
}

const reasonLabels = {
  "needs a confirmed channel break with volume": "未确认放量突破",
  "does not support this market regime": "行情类型不符",
  "expects stronger relative volume": "相对成交量不足",
  "expects cleaner breakout acceptance": "突破未站稳",
  "invalidated: failed_follow_through_after_breakout": "突破后动能不足",
  "requires a bottom-quintile liquid-universe laggard that trails BTC": "相对弱势不够",
  "requires a top-quintile liquid-universe leader that beats BTC": "相对强势不够",
  "requires negative breadth across the liquid universe": "下跌覆盖面不足",
  "requires positive breadth across the liquid universe": "上涨覆盖面不足",
  "requires entry near the breakout retest": "偏离回踩位",
  "consecutive loss cooldown is active": "连亏冷却中",
  "daily loss circuit breaker is active": "触发单日亏损上限",
};

function reasonLabel(reason) {
  const clean = reason.replace(/^candidate_institutional_wyckoff_retest_(long|short)_v4 /, "");
  return reasonLabels[clean] || clean;
}

function showDiagnostics(items, label) {
  state.diagnostics = items;
  els.diagSource.textContent = label;
  renderDiagnosticStats(state.diagnostics);
  renderDiagnostics(state.diagnostics);
}

async function loadScans() {
  const details = state.activeView === "diagnostics" && state.diagnosticMode === "scheduled";
  const scan = await fetchJson(`/diagnostics/scans?details=${details}`);
  const last = scan.latest;
  const statuses = {error: "扫描失败", empty: "未取得候选", circuit_breaker: "触发交易熔断", ok: "扫描完成"};
  const status = !scan.running ? "调度未运行" : scan.stale ? "扫描已超时" : statuses[last?.status] || "等待首次扫描";
  els.scanRounds.textContent = String(scan.rounds);
  els.scanSince.textContent = `自 ${fmtTime(scan.since)} · 失败 ${scan.failed} 轮`;
  els.scanTotals.textContent = `${scan.candidates} / ${scan.signals}`;
  els.scanLast.textContent = last ? `${last.candidates} / ${last.card_matches} / ${last.signals}` : "—";
  els.scanTime.textContent = `${status} · ${fmtTime(last?.completed_at)}`;
  const totals = new Map();
  for (const [reason, count] of Object.entries(last?.rejections || {})) {
    const key = reasonLabel(reason);
    totals.set(key, (totals.get(key) || 0) + count);
  }
  const top = [...totals].sort((a, b) => b[1] - a[1]).slice(0, 3);
  els.scanReasons.textContent = top.length
    ? top.map(([reason, count]) => `${reason} × ${count}`).join(" · ")
    : last?.status === "ok" ? "无拦截" : status;
  if (details && state.diagnosticMode === "scheduled") {
    showDiagnostics(scan.diagnostics, `${status} · ${fmtTime(last?.completed_at)} · 自动扫描快照，切换其他模式仅预览`);
  }
}

async function loadPositions() {
  state.positions = await fetchJson("/positions?include_closed=true");
  renderPositionStats(state.positions);
  renderPositions(state.positions);
}

async function loadJournal() {
  state.journal = await fetchJson("/positions/journal?limit=50");
  renderJournalStats(state.journal);
  renderJournal(state.journal);
  renderOverview();
}

function renderAccount() {
  const account = state.account || {};
  els.runtimeStatus.textContent = account.mode === "simulation" ? "模拟盘" : "实盘";
  els.runtimeMode.textContent = `Mode ${account.mode || "simulation"}`;
  els.runtimeUpdated.textContent = `Updated ${fmtTime(account.updated_at)}`;
  els.heroEquity.textContent = fmtNum(account.equity_usdt);
  els.heroEquity.className = pnlClass(account.net_pnl_usdt);
  els.heroAvailable.textContent = fmtNum(account.available_balance_usdt);
  els.heroPnl24h.textContent = fmtNum(account.realized_pnl_24h_usdt);
  els.heroPnl24h.className = pnlClass(account.realized_pnl_24h_usdt);
  els.heroOpenPending.textContent = `${account.open_positions || 0} / ${account.pending_positions || 0}`;
  const trial = account.strategy_trial || {};
  const sample = trial.enabled ? trial : account;
  els.heroWinRate.textContent = sample.closed_trades ? fmtPct(sample.win_rate) : "—";
  els.heroWinRateTarget.textContent = trial.enabled
    ? `${trial.closed_trades ? trial.wins + " 胜 / " + trial.closed_trades + " 笔" : "暂无样本"} · 目标 ${fmtPct(trial.target_win_rate)}–${fmtPct(trial.preferred_win_rate)}`
    : (sample.closed_trades ? "仅统计已平仓单" : "暂无样本");
  els.heroFees.textContent = `${fmtNum(account.fees_24h_usdt)} / ${fmtNum(account.total_fees_usdt)}`;
  els.overviewCapitalInUse.textContent = fmtNum(account.capital_in_use_usdt);
  els.overviewRealized.textContent = fmtNum(account.realized_pnl_usdt);
  els.overviewRealized.className = pnlClass(account.realized_pnl_usdt);
  els.overviewUnrealized.textContent = fmtNum(account.unrealized_pnl_usdt);
  els.overviewUnrealized.className = pnlClass(account.unrealized_pnl_usdt);
  els.overviewClosed.textContent = String(account.closed_trades || 0);
  renderEquityChart(account.equity_curve || []);
}

function renderEquityChart(points) {
  if (!points.length) {
    els.equityChart.innerHTML = '<div class="empty">No equity data yet.</div>';
    return;
  }
  const values = points.map((point) => Number(point.equity || 0));
  const min = Math.min(...values);
  const max = Math.max(...values);
  const rawSpread = max - min;
  const padding = rawSpread <= 0 ? Math.max(Math.abs(max) * 0.02, 1) : Math.max(rawSpread * 0.2, 1);
  const chartMin = min - padding;
  const chartMax = max + padding;
  const spread = Math.max(chartMax - chartMin, 1);
  const width = 760;
  const height = 240;
  const chartPoints = points.length === 1
    ? [
        { ...points[0], x: width * 0.08 },
        { ...points[0], x: width * 0.92 },
      ]
    : points.map((point, index) => ({
        ...point,
        x: (index / Math.max(points.length - 1, 1)) * width,
      }));
  const path = points.map((point, index) => {
    const x = (index / Math.max(points.length - 1, 1)) * width;
    const y = height - ((Number(point.equity || 0) - chartMin) / spread) * height;
    return `${x},${y}`;
  }).join(" ");
  const latest = points[points.length - 1];
  const linePoints = chartPoints.map((point) => {
    const y = height - ((Number(point.equity || 0) - chartMin) / spread) * height;
    return `${point.x},${y}`;
  }).join(" ");

  els.equityChart.innerHTML = `
    <div>
      <div class="chart-canvas">
        <svg class="chart-svg" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">
          <defs>
            <linearGradient id="equityFill" x1="0" x2="0" y1="0" y2="1">
              <stop offset="0%" stop-color="rgba(121,168,255,0.38)"></stop>
              <stop offset="100%" stop-color="rgba(121,168,255,0.02)"></stop>
            </linearGradient>
          </defs>
          <polyline fill="none" stroke="#7cf2d2" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" points="${linePoints}"></polyline>
          <polygon fill="url(#equityFill)" points="0,${height} ${path} ${width},${height}"></polygon>
          <circle cx="${chartPoints[chartPoints.length - 1].x}" cy="${height - ((Number(latest.equity || 0) - chartMin) / spread) * height}" r="4" fill="#7cf2d2"></circle>
        </svg>
      </div>
      <div class="chart-caption">Latest equity ${fmtNum(latest.equity)} at ${fmtTime(latest.time)}</div>
    </div>
  `;
}

function renderOverview() {
  els.overviewCardCount.textContent = String(state.cards.length);
  const trial = state.account?.strategy_trial;
  const attribution = trial?.enabled ? trial.per_strategy : (state.account?.strategy_attribution || []);
  els.overviewLeaderboard.innerHTML = attribution.length
    ? attribution.slice(0, 4).map((item) => `
        <div class="mini-item">
          <strong>${escapeHtml(item.strategy_name.replace(/^candidate_institutional_wyckoff_retest_(long|short)_v4$/, (_, side) => side === "long" ? "V4 做多" : "V4 做空"))}
            · ${item.closed_trades ? fmtPct(item.win_rate) : "暂无样本"}</strong>
          <span>${item.wins} 胜 · ${item.losses} 负 · ${item.closed_trades - item.wins - item.losses} 平 · ${item.closed_trades}${trial?.enabled ? "/" + trial.min_closed_trades : ""} 笔
          <br>净收益 ${fmtNum(item.net_realized_pnl_after_fees_usdt ?? item.realized_pnl_usdt - item.total_fees_usdt)} U</span>
        </div>
      `).join("")
    : '<div class="empty">No strategy attribution yet.</div>';

  els.overviewJournal.innerHTML = state.journal.length
    ? state.journal.slice(0, 4).map((item) => `
        <div class="mini-item">
          <strong>${escapeHtml(item.event_type)}</strong>
          <span>${escapeHtml(item.symbol)} | ${fmtTime(item.created_at)}</span>
        </div>
      `).join("")
    : '<div class="empty">No journal data yet.</div>';

  els.equityLog.innerHTML = state.journal.length
    ? state.journal.slice(0, 20).map((item) => `
        <div class="equity-log-item">
          <strong>${escapeHtml(item.event_type)} · ${escapeHtml(item.symbol)}</strong>
          <span>${fmtTime(item.created_at)} | ${escapeHtml(item.message || "No message")}</span>
        </div>
      `).join("")
    : '<div class="empty">No runtime log yet.</div>';
}

function getFilteredStrategyCards() {
  const query = els.search.value.trim().toLowerCase();
  const sortKey = els.sort.value;
  const filtered = state.cards.filter((card) => {
    if (state.strategyTier !== "all" && card.strategy_tier !== state.strategyTier) return false;
    if (!query) return true;
    const blob = [
      card.name,
      card.description,
      card.market,
      card.timeframe,
      card.creator,
      ...(card.tags || []),
      ...(card.preferred_symbols || []),
      ...(card.entry_conditions || []),
    ].join(" ").toLowerCase();
    return blob.includes(query);
  });

  filtered.sort((a, b) => {
    if (sortKey === "win_rate") return (b.historical_win_rate || 0) - (a.historical_win_rate || 0);
    if (sortKey === "sample_size") return (b.sample_size || 0) - (a.sample_size || 0);
    if (sortKey === "rr") return (b.historical_rr || 0) - (a.historical_rr || 0);
    return scoreCard(b) - scoreCard(a);
  });
  return filtered;
}

function renderStrategies() {
  const filtered = getFilteredStrategyCards();
  const totalPages = Math.max(Math.ceil(filtered.length / state.strategyPageSize), 1);
  state.strategyPage = Math.min(state.strategyPage, totalPages);
  const start = (state.strategyPage - 1) * state.strategyPageSize;
  const pageCards = filtered.slice(start, start + state.strategyPageSize);

  els.strategyPagination.innerHTML = Array.from({ length: totalPages }, (_, index) => `
    <button class="page-button ${state.strategyPage === index + 1 ? "active" : ""}" data-page="${index + 1}" type="button">Page ${index + 1}</button>
  `).join("");
  Array.from(els.strategyPagination.querySelectorAll(".page-button")).forEach((button) => {
    button.addEventListener("click", () => {
      state.strategyPage = Number(button.dataset.page);
      renderStrategies();
    });
  });

  if (!pageCards.length) {
    els.cards.innerHTML = '<div class="empty">No strategy cards match this filter.</div>';
  } else {
    els.cards.innerHTML = pageCards.map((card) => {
      const selected = state.selectedStrategyName === card.name;
      const chips = [card.market, card.timeframe, card.creator, ...(card.tags || []).slice(0, 2)]
        .filter(Boolean)
        .map((item) => `<span class="badge">${escapeHtml(item)}</span>`)
        .join("");
      return `
        <article class="card card-clickable ${selected ? "card-selected" : ""}" data-card-name="${escapeHtml(card.name)}">
          <div class="card-top">
            <div>
              <p class="name">${escapeHtml(card.name)}</p>
              <div class="meta">${escapeHtml(card.description || "No description")}</div>
            </div>
            <span class="badge ${badgeClassByTier(card.strategy_tier)}">${escapeHtml(card.strategy_tier)}</span>
          </div>
          <div class="badge-row">${chips}</div>
          <div class="metrics">
            <div class="metric">
              <span class="metric-label">Win Rate</span>
              <span class="metric-value">${fmtPct(card.historical_win_rate || 0)}</span>
            </div>
            <div class="metric">
              <span class="metric-label">Average RR</span>
              <span class="metric-value">${fmtNum(card.historical_rr || 0)}</span>
            </div>
            <div class="metric">
              <span class="metric-label">Samples</span>
              <span class="metric-value">${card.sample_size || 0}</span>
            </div>
          </div>
          <div class="progress"><span style="width:${Math.min(100, Math.max(0, (card.historical_win_rate || 0) * 100))}%"></span></div>
        </article>
      `;
    }).join("");
    Array.from(els.cards.querySelectorAll("[data-card-name]")).forEach((node) => {
      node.addEventListener("click", () => {
        state.selectedStrategyName = node.dataset.cardName;
        renderStrategies();
      });
    });
  }

  const selected = state.cards.find((item) => item.name === state.selectedStrategyName) || filtered[0];
  if (selected) {
    state.selectedStrategyName = selected.name;
    renderStrategyDetail(selected);
  }
}

function renderStrategyDetail(card) {
  els.strategyDetailName.textContent = card.name;
  els.strategyDetailTier.textContent = card.strategy_tier || "watchlist";
  els.strategyDetailTier.className = `badge ${badgeClassByTier(card.strategy_tier)}`;
  els.strategyDetailBody.innerHTML = `
    <div class="detail-block">
      <strong>Description</strong>
      <div>${escapeHtml(card.description || "No description")}</div>
    </div>
    <div class="detail-block">
      <strong>Execution Metrics</strong>
      <div>Win rate ${fmtPct(card.historical_win_rate || 0)} | Average RR ${fmtNum(card.historical_rr || 0)} | Samples ${card.sample_size || 0}</div>
      <div>Avg hold ${fmtNum(card.avg_hold_hours || 0)} h | TP1 ${fmtPct(card.tp1_hit_rate || 0)} | TP2 ${fmtPct(card.tp2_hit_rate || 0)}</div>
    </div>
    <div class="detail-block">
      <strong>Preferred Symbols</strong>
      <div>${escapeHtml((card.preferred_symbols || []).join(", ") || "None")}</div>
    </div>
    <div class="detail-block">
      <strong>Entry Conditions</strong>
      <div>${escapeHtml((card.entry_conditions || []).join(" | ") || "manual review")}</div>
    </div>
    <div class="detail-block">
      <strong>Tier Rationale</strong>
      <div>${escapeHtml((card.tier_rationale || []).join(" | ") || "No rationale yet")}</div>
    </div>
    <div class="detail-block">
      <strong>Risk Notes</strong>
      <div>${escapeHtml((card.risk_notes || []).join(" | ") || "None")}</div>
    </div>
  `;
}

function renderDiagnosticStats(items) {
  const tradeable = items.filter((item) => item.tradeable).length;
  const blocked = items.length - tradeable;
  const avgOnchain = items.length
    ? items.reduce((sum, item) => sum + (item.snapshot?.onchain_signal_score || 0), 0) / items.length
    : 0;
  const honeypot = items.filter((item) => item.snapshot?.onchain_honeypot).length;
  els.diagTradeable.textContent = String(tradeable);
  els.diagBlocked.textContent = String(blocked);
  els.diagOnchain.textContent = fmtNum(avgOnchain);
  els.diagHoneypot.textContent = String(honeypot);
}

function renderDiagnostics(items) {
  if (!items.length) {
    els.diagnostics.innerHTML = '<div class="empty">No diagnostics yet.</div>';
    return;
  }
  els.diagnostics.innerHTML = items.map((item) => {
    const snapshot = item.snapshot || {};
    const signal = item.signal;
    const risk = item.risk || {};
    const strategyMatches = (item.strategy_matches || []).slice(0, 3).map((match) => `
      <li>
        <strong>${escapeHtml(match.name)}</strong>
        <span class="badge ${badgeClassByTier(match.tier)}">${escapeHtml(match.tier)}</span><br>
        Bonus ${fmtNum(match.applied_bonus)} | Weight x${fmtNum(match.weight_multiplier)} | Tier score ${fmtNum(match.tier_score)}
      </li>
    `).join("");
    return `
      <article class="card">
        <div class="card-top">
          <div>
            <p class="name">${escapeHtml(item.symbol)}</p>
            <div class="meta">Structure ${escapeHtml(item.analysis?.structure || "unknown")} | Direction ${escapeHtml(item.analysis?.direction || "neutral")} | Score ${fmtNum(signal?.score ?? item.hard_score)} | Hard ${fmtNum(item.hard_score)}</div>
          </div>
          <span class="badge ${badgeClassByTradeable(item)}">${item.tradeable ? "Tradeable" : (snapshot.onchain_honeypot ? "Blocked" : "Rejected")}</span>
        </div>
        <div class="diagnostic-grid">
          <div class="diagnostic-box">
            <strong>Structure</strong>
            Regime ${escapeHtml(snapshot.market_regime || "unknown")}<br>
            Direction bias ${fmtNum(snapshot.htf_trend_bias ?? 0)}<br>
            RS ${fmtNum(snapshot.relative_strength_score || 0)}<br>
            Retest ${fmtNum(snapshot.retest_quality_score || 0)}<br>
            Follow-through ${fmtNum(snapshot.follow_through_score || 0)}
          </div>
          <div class="diagnostic-box">
            <strong>Execution Context</strong>
            Breakout accept ${fmtNum(snapshot.breakout_acceptance_score ?? 0)}<br>
            突破量比 ${fmtNum(snapshot.breakout_volume_ratio)}x · 最新量比 ${fmtNum(snapshot.relative_volume_ratio)}x<br>
            VWAP distance ${fmtNum(snapshot.distance_from_vwap_atr ?? 0)} ATR<br>
            Breakout distance ${fmtNum(snapshot.distance_from_breakout_level_atr ?? 0)} ATR
          </div>
          <div class="diagnostic-box">
            <strong>Onchain</strong>
            Signal ${fmtNum(snapshot.onchain_signal_score || 0)}<br>
            Wallets ${snapshot.onchain_wallet_count || 0}<br>
            Buy ${fmtNum(snapshot.onchain_buy_amount_usd || 0)} USD<br>
            Sold ${snapshot.onchain_sold_ratio_percent == null ? "-" : `${fmtNum(snapshot.onchain_sold_ratio_percent)}%`}
          </div>
          <div class="diagnostic-box">
            <strong>Security</strong>
            Level ${escapeHtml(snapshot.onchain_risk_level || "unknown")}<br>
            Honeypot ${snapshot.onchain_honeypot ? "Yes" : "No"}<br>
            Safe buy ${snapshot.onchain_is_safe_buy === false ? "No" : snapshot.onchain_is_safe_buy === true ? "Yes" : "-"}<br>
            Liquidity ${snapshot.onchain_liquidity_usd == null ? "-" : `${fmtNum(snapshot.onchain_liquidity_usd)} USD`}
          </div>
          <div class="diagnostic-box">
            <strong>Trade Plan</strong>
            ${signal ? `Entry ${fmtNum(signal.entry, 4)} | Stop ${fmtNum(signal.stop_loss, 4)} | TP ${fmtNum(signal.take_profit, 4)}` : "No executable signal now"}
          </div>
        </div>
        <div class="diagnostic-box">
          <strong>Strategy Weighting (${escapeHtml(item.strategy_tier_mode || state.diagnosticMode)})</strong>
          ${strategyMatches ? `<ul class="reason-list">${strategyMatches}</ul>` : "No matched cards under this mode."}
        </div>
        <ul class="reason-list">${[...new Set([item.rejection_reason, ...(risk.allowed && !item.tradeable ? [] : risk.reasons || [])].filter(Boolean))].slice(0, 4).map((reason) => `<li>${escapeHtml(reasonLabel(reason))}</li>`).join("") || "<li>No reasons recorded.</li>"}</ul>
      </article>
    `;
  }).join("");
}

function renderPositionStats(items) {
  const active = items.filter((item) => ["pending_entry", "open", "partial"].includes(item.status)).length;
  const pending = items.filter((item) => item.status === "pending_entry").length;
  const realized = items.reduce((sum, item) => sum + (item.realized_pnl_usdt || 0), 0);
  const unrealized = items.filter((item) => ["pending_entry", "open", "partial"].includes(item.status))
    .reduce((sum, item) => sum + (item.unrealized_pnl_usdt || 0), 0);
  els.posActive.textContent = String(active);
  els.posPending.textContent = String(pending);
  els.posRealized.textContent = fmtNum(realized);
  els.posRealized.className = pnlClass(realized);
  els.posUnrealized.textContent = fmtNum(unrealized);
  els.posUnrealized.className = pnlClass(unrealized);
}

function renderPositions(items) {
  if (!items.length) {
    els.positions.innerHTML = '<div class="empty">No positions yet.</div>';
    return;
  }
  const groups = [
    {
      title: "Open Positions",
      items: items.filter((item) => ["open", "partial"].includes(item.status)),
    },
    {
      title: "Pending Entries",
      items: items.filter((item) => ["pending_entry", "entry_in_progress"].includes(item.status)),
    },
    {
      title: "Closed History",
      items: items.filter((item) => ["closed", "cancelled"].includes(item.status)),
    },
  ];
  els.positions.innerHTML = groups
    .filter((group) => group.items.length)
    .map((group) => `
      <div class="position-group">
        <div class="position-group-header">
          <strong>${escapeHtml(group.title)}</strong>
          <span>${group.items.length}</span>
        </div>
        ${group.items.map(renderPositionCard).join("")}
      </div>
    `).join("");
}

function renderPositionCard(item) {
  return `
    <article class="card">
      <div class="card-top">
        <div>
          <p class="name">${escapeHtml(item.symbol)}</p>
          <div class="meta">${escapeHtml(item.direction)} | ${escapeHtml(item.structure)} | ${escapeHtml(item.entry_mode)}</div>
        </div>
        <span class="badge position-status-${escapeHtml(item.status)}">${escapeHtml(item.status)}</span>
      </div>
      <div class="metrics">
        <div class="metric"><span class="metric-label">Entry</span><span class="metric-value">${fmtNum(item.entry, 4)}</span></div>
        <div class="metric"><span class="metric-label">Notional</span><span class="metric-value">${fmtNum(item.notional_usdt || 0)} USDT</span></div>
        <div class="metric"><span class="metric-label">Quantity</span><span class="metric-value">${fmtNum(item.quantity || 0, 6)}</span></div>
        <div class="metric"><span class="metric-label">Current Stop</span><span class="metric-value">${fmtNum(item.current_stop_loss, 4)}</span></div>
        <div class="metric"><span class="metric-label">Target</span><span class="metric-value">${fmtNum(item.take_profit, 4)}</span></div>
      </div>
      <div class="diagnostic-grid">
        <div class="diagnostic-box">
          <strong>Status</strong>
          Confirmed ${item.entry_confirmed ? "Yes" : "No"}<br>
          TP1 / TP2 ${item.tp1_hit ? "hit" : "pending"} / ${item.tp2_hit ? "hit" : "pending"}<br>
          Updated ${fmtTime(item.updated_at)}
        </div>
          <div class="diagnostic-box">
            <strong>PnL</strong>
            <span class="${pnlClass(item.realized_pnl_usdt || 0)}">Realized ${fmtNum(item.realized_pnl_usdt || 0)} USDT</span><br>
            <span class="${pnlClass(item.unrealized_pnl_usdt || 0)}">Unrealized ${fmtNum(item.unrealized_pnl_usdt || 0)} USDT</span><br>
            <span class="${pnlClass(item.pnl_usdt || 0)}">Total ${fmtNum(item.pnl_usdt || 0)} USDT</span><br>
            Side ${escapeHtml(item.direction || "-")}<br>
            Amount ${fmtNum(item.notional_usdt || 0)} USDT<br>
            Quantity ${fmtNum(item.quantity || 0, 6)}<br>
            Exit ${escapeHtml(item.exit_reason || "Still active")}<br>
            Strategy ${escapeHtml(strategyDisplayName(item))}
          </div>
        </div>
        ${(item.matched_strategy_names || []).length ? `<div class="detail-block"><strong>Matched Cards</strong><div>${escapeHtml(item.matched_strategy_names.join(" | "))}</div></div>` : ""}
        ${(item.management_plan || []).length ? `<ul class="plan-list">${item.management_plan.map((step) => `<li>${escapeHtml(step)}</li>`).join("")}</ul>` : ""}
      </article>
  `;
}

function renderJournalStats(items) {
  const warnings = items.filter((item) => item.status === "warning").length;
  const closed = items.filter((item) => item.event_type === "trade_closed").length;
  const circuits = items.filter((item) => item.event_type === "trade_loop_circuit_breaker").length;
  els.journalCount.textContent = String(items.length);
  els.journalWarnings.textContent = String(warnings);
  els.journalClosed.textContent = String(closed);
  els.journalCircuits.textContent = String(circuits);
}

function renderJournal(items) {
  if (!items.length) {
    els.journal.innerHTML = '<div class="empty">No journal events yet.</div>';
    return;
  }
  els.journal.innerHTML = items.map((item) => {
    let details = {};
    try {
      details = item.details ? JSON.parse(item.details) : {};
    } catch {
      details = {};
    }
    const preferredKeys = [
      "direction",
      "entry",
      "quantity",
      "notional_usdt",
      "stop_loss",
      "take_profit",
      "primary_strategy_name",
      "matched_strategy_names",
    ];
    const orderedEntries = [
      ...preferredKeys.filter((key) => key in details).map((key) => [key, details[key]]),
      ...Object.entries(details).filter(([key]) => !preferredKeys.includes(key)),
    ];
    const detailLines = orderedEntries.slice(0, 6).map(([key, value]) =>
      `${escapeHtml(key)}: ${escapeHtml(Array.isArray(value) ? value.join(" | ") : value)}`
    ).join("<br>");
    const strategyName = details.primary_strategy_name || (Array.isArray(details.matched_strategy_names) && details.matched_strategy_names[0]) || "unattributed";
    const badgeClass = item.status === "warning" ? "bad" : item.event_type.includes("closed") || item.event_type.includes("cancelled") ? "warn" : "good";
    return `
      <article class="card">
        <div class="card-top">
          <div>
            <p class="name">${escapeHtml(item.symbol)}</p>
            <div class="meta">${escapeHtml(item.event_type)} | ${fmtTime(item.created_at)}</div>
          </div>
          <span class="badge ${badgeClass}">${escapeHtml(item.status || "info")}</span>
        </div>
        <div class="diagnostic-grid">
          <div class="diagnostic-box">
            <strong>Event</strong>
            ${escapeHtml(item.message || "No message")}
          </div>
          <div class="diagnostic-box">
          <strong>Details</strong>
          Trade ID ${escapeHtml(item.trade_id || "-")}<br>
          Direction ${escapeHtml(details.direction || "-")}<br>
          Amount ${fmtNum(details.notional_usdt || 0)} USDT<br>
          Quantity ${fmtNum(details.quantity || 0, 6)}<br>
          Strategy ${escapeHtml(strategyName)}<br>
          ${detailLines || "No extra details"}
          </div>
        </div>
      </article>
    `;
  }).join("");
}

function setView(view) {
  state.activeView = view;
  els.tabButtons.forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === view);
  });
  els.views.forEach((section) => {
    section.classList.toggle("active", section.id === `view-${view}`);
  });
  if (view === "diagnostics") setDiagnosticMode("scheduled");
}

function setStrategyTier(tier) {
  state.strategyTier = tier;
  state.strategyPage = 1;
  els.tierButtons.forEach((button) => {
    button.classList.toggle("active", button.dataset.tier === tier);
  });
  renderStrategies();
}

async function setDiagnosticMode(mode) {
  const id = ++state.previewId;
  state.diagnosticMode = mode;
  els.diagScheduled.classList.toggle("active", mode === "scheduled");
  els.diagModeCandidateOnly.classList.toggle("active", mode === "candidate-only");
  els.diagModeCoreCandidate.classList.toggle("active", mode === "core+candidate");
  els.diagModeCoreOnly.classList.toggle("active", mode === "core-only");
  els.diagModeAll.classList.toggle("active", mode === "all");
  showDiagnostics([], "正在读取…");
  try {
    if (mode === "scheduled") return await loadScans();
    const items = await fetchJson(`/diagnostics/candidates?limit=60&tier_mode=${encodeURIComponent(mode)}`);
    if (id === state.previewId) showDiagnostics(items, "手动预览 · 未下单，不计入自动扫描统计");
  } catch (error) {
    if (id === state.previewId) showDiagnostics([], "读取失败，请重试");
  }
}

async function loadDashboard() {
  if (state.isRefreshing) {
    return;
  }
  state.isRefreshing = true;
  els.runtimeRefresh.textContent = "Refreshing now";
  try {
    await Promise.all([loadAccount(), loadCards(), loadScans(), loadPositions(), loadJournal()]);
  } catch (error) {
    els.runtimeStatus.textContent = "Dashboard load failed";
    console.error(error);
  } finally {
    state.isRefreshing = false;
    scheduleNextRefreshLabel();
  }
}

function startAutoRefresh() {
  if (refreshTimer) {
    clearInterval(refreshTimer);
  }
  if (refreshCountdownTimer) {
    clearInterval(refreshCountdownTimer);
  }
  nextRefreshAt = Date.now() + DASHBOARD_REFRESH_MS;
  refreshTimer = setInterval(() => {
    if (document.visibilityState !== "visible") {
      return;
    }
    nextRefreshAt = Date.now() + DASHBOARD_REFRESH_MS;
    loadDashboard();
  }, DASHBOARD_REFRESH_MS);
  refreshCountdownTimer = setInterval(updateRefreshLabel, 1000);
  updateRefreshLabel();
}

function updateRefreshLabel() {
  if (state.isRefreshing) {
    els.runtimeRefresh.textContent = "Refreshing now";
    return;
  }
  if (!nextRefreshAt) {
    els.runtimeRefresh.textContent = `Auto refresh every ${Math.round(DASHBOARD_REFRESH_MS / 1000)}s`;
    return;
  }
  const remainingMs = Math.max(nextRefreshAt - Date.now(), 0);
  const remainingSeconds = Math.ceil(remainingMs / 1000);
  els.runtimeRefresh.textContent = `Next refresh in ${remainingSeconds}s`;
}

function scheduleNextRefreshLabel() {
  nextRefreshAt = Date.now() + DASHBOARD_REFRESH_MS;
  updateRefreshLabel();
}

els.tabButtons.forEach((button) => button.addEventListener("click", () => setView(button.dataset.tab)));
els.tierButtons.forEach((button) => button.addEventListener("click", () => setStrategyTier(button.dataset.tier)));
els.search.addEventListener("input", () => {
  state.strategyPage = 1;
  renderStrategies();
});
els.sort.addEventListener("change", renderStrategies);
els.diagScheduled.addEventListener("click", () => setDiagnosticMode("scheduled"));
els.diagModeCandidateOnly.addEventListener("click", () => setDiagnosticMode("candidate-only"));
els.diagModeCoreCandidate.addEventListener("click", () => setDiagnosticMode("core+candidate"));
els.diagModeCoreOnly.addEventListener("click", () => setDiagnosticMode("core-only"));
els.diagModeAll.addEventListener("click", () => setDiagnosticMode("all"));

setView("overview");
loadDashboard();
startAutoRefresh();

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    scheduleNextRefreshLabel();
    loadDashboard();
  }
});
