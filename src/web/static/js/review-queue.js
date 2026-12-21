document.querySelectorAll('.review-row').forEach((row) => {
  row.addEventListener('click', (event) => {
    if (!event.target.closest('a, button, input, select')) {
      window.location.assign(row.dataset.href);
    }
  });
  row.addEventListener('keydown', (event) => {
    if (event.target === row && event.key === 'Enter') window.location.assign(row.dataset.href);
  });
});
