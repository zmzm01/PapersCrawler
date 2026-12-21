const e2Errors = {
  doi_mismatch: '首页标注的 DOI 与当前论文不符，请检查文件。',
  invalid_pdf: 'PDF 文件无效或不完整，请重新下载后补传。',
  too_large: 'PDF 超出上传大小上限。',
  missing: '找不到这篇论文，请刷新列表。',
  unavailable: '这篇论文当前无法补传，请刷新列表。',
  local_pdf_exists: '已经有本地 PDF，请刷新列表后重试解析。',
  no_local_pdf: '本地 PDF 已不可用，请刷新列表后上传。',
};

function sendPdf(row, confirmed = false) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', row.form.dataset.endpoint);
    request.setRequestHeader('Content-Type', 'application/pdf');
    if (confirmed) request.setRequestHeader('X-Confirm-DOI', 'yes');
    request.responseType = 'json';
    request.timeout = 300000;
    if (row.file) {
      row.progress.hidden = false;
      row.progress.value = 0;
      setFeedback(row.status, '正在上传 PDF…', 'info');
      request.upload.onprogress = event => {
        if (!event.lengthComputable || !event.total) return;
        const percent = Math.floor(event.loaded * 100 / event.total);
        row.progress.value = percent;
        setFeedback(row.status, percent === 100 ? '正在核验文件…' : '正在上传 ' + percent + '%', 'info');
      };
    }
    request.onload = () => resolve(request);
    request.onerror = request.onabort = request.ontimeout = () =>
      reject(new Error('连接中断或超时，请刷新列表确认是否已入队。'));
    request.send(row.file);
  });
}

function clearPdf(row) {
  row.file = null;
  if (row.input) row.input.value = '';
}

async function submitPdf(row) {
  const file = row.file;
  setFeedback(row.status, '正在提交…', 'info');
  try {
    if (file && file.size > Number(row.form.dataset.limit)) throw new Error(e2Errors.too_large);
    let request = await sendPdf(row);
    if (file && request.status === 428) {
      if (!confirm(`无法自动核对 DOI。请确认 ${file.name} 对应 ${row.form.dataset.doi} 后继续。`)) {
        clearPdf(row);
        setFeedback(row.status, '已取消，未保存文件。', 'info');
        return false;
      }
      request = await sendPdf(row, true);
    }
    if (request.status !== 200 || !request.response?.ok) {
      throw new Error(request.status === 413 ? e2Errors.too_large :
        e2Errors[request.response?.detail] || '提交失败，请稍后重试。');
    }
    row.done = true;
    clearPdf(row);
    if (row.input) row.input.closest('label').hidden = true;
    row.button.hidden = true;
    setFeedback(row.status, (file ? file.name + ' · ' : '') + '已加入队列，将由下次 E2 运行解析。', 'ok');
    return true;
  } catch (error) {
    setFeedback(row.status, error.message, 'error');
    return false;
  } finally {
    row.progress.hidden = true;
  }
}

const batch = document.getElementById('e2-batch');
if (batch) {
  const button = batch.querySelector('button');
  const status = batch.querySelector('[role="status"]');
  const rows = Array.from(document.querySelectorAll('[data-e2-upload]'), form => ({
    form, input: form.querySelector('input[type="file"]'), file: null, done: false,
    button: form.querySelector('button'), progress: form.querySelector('progress'),
    status: form.querySelector('[role="status"]'),
  }));
  let busy = false;
  const selected = () => rows.filter(row => row.file && row.file === row.input.files[0]);
  function updateControls() {
    const count = selected().length;
    batch.hidden = !rows.some(row => row.input);
    button.hidden = !rows.some(row => row.input && !row.done);
    button.disabled = busy || !count;
    button.textContent = '上传已选 PDF（' + count + '）';
    for (const row of rows) {
      if (row.input) row.input.disabled = busy || row.done;
      row.button.disabled = busy || row.done || Boolean(row.input && !row.file);
    }
  }
  async function submitRows(queue, multiple) {
    if (busy || !queue.length) return;
    busy = true;
    if (!multiple) status.textContent = "";
    updateControls();
    let success = 0;
    try {
      for (const [index, row] of queue.entries()) {
        if (multiple) status.textContent = `正在处理第 ${index + 1} / ${queue.length} 篇`;
        if (await submitPdf(row)) success++;
      }
      if (multiple) status.textContent = `已入队 ${success} 篇，未提交 ${queue.length - success} 篇。请查看各行结果。`;
    } finally {
      busy = false;
      updateControls();
    }
  }
  for (const row of rows) {
    row.input?.addEventListener('change', () => {
      row.file = row.input.files[0] || null;
      row.status.hidden = true;
      status.textContent = '仅提交本页已选文件，按行依次上传。';
      updateControls();
    });
    row.form.addEventListener('submit', event => {
      event.preventDefault();
      if (!row.button.disabled && (!row.input || selected().includes(row))) submitRows([row], false);
    });
  }
  button.addEventListener('click', () => submitRows(selected(), true));
  window.addEventListener('pageshow', event => {
    if (event.persisted) window.location.reload();
    else {
      rows.forEach(clearPdf);
      updateControls();
    }
  });
  updateControls();
}
