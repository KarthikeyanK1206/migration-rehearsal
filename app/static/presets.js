document.querySelectorAll('select[data-presets]').forEach(select => {
  select.addEventListener('change', () => {
    const source = document.getElementById('preset-' + select.value);
    if (source) document.getElementById(select.dataset.target).value = source.content.textContent;
  });
});
document.addEventListener('click', event => {
  const link = event.target.closest('a[href^="#ev_"]');
  if (!link) return;
  const receipt = document.getElementById(link.hash.slice(1));
  for (let box = receipt?.closest('details'); box; box = box.parentElement.closest('details')) box.open = true;
});
