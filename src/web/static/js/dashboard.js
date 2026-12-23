const CHART_LABELS = {
  cr_metadata_fetched: 'CrossRef',
  publisher_page: 'Publisher',
  relevance_screen: 'Screening',
  llm_relevance: 'Relevance',
  mineru_parse: 'MinerU',
  llm_summary: 'Summary',
  report: 'Report',
};

function renderBreakdown(phases) {
  const rows = [];
  for (const [key, counts] of Object.entries(phases)) {
    const bd = counts.failed_breakdown;
    if (!bd || Object.keys(bd).length === 0) continue;
    for (const [cat, cnt] of Object.entries(bd)) {
      rows.push({ phase: CHART_LABELS[key] || key, category: cat, count: cnt });
    }
  }
  const existing = document.getElementById('breakdown-table-wrapper');
  if (existing) existing.remove();
  if (rows.length === 0) return;
  const wrapper = document.createElement('div');
  wrapper.id = 'breakdown-table-wrapper';
  wrapper.className = 'breakdown-wrapper';
  wrapper.innerHTML = `<h3 style="margin-bottom:0.5rem;font-size:1rem;" data-i18n="dashboard.breakdown_title">Failed / Skipped reasons</h3>
    <table class="config-table">
      <thead><tr><th>Phase</th><th>Reason</th><th>Count</th></tr></thead>
      <tbody>${rows.map(r => `<tr><td>${r.phase}</td><td>${r.category}</td><td>${r.count}</td></tr>`).join('')}</tbody>
    </table>`;
  document.getElementById('phase-charts').after(wrapper);
  if (typeof switchLanguage === 'function') switchLanguage(currentLang);
}

function chartRow(label, states, values, scale) {
  const row = document.createElement('div');
  row.className = 'chart-row';
  const name = document.createElement('div');
  name.className = 'chart-label';
  name.textContent = label;
  const bars = document.createElement('div');
  bars.className = 'chart-bars';
  bars.setAttribute('aria-hidden', 'true');
  const counts = document.createElement('div');
  counts.className = 'chart-counts';
  states.forEach((state, index) => {
    const value = values[index];
    if (value && scale) {
      const bar = document.createElement('div');
      bar.className = 'chart-bar ' + state;
      bar.style.width = (100 * value / scale) + '%';
      bars.appendChild(bar);
    }
    const count = document.createElement('span');
    count.className = 'c-' + state;
    count.textContent = value.toLocaleString();
    counts.appendChild(count);
  });
  row.append(name, bars, counts);
  return row;
}

function renderDashboard(data) {
  const container = document.getElementById('phase-charts');
  container.innerHTML = '';

  const runtime = data.runtime || {};
  document.getElementById('runtime-commit').textContent = runtime.commit?.slice(0, 10) || '—';
  document.getElementById('runtime-started').textContent = runtime.started_at || '—';
  const warning = document.getElementById('runtime-warning');
  warning.hidden = runtime.state === 'current';
  warning.dataset.i18n = runtime.state === 'stale' ? 'dashboard.stale' : 'dashboard.unknown';

  // Update stats cards
  document.querySelector('#dashboard-stats .stat-card:first-child .stat-value').textContent = data.total;
  document.getElementById('pending-report-count').textContent = data.pending_report;

  const phases = Object.entries(data.phases || {});
  if (!phases.length) {
    document.getElementById('breakdown-table-wrapper')?.remove();
    container.innerHTML = '<div class="async-state empty" data-i18n="dashboard.empty">暂无流水线数据。</div>';
    switchLanguage(currentLang);
    return;
  }
  const states = ['success', 'failed', 'skipped', 'pending'];
  const header = document.createElement('div');
  header.className = 'chart-counts chart-heading';
  header.innerHTML = states.map(state =>
    `<span class="c-${state}" data-i18n="pipeline.${state}"></span>`
  ).join('');
  container.appendChild(header);
  for (const [key, counts] of phases) {
    const values = states.map(state => counts[state] || 0);
    const total = values.reduce((sum, count) => sum + count, 0);
    container.appendChild(chartRow(CHART_LABELS[key] || key, states, values, total));
  }
  renderBreakdown(data.phases || {});
  if (typeof switchLanguage === 'function') switchLanguage(currentLang);
}

let refreshing = false;
async function refreshDashboard() {
  if (refreshing || document.hidden) return;
  refreshing = true;
  try {
    const response = await fetch('/pipeline/status');
    if (!response.ok) throw new Error('status ' + response.status);
    renderDashboard(await response.json());
  } catch (error) {
    document.getElementById('breakdown-table-wrapper')?.remove();
    document.getElementById('phase-charts').innerHTML =
      '<div class="async-state error" data-i18n="dashboard.load_error">暂时无法读取状态，请稍后重试。</div>';
    if (typeof switchLanguage === 'function') switchLanguage(currentLang);
    console.warn('Dashboard status error:', error);
  } finally {
    refreshing = false;
  }
}

const initial = JSON.parse(document.getElementById('dashboard-data').textContent);
renderDashboard({...initial, phases: Object.fromEntries(initial.phases)});
document.addEventListener('visibilitychange', refreshDashboard);
setInterval(refreshDashboard, 10000);

// ── Weekly chart (reuses horizontal chart-row pattern) ──

async function refreshWeeklyChart() {
  try {
    const r = await fetch('/pipeline/weekly-stats');
    if (!r.ok) throw new Error('weekly status ' + r.status);
    const data = await r.json();
    const container = document.getElementById('weekly-chart');
    if (!data.ok || !data.days || data.days.length === 0) {
      container.innerHTML =
        '<div class="async-state empty" data-i18n="dashboard.empty">暂无趋势数据。</div>';
      const legend = document.getElementById('weekly-legend');
      if (legend) legend.hidden = true;
      if (typeof switchLanguage === 'function') switchLanguage(currentLang);
      return;
    }
    container.innerHTML = '';
    const legend = document.getElementById('weekly-legend');
    if (legend) legend.hidden = false;

    const peak = Math.max(...data.days.map(day => day.total));
    for (const day of data.days) {
      const other = Math.max(0, day.total - day.reportable - day.failed_not_reportable);
      const label = day.date.slice(4, 6) + '/' + day.date.slice(6, 8);
      const row = chartRow(label, ['success', 'failed', 'pending'],
        [day.reportable, day.failed_not_reportable, other], peak);
      const total = document.createElement('strong');
      total.textContent = day.total.toLocaleString();
      row.querySelector('.chart-label').appendChild(total);
      container.appendChild(row);
    }
  } catch (e) {
    const container = document.getElementById('weekly-chart');
    container.innerHTML =
      '<div class="async-state error" data-i18n="dashboard.weekly_error">暂时无法读取趋势，请稍后重试。</div>';
    const legend = document.getElementById('weekly-legend');
    if (legend) legend.hidden = true;
    if (typeof switchLanguage === 'function') switchLanguage(currentLang);
    console.error('Weekly chart error:', e);
  }
}

refreshWeeklyChart();
