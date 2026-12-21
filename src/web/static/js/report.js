function renderReportContent(markdown) {
  const container = document.getElementById('report-content');
  if (!markdown) {
    container.innerHTML = '<p class="text-muted">(empty report)</p>';
    return;
  }
  if (!window.marked?.parse || !window.DOMPurify?.isSupported) {
    const raw = document.createElement('pre');
    raw.textContent = markdown;
    container.replaceChildren(raw);
    return;
  }
  const formulas = [];
  const protectedMarkdown = markdown.replace(
    /\\\([\s\S]*?\\\)|\\\[[\s\S]*?\\\]/g,
    formula => `@@KX${formulas.push(formula) - 1}@@`
  );
  const html = marked.parse(protectedMarkdown, { breaks: true, gfm: true });
  const fragment = DOMPurify.sanitize(html, { RETURN_DOM_FRAGMENT: true });
  const walker = document.createTreeWalker(fragment, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    node.data = node.data.replace(/@@KX(\d+)@@/g, (token, index) => formulas[index] ?? token);
  }
  container.replaceChildren(fragment);
  try {
    renderMathInElement(container, {
      delimiters: [
        {left: '\\[', right: '\\]', display: true},
        {left: '\\(', right: '\\)', display: false},
      ],
      throwOnError: false,
      errorColor: '#cc0000',
    });
  } catch (e) {
    console.warn('KaTeX render error:', e);
  }
}

async function loadReport(filename, source) {
  const container = document.getElementById('report-content');
  const dl = document.getElementById('report-download-link');
  if (!filename) {
    container.innerHTML = '<p class="text-muted" data-i18n="report.no_report">No reports found.</p>';
    dl.style.display = 'none';
    if (typeof switchLanguage === 'function') switchLanguage(currentLang);
    return;
  }
  container.innerHTML = '<p class="text-muted">Loading...</p>';
  const target = encodeURIComponent(filename) + '?source=' + encodeURIComponent(source);
  dl.href = '/report/download/' + target;
  dl.style.display = 'inline-block';
  dl.setAttribute('download', filename);
  try {
    const r = await fetch('/report/data/' + target);
    const data = await r.json();
    if (data.ok) {
      renderReportContent(data.content);
    } else {
      container.textContent = data.error || '报告加载失败';
    }
  } catch (err) {
    container.textContent = '报告加载失败 ' + err.message;
  }
  if (typeof switchLanguage === 'function') switchLanguage(currentLang);
}

const viewer = document.getElementById('report-content');
if (viewer) {
  document.getElementById('report-select').addEventListener('change', event => {
    window.location.assign('/report' + event.target.value);
  });
  loadReport(viewer.dataset.filename, viewer.dataset.source);
}
