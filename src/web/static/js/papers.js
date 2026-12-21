const filters = document.getElementById('paper-filters');
for (const field of filters.elements) {
  if (field.matches('select, input[type="checkbox"]')) {
    field.addEventListener('change', () => filters.requestSubmit());
  }
}
