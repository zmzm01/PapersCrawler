(() => {
  const filters = document.getElementById('run-history-filter');
  const results = document.getElementById('run-history-results');
  const previous = document.getElementById('run-history-prev');
  const next = document.getElementById('run-history-next');
  const pageSize = 20;
  let offset = 0;
  let activeRequest;

  const labels = {success: '成功', failed: '失败', partial: '部分失败',
    skipped: '跳过', pending: '待处理', deferred: '延后', reused: '复用',
    manual: '人工补传'};
  const modes = {daily: '每日', weekly: '每周', all: '全量', custom: '手动'};

  function element(parent, tag, text) {
    const child = document.createElement(tag);
    if (text !== undefined) child.textContent = text;
    parent.append(child);
    return child;
  }

  function countsText(counts) {
    return Object.entries(counts || {})
      .map(([key, count]) => `${labels[key] || key} ${count}`).join('，') || '—';
  }

  function render(run) {
    const metrics = run.metrics;
    const detail = element(results, 'details');
    const inserted = Object.values(metrics.discovery || {}).reduce((sum, value) => sum + value, 0);
    const failed = Object.values(metrics.failure_counts || {}).reduce((sum, value) => sum + value, 0);
    const timestamp = run.finished_at.slice(0, 19).replace('T', ' ');
    element(detail, 'summary',
      `${timestamp} · ${modes[run.mode] || run.mode} · ${labels[run.status]} · 新增 ${inserted} · 失败项 ${failed}`);
    element(detail, 'p', `新增 DOI　${countsText(metrics.discovery)}`);
    for (const phase of run.phases) {
      const parts = [`${phase.name} · ${labels[phase.status]} · ${phase.duration_seconds.toFixed(1)} 秒`];
      if (phase.failure_kind) parts.push(phase.failure_kind);
      if (phase.status !== 'skipped') {
        if (metrics.categories?.[phase.name]) parts.push(countsText(metrics.categories[phase.name]));
        if (metrics.paper_statuses?.[phase.name]) parts.push(countsText(metrics.paper_statuses[phase.name]));
        if (metrics.failure_kinds?.[phase.name]) parts.push(countsText(metrics.failure_kinds[phase.name]));
      }
      element(detail, 'p', parts.join(' · '));
    }
    if (metrics.pdf_download && Object.keys(metrics.pdf_download).length) {
      element(detail, 'p', `E2 PDF 下载　${countsText(metrics.pdf_download)}`);
    }
    if (metrics.browser?.length) {
      const table = element(detail, 'table');
      table.className = 'config-table';
      const header = element(element(table, 'thead'), 'tr');
      for (const label of ['阶段', '来源', '操作', '路由', '后端', '成功 / 尝试', '请求数', '平均耗时']) {
        element(header, 'th', label).scope = 'col';
      }
      const body = element(table, 'tbody');
      for (const item of metrics.browser) {
        const row = element(body, 'tr');
        const elapsed = (item.total_duration_ms / item.attempts / 1000).toFixed(1);
        for (const value of [item.phase, item.publisher, item.operation, item.route,
          item.backend, `${item.successes} / ${item.attempts}`, item.source_requests,
          `${elapsed} 秒`]) {
          element(row, 'td', value === '' || value == null ? '—' : value);
        }
      }
    }
  }

  async function load() {
    activeRequest?.abort();
    const request = new AbortController();
    activeRequest = request;
    const params = new URLSearchParams({limit: pageSize, offset});
    for (const [field, value] of new FormData(filters)) {
      if (value) params.set(field, value);
    }
    previous.disabled = next.disabled = true;
    try {
      const response = await fetch(`/pipeline/run-history?${params}`, {signal: request.signal});
      if (!response.ok) throw new Error('无法读取运行历史，请检查日期范围。');
      const page = await response.json();
      if (request.signal.aborted) return;
      results.replaceChildren();
      if (page.runs.length) page.runs.forEach(render);
      else element(results, 'p', '没有匹配的运行记录。');
      previous.disabled = offset === 0;
      next.disabled = !page.has_more;
    } catch (error) {
      if (!request.signal.aborted) results.textContent = error.message;
    }
  }

  filters.addEventListener('submit', event => { event.preventDefault(); offset = 0; load(); });
  previous.addEventListener('click', () => { offset = Math.max(0, offset - pageSize); load(); });
  next.addEventListener('click', () => { offset += pageSize; load(); });
  load();
})();
