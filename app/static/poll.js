const KEY = 'mr-view';
const keep = value => {
  try { sessionStorage.setItem(KEY, JSON.stringify(value)); } catch { /* No storage: the page still works. */ }
};
const take = () => {
  try {
    const value = JSON.parse(sessionStorage.getItem(KEY));
    sessionStorage.removeItem(KEY);
    return value;
  } catch { return null; }
};
const announcer = document.getElementById('status-announce');
const words = band => {
  const sentence = band.querySelector('.status-sentence');
  return `${band.querySelector('.state-label strong').textContent}: ${sentence.dataset.announce ?? sentence.textContent}`;
};
const openIds = root => [...root.querySelectorAll('details[open][id]')].map(box => box.id);
const reopen = ids => ids.forEach(id => {
  const box = document.getElementById(id);
  if (box) box.open = true;
});

document.querySelectorAll('form[data-focus-status]').forEach(form => {
  form.addEventListener('submit', () => keep({ focus: true, form: true }));
});

const saved = take();
if (saved) {
  const same = saved.path === location.pathname;
  reopen(saved.open ?? []);
  if (same) window.scrollTo(0, saved.scroll);
  const band = document.getElementById(saved.band) ?? document.querySelector('.status-band');
  // A refused form keeps focus on the page so its error is read first.
  const refused = saved.form &&
    [...document.querySelectorAll('#form-errors')].some(error => error.checkVisibility());
  if (band && saved.focus && !refused) band.focus({ preventScroll: same });
  if (band && saved.said && words(band) !== saved.said) {
    setTimeout(() => { announcer.textContent = words(band); }, 150);
  }
}

const region = document.querySelector('#run-status[data-poll^="/"]');
if (region) {
  let wait = 2000;
  let said = words(region);
  const reload = changed => {
    history.scrollRestoration = 'manual';
    keep({ path: location.pathname, scroll: window.scrollY, open: openIds(document),
      band: region.id, focus: changed, said });
    location.reload();
  };
  const update = next => {
    if (next.innerHTML === region.innerHTML) return;
    const open = openIds(region);
    const held = region.contains(document.activeElement) && document.activeElement.closest('details')?.id;
    region.replaceChildren(...next.childNodes);
    reopen(open);
    if (held) document.querySelector(`#${held} > summary`)?.focus();
    if (words(region) !== said) {
      said = words(region);
      announcer.textContent = said;
    }
  };
  const poll = async () => {
    try {
      const response = await fetch(region.dataset.poll, { cache: 'no-store' });
      if (!response.ok) throw Error();
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = page.querySelector('#run-status');
      if (!next) throw Error();
      const changed = next.dataset.state !== region.dataset.state;
      if (changed || wait > 2000) {
        reload(changed);
        return;
      }
      update(next);
    } catch {
      wait = Math.min(wait * 2, 15000);
      const message = region.querySelector('.poll-message');
      const continuing = region.dataset.state === 'executing'
        ? 'The changes keep being applied on the server.' : 'The rehearsal keeps running on the server.';
      message.textContent = `Lost connection. Retrying in ${wait / 1000} s. ${continuing}`;
      message.hidden = false;
    }
    setTimeout(poll, wait);
  };
  setTimeout(poll, wait);
}
