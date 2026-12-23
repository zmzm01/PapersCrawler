// PapersCrawler Web UI — i18n + utility

// ── Translations ──────────────────────────────────────────────────────────────

const I18N = {
  zh: {
    'nav.dashboard': '仪表盘',
    'nav.papers': '论文',
    'nav.c': 'Phase C 人工处理',
    'nav.e2': 'E2 失败与延期',
    'nav.quality': '来源质量',
    'nav.report': '报告',
    'nav.review': '人工审核',

    'pipeline.success': '成功',
    'pipeline.failed': '失败',
    'pipeline.skipped': '跳过',
    'pipeline.pending': '待处理',

    'papers.title': '论文',
    'papers.intro': '浏览已收集论文，并按有效分类和处理状态筛选。',
    'papers.sort_label': '排序：',
    'papers.sort_created': '入库日期',
    'papers.sort_published': '发表日期',
    'papers.sort_summary': '总结生成时间',
    'papers.relevance': '有效分类',
    'papers.skipped': '已跳过',
    'papers.pending': '待处理',
    'papers.title_col': '标题',
    'papers.journal': '期刊',
    'papers.date': '日期',
    'papers.doi': 'DOI',
    'papers.pub_warning': '发表日期来自多个数据源（出版社页 > CrossRef > RSS），精度可能有限。',
    'papers.category_label': '有效分类：',
    'papers.category_a': '仅 A',
    'papers.category_b': '仅 B',
    'papers.category_ab': 'A/B',
    'papers.category_all': '全部',
    'papers.empty': '当前筛选下没有匹配的论文。',
    'papers.page_info': '共 {total} 篇 · 第 {page} / {pages} 页',
    'papers.per_page': '每页',
    'papers.prev': '上一页',
    'papers.next': '下一页',
    'papers.has_summary': '已生成总结',

    'report.title': '报告',
    'report.intro': '选择一份报告，在当前页面阅读或下载 Markdown 文件。',
    'report.choose_report': '查看报告：',
    'report.no_report': '暂无报告。',
    'report.download': '下载',
    'report.select_hint': '请选择一份报告',

    'dashboard.title': '仪表盘',
    'dashboard.intro': '查看论文收集、筛选和报告生成的当前状态。',
    'dashboard.live': '每 10 秒更新',
    'dashboard.revision': '启动时提交',
    'dashboard.started': '启动时间',
    'dashboard.stale': 'Python 源码已更新，请重启 WebUI 服务。',
    'dashboard.unknown': '无法核实运行版本，请检查 WebUI 服务。',
    'dashboard.total_papers': '论文总数',
    'dashboard.pending_report': '待报告 (A/B)',
    'dashboard.publishers': '出版社',
    'dashboard.phase_charts': '流水线状态',
    'dashboard.phase_hint': '各阶段状态占比',
    'dashboard.loading': '正在读取状态…',
    'dashboard.load_error': '暂时无法读取状态，请稍后重试。',
    'dashboard.empty': '暂无可展示的数据。',
    'dashboard.breakdown_title': '失败 / 跳过原因',
    'dashboard.weekly_title': '近 7 日收集趋势',
    'dashboard.weekly_hint': '按日入库量 · 统一刻度',
    'dashboard.weekly_loading': '加载中...',
    'dashboard.weekly_error': '暂时无法读取趋势，请稍后重试。',
    'dashboard.weekly_reportable': '可报告',
    'dashboard.weekly_failed': '处理失败',
    'dashboard.weekly_other': '其他 / 待处理',
  },

  en: {
    'nav.dashboard': 'Dashboard',
    'nav.papers': 'Papers',
    'nav.c': 'Phase C Recovery',
    'nav.e2': 'E2 Failures & Deferrals',
    'nav.quality': 'Source Quality',
    'nav.report': 'Report',
    'nav.review': 'Manual Review',

    'pipeline.success': 'Success',
    'pipeline.failed': 'Failed',
    'pipeline.skipped': 'Skipped',
    'pipeline.pending': 'Pending',

    'papers.title': 'Papers',
    'papers.intro': 'Browse collected papers and filter them by effective category or processing status.',
    'papers.sort_label': 'Sort by:',
    'papers.sort_created': 'Created Date',
    'papers.sort_published': 'Published Date',
    'papers.sort_summary': 'Summary Date',
    'papers.relevance': 'Category',
    'papers.skipped': 'Skipped',
    'papers.pending': 'Pending',
    'papers.title_col': 'Title',
    'papers.journal': 'Journal',
    'papers.date': 'Date',
    'papers.doi': 'DOI',
    'papers.pub_warning': 'Published dates come from multiple sources (publisher page > CrossRef > RSS) and may be inaccurate.',
    'papers.category_label': 'Effective Category:',
    'papers.category_a': 'A Only',
    'papers.category_b': 'B Only',
    'papers.category_ab': 'A/B',
    'papers.category_all': 'All',
    'papers.empty': 'No papers match the current filter.',
    'papers.page_info': '{total} total · page {page} / {pages}',
    'papers.per_page': 'Per page',
    'papers.prev': 'Prev',
    'papers.next': 'Next',
    'papers.has_summary': 'Has summary',

    'report.title': 'Report',
    'report.intro': 'Choose a report to read it here or download the Markdown file.',
    'report.choose_report': 'Report:',
    'report.no_report': 'No reports found.',
    'report.download': 'Download',
    'report.select_hint': 'Select a report',

    'dashboard.title': 'Dashboard',
    'dashboard.intro': 'Monitor the current state of collection, screening, and report generation.',
    'dashboard.live': 'Updates every 10 seconds',
    'dashboard.revision': 'Startup commit',
    'dashboard.started': 'Started',
    'dashboard.stale': 'Python sources changed. Restart the WebUI service.',
    'dashboard.unknown': 'Unable to verify the running version. Check the WebUI service.',
    'dashboard.total_papers': 'Total Papers',
    'dashboard.pending_report': 'Pending Report (A/B)',
    'dashboard.publishers': 'Publishers',
    'dashboard.phase_charts': 'Pipeline Status',
    'dashboard.phase_hint': 'Share by status',
    'dashboard.loading': 'Reading current status…',
    'dashboard.load_error': 'Status is temporarily unavailable. Please try again shortly.',
    'dashboard.empty': 'There is no data to display yet.',
    'dashboard.breakdown_title': 'Failed / Skipped reasons',
    'dashboard.weekly_title': 'Weekly Collection (Last 7 Days)',
    'dashboard.weekly_hint': 'Daily intake · shared scale',
    'dashboard.weekly_loading': 'Loading...',
    'dashboard.weekly_error': 'The trend is temporarily unavailable. Please try again shortly.',
    'dashboard.weekly_reportable': 'Reportable',
    'dashboard.weekly_failed': 'Processing Failed',
    'dashboard.weekly_other': 'Other / Pending',
  },
};

