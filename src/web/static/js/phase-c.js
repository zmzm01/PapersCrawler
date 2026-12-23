(() => {
  const modal = document.querySelector('#pc-decision');
  const form = modal.querySelector('form');
  const reasons = JSON.parse(document.querySelector('#pc-reasons').textContent);
  const labels = {exclude:'标为非研究', keep:'保留研究', accepted:'待正式发表', restore:'恢复处理', sample:'仅保存 HTML · 不改变论文状态'};
  const notice = modal.querySelector('[role=alert]');
  const submitButton = form.querySelector('[type=submit]');
  let current, decision;
  function openDecision(card, action) {
    if (submitButton.disabled) return;
    current = card;
    decision = action;
    form.reset();
    notice.textContent = '';
    modal.querySelector('h3').textContent = labels[action];
    modal.querySelector('.pc-target').textContent = card.querySelector('h3').textContent;
    const select = form.elements.reason;
    select.replaceChildren(new Option('请选择具体原因', ''));
    for (const item of reasons[action]) select.add(new Option(item, item));
    if (reasons[action].length === 1) select.selectedIndex = 1;
    if (action === 'exclude' && reasons.exclude.includes(card.dataset.suggestion)) {
      select.value = card.dataset.suggestion;
    }
    form.elements.sample.required = action === 'sample';
    modal.showModal();
  }
  form.querySelector('[type=button]').onclick = () => modal.close();
  form.onsubmit = async event => {
    event.preventDefault();
    submitButton.disabled = true;
    notice.textContent = '';
    try {
      const file = form.elements.sample.files[0];
      if (file && file.size > 10485760) throw new Error('文件超过 10 MiB');
      if (file && !file.size) throw new Error('请选择非空 HTML');
      const html = file ? new TextDecoder('utf-8', {fatal:true}).decode(await file.arrayBuffer()) : '';
      const response = await fetch(`/api/phase-c/${current.dataset.id}/${decision}`, {
        method:'POST',
        headers:{'X-Paper-Version':current.dataset.version, 'Content-Type':'application/json'},
        body:JSON.stringify({reason:form.elements.reason.value, note:form.elements.note.value,
                             html, confirm:form.elements.verified.checked})
      });
      if (!response.ok) throw new Error((await response.json()).detail || '无法保存判定');
      location.reload();
    } catch (error) {
      notice.textContent = error.message;
      submitButton.disabled = false;
    }
  };
  for (const card of document.querySelectorAll('.pc-entry')) {
    const editor = card.querySelector('.pc-editor');
    const retry = card.querySelector('[data-action="retry"]');
    const edit = card.querySelector('[data-action="edit"]');
    const replay = card.querySelector('[data-action="replay"]');
    const save = card.querySelector('[data-action="save"]');
    const file = card.querySelector('[type="file"]');
    const archive = card.querySelector('[data-archive]');
    let previewFile;
    const abstract = card.querySelector('textarea');
    const pdf = card.querySelector('[type="url"]');
    const status = card.querySelector('.pc-message');
    for (const button of card.querySelectorAll('[data-decision]')) {
      button.onclick = () => openDecision(card, button.dataset.decision);
    }
    const clock = card.querySelector('[data-until]');
    let busy = false;
    let done = false;
    function update() {
      const seconds = clock ? Math.ceil(Number(clock.dataset.until) - Date.now() / 1000) : 0;
      if (clock) {
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor(seconds / 60) % 60;
        clock.textContent = seconds > 0
          ? `冷却 ${hours}h ${String(minutes).padStart(2, '0')}m ${String(seconds % 60).padStart(2, '0')}s`
          : retry.hidden ? '仅离线补录' : '可重试';
      }
      for (const button of card.querySelectorAll('[data-decision]')) button.disabled = busy || done;
      if (!retry) return;
      if (replay) replay.disabled = busy || done;
      retry.disabled = busy || done || seconds > 0;
      for (const control of [edit, save, file, abstract, pdf]) control.disabled = busy || done;
    }
    function message(text, error = false) {
      setFeedback(status, text, error ? 'error' : 'info');
    }
    async function submit(action, body) {
      if (busy || done) return;
      busy = true;
      update();
      message(action === 'retry' ? '正在重试本篇，请稍候…' : '正在处理…');
      try {
        const response = await fetch(`/api/phase-c/${card.dataset.id}/${action}`, {
          method: 'POST', headers: {'X-Paper-Version': card.dataset.version}, body
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || '处理失败，请刷新后重试。');
        if (action === 'preview' || action === 'replay') {
          previewFile = action === 'preview' ? body : null;
          archive.hidden = !previewFile;
          if (result.abstract) abstract.value = result.abstract;
          if (result.pdf_url) pdf.value = result.pdf_url;
          message('DOI 匹配，已填入提取结果。请检查后点击保存补录。');
        } else if (result.complete) {
          done = true;
          editor.hidden = true;
          message(result.accepted ? '已转入待正式发表，七天后复查。' : '已完成，刷新后移出队列。');
          const link = document.createElement('a');
          link.href = location.href;
          link.textContent = '刷新列表';
          status.append(' ', link);
        } else {
          card.dataset.version = result.version;
          message(result.needs_publication
            ? '摘要已保存。仍需核实出版状态或补录正式 PDF 地址。'
            : 'PDF 链接已保存。仍需补录摘要。');
        }
      } catch (error) {
        message(action === 'preview'
          ? error.message + ' 可点击「仅保存 HTML」单独留样。'
          : error.message, true);
      } finally {
        busy = false;
        update();
      }
    }
    update();
    if (clock) setInterval(update, 1000);
    if (!edit) continue;
    edit.onclick = () => {
      editor.hidden = !editor.hidden;
      edit.setAttribute('aria-expanded', String(!editor.hidden));
      edit.textContent = editor.hidden ? '人工补录' : '收起补录';
    };
    if (replay) replay.onclick = () => {
      if ((abstract.value || pdf.value) && !confirm('使用留存样本替换已填字段？')) return;
      submit('replay');
    };
    file.onchange = () => {
      const selected = file.files[0];
      file.value = '';
      if (!selected) return;
      if (selected.size > 10 * 1024 * 1024) return message('HTML 上限为 10 MiB。', true);
      if ((abstract.value || pdf.value) && !confirm('使用文件提取结果替换已填字段？')) return;
      previewFile = null;
      archive.hidden = true;
      submit('preview', selected);
    };
    save.onclick = async () => {
      const html = previewFile && archive.querySelector('input').checked ? await previewFile.text() : '';
      submit('save', JSON.stringify({abstract: abstract.value, pdf_url: pdf.value, html}));
    };
    retry.onclick = () => submit('retry');
  }
})();
