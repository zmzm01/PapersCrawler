const form = document.getElementById('review-form');
const {doi: reviewDoi, scope: reviewScope, cohort: auditCohort, nextUrl: randomReviewUrl} = form.dataset;
let reviewId = Number(form.dataset.reviewId);
let saving = false;
form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (saving) return;
  const selected = document.querySelector('input[name="decision"]:checked');
  const status = document.getElementById('review-save-status');
  if (!selected) {
    setFeedback(status, '请选择人工分类', 'error');
    return;
  }
  setFeedback(status, '保存中…');
  saving = true;
  const controls = event.currentTarget.querySelectorAll('button, input, textarea');
  controls.forEach((button) => { button.disabled = true; });
  try {
    const response = await fetch('/api/relevance-reviews', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        doi: reviewDoi,
        expected_review_id: reviewId,
        decision: selected.value,
        reviewer: document.getElementById('reviewer').value,
        notes: document.getElementById('notes').value,
        scope: reviewScope,
        cohort: auditCohort,
      }),
    });
    const result = await response.json();
    if (!response.ok || !result.ok) throw new Error(result.error || '保存失败');
    reviewId = result.review_id;
    setFeedback(status, result.unchanged ? '内容未变，已保留原记录' : '已保存', 'ok');
    if (event.submitter?.dataset.next === 'true') {
      window.location.assign(randomReviewUrl);
    }
  } catch (error) {
    setFeedback(status, error.message, 'error');
  } finally {
    saving = false;
    controls.forEach((button) => { button.disabled = false; });
  }
});
document.addEventListener('keydown', (event) => {
  if (!(event.ctrlKey || event.metaKey) || event.isComposing) return;
  if (event.key.toLowerCase() === 's') {
    event.preventDefault();
    if (event.repeat) return;
    document.querySelector('[data-save-only="true"]').click();
  } else if (event.key === 'Enter') {
    event.preventDefault();
    if (event.repeat) return;
    document.querySelector('[data-next="true"]').click();
  }
});
