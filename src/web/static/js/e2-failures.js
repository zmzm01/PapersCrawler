const e2Errors = {
  doi_mismatch: '首页标注的 DOI 与当前论文不符，请检查文件。',
  invalid_pdf: '文件内容必须是 PDF。',
  too_large: 'PDF 超出上传大小上限。',
  missing: '找不到这篇论文，请刷新列表。',
  unavailable: '这篇论文当前无法补传，请刷新列表。',
  local_pdf_exists: '已经有本地 PDF，请刷新列表后重试解析。',
  no_local_pdf: '本地 PDF 已不可用，请刷新列表后上传。',
};

document.querySelectorAll('[data-e2-upload]').forEach(form => {
  const input = form.querySelector('input[type="file"]');
  const button = form.querySelector('button');
  let selected = null;
  function clearSelection() {
    selected = null;
    input.value = '';
    button.disabled = true;
  }
  if (input) {
    clearSelection();
    window.addEventListener('pageshow', clearSelection);
    window.addEventListener('pagehide', clearSelection);
    input.addEventListener('change', () => {
      selected = input.files[0];
      button.disabled = !selected;
    });
  }
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (button.disabled) return;
    const file = input?.files[0];
    if (input && (!file || file !== selected)) {
      clearSelection();
      return;
    }
    const status = form.querySelector('[role="status"]');
    status.hidden = false;
    if (file && file.size > Number(form.dataset.limit)) {
      status.textContent = e2Errors.too_large;
      return;
    }

    button.disabled = true;
    if (input) input.disabled = true;
    status.textContent = file ? '正在上传 PDF…' : '正在提交…';
    try {
      const send = (headers = {}) => fetch(form.dataset.endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/pdf', ...headers },
        body: file,
      });
      let response = await send();
      if (file && response.status === 428) {
        if (!confirm(`无法自动核对 DOI。请确认 ${file.name} 对应 ${form.dataset.doi} 后继续。`)) {
          clearSelection();
          input.disabled = false;
          status.textContent = '已取消，未保存文件。';
          return;
        }
        response = await send({'X-Confirm-DOI': 'yes'});
      }
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        status.textContent = response.status === 413
          ? e2Errors.too_large
          : e2Errors[result.detail] || '提交失败，请稍后重试。';
        button.disabled = false;
        if (input) input.disabled = false;
        return;
      }
      if (input) {
        clearSelection();
        input.closest('label').hidden = true;
      }
      button.hidden = true;
      status.textContent = (file ? file.name + ' · ' : '') + '已加入队列，将由下次 E2 运行解析。';
    } catch {
      status.textContent = '连接失败，请刷新列表确认状态。';
      button.disabled = false;
      if (input) input.disabled = false;
    }
  });
});