// ── i18n engine ──────────────────────────────────────────────────────────────

let currentLang = localStorage.getItem('paperscrawler_lang') || 'zh';

function getI18n(key, vars) {
  const text = I18N[currentLang]?.[key];
  if (text === null || text === undefined) return '';
  if (!vars) return text;
  return text.replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? `{${k}}`);
}

function switchLanguage(lang) {
  currentLang = lang;
  localStorage.setItem('paperscrawler_lang', lang);
  document.documentElement.lang = currentLang === 'zh' ? 'zh-CN' : 'en';
  document.querySelectorAll('[data-i18n]').forEach(el => {
    const key = el.getAttribute('data-i18n');
    const varsAttr = el.getAttribute('data-i18n-vars');
    let vars;
    try {
      vars = varsAttr ? JSON.parse(varsAttr) : undefined;
    } catch (error) {
      vars = undefined;
      console.warn('Invalid i18n variables:', error);
    }
    const text = getI18n(key, vars);
    if (text) {
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
        el.placeholder = text;
      } else {
        el.innerHTML = text;
      }
    }
  });
  document.querySelectorAll('[data-i18n-title]').forEach(el => {
    const key = el.getAttribute('data-i18n-title');
    const varsAttr = el.getAttribute('data-i18n-vars');
    let vars;
    try {
      vars = varsAttr ? JSON.parse(varsAttr) : undefined;
    } catch (error) {
      vars = undefined;
      console.warn('Invalid i18n title variables:', error);
    }
    const text = getI18n(key, vars);
    if (text) el.title = text;
  });
  document.querySelectorAll('[data-label-i18n]').forEach(el => {
    const text = getI18n(el.getAttribute('data-label-i18n'));
    if (text) el.setAttribute('data-label', text);
  });
  // update toggle button text
  const btn = document.getElementById('lang-toggle');
  if (btn) btn.textContent = currentLang === 'zh' ? 'EN' : '中';
}

// Keep feedback next to the action, including during multi-file uploads.
function setFeedback(element, message, state = 'info') {
  element.textContent = message;
  element.dataset.feedback = state;
  element.hidden = !message;
}

// ── Init ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('lang-toggle')?.addEventListener('click', () => {
    switchLanguage(currentLang === 'zh' ? 'en' : 'zh');
  });
  const navToggle = document.getElementById('nav-toggle');
  const sidebar = document.querySelector('.sidebar');
  if (navToggle && sidebar) {
    const closeNavigation = () => {
      sidebar.classList.remove('nav-open');
      navToggle.setAttribute('aria-expanded', 'false');
    };
    navToggle.addEventListener('click', () => {
      const isOpen = sidebar.classList.toggle('nav-open');
      navToggle.setAttribute('aria-expanded', String(isOpen));
    });
    sidebar.querySelectorAll('.sidebar-nav a').forEach(link => {
      link.addEventListener('click', closeNavigation);
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') closeNavigation();
    });
  }
  switchLanguage(currentLang);
});
