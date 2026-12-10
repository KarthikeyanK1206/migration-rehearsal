document.querySelectorAll('select[data-presets]').forEach(select => {
  const box = document.getElementById(select.dataset.target);
  const summary = document.getElementById(select.dataset.summary);
  let saved = box.value;
  select.addEventListener('change', () => {
    const source = document.getElementById('preset-' + select.value);
    if (!source) return;
    box.value = source.content.textContent;
    if (!summary) return;
    saved = box.value;
    const words = document.getElementById('summary-' + select.value).content;
    summary.querySelector('[data-summary-text]').replaceChildren(words.cloneNode(true));
    summary.querySelector('[data-stale]').hidden = true;
    summary.hidden = !words.textContent.trim();
  });
  if (summary) box.addEventListener('input', () => {
    summary.querySelector('[data-stale]').hidden = box.value === saved;
  });
});
document.addEventListener('click', event => {
  const link = event.target.closest('a[href^="#ev_"]');
  if (!link) return;
  const receipt = document.getElementById(link.hash.slice(1));
  for (let box = receipt?.closest('details'); box; box = box.parentElement.closest('details')) box.open = true;
});
