const region = document.querySelector('#run-status[data-poll^="/"]');
if (region) {
  let wait = 2000;
  const poll = async () => {
    try {
      const response = await fetch(region.dataset.poll, { cache: 'no-store' });
      if (!response.ok) throw Error();
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = page.querySelector('#run-status');
      if (!next) throw Error();
      if (next.dataset.state !== region.dataset.state || wait > 2000) {
        location.reload();
        return;
      }
      if (next.innerHTML !== region.innerHTML) region.replaceChildren(...next.childNodes);
    } catch {
      const message = region.querySelector('.poll-message');
      message.textContent = 'Lost connection. Retrying.';
      message.hidden = false;
      wait = Math.min(wait * 2, 15000);
    }
    setTimeout(poll, wait);
  };
  setTimeout(poll, wait);
}
