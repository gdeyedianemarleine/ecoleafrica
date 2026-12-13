(() => {
  const status = document.createElement('div');
  status.className = 'epa-loading';
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  status.hidden = true;
  const icon = document.createElement('img');
  icon.src = document.querySelector('link[rel="icon"][type="image/svg+xml"]').href;
  icon.alt = '';
  const label = document.createElement('span');
  status.append(icon, label);
  document.body.append(status);
  let timeout;
  function hide() {
    clearTimeout(timeout);
    status.hidden = true;
    label.textContent = '';
  }
  function show(text) {
    clearTimeout(timeout);
    status.hidden = false;
    label.textContent = text;
    timeout = setTimeout(hide, 15000);
  }
  document.addEventListener('submit', event => {
    if (!event.defaultPrevented && event.target.target !== '_blank') show('Envoi en cours…');
  });
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (link && !event.defaultPrevented && event.button === 0 && !event.metaKey && !event.ctrlKey &&
        !event.shiftKey && !event.altKey && !link.target && !link.hasAttribute('download') &&
        link.origin === location.origin && link.pathname !== location.pathname) show('Chargement…');
  });
  document.addEventListener('epa:verify', e => e.detail ? show('Vérification du code…') : hide());
  window.addEventListener('pageshow', hide);
  window.addEventListener('pagehide', hide);
})();
