(() => {
  const normalize = text => text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
  document.querySelectorAll('.saas-nav, .sections nav, #schoolShortcuts').forEach(nav => {
    const links = [...nav.querySelectorAll('a[href]')];
    if (links.length < 7) return;
    const field = document.createElement('div');
    field.className = 'epa-find';
    const input = document.createElement('input');
    input.type = 'search';
    input.placeholder = nav.id ? 'Rechercher un raccourci' : 'Filtrer les rubriques';
    input.setAttribute('aria-label', input.placeholder);
    const count = document.createElement('small');
    count.setAttribute('role', 'status');
    field.append(input, count);
    if (nav.id) nav.before(field);
    else nav.prepend(field);
    const toggle = nav.id && document.querySelector('[aria-controls="schoolShortcuts"]');
    let restore = false;
    const update = () => {
      const query = normalize(input.value);
      if (toggle && query && toggle.getAttribute('aria-expanded') === 'false') {
        toggle.click();
        restore = true;
      }
      if (toggle && !query && restore) {
        if (toggle.getAttribute('aria-expanded') === 'true') toggle.click();
        restore = false;
      }
      if (toggle) toggle.classList.toggle('epa-omitted', !!query);
      let matches = 0;
      links.forEach(link => {
        const found = normalize(link.textContent).includes(query);
        link.classList.toggle('epa-omitted', !found);
        if (found) matches++;
      });
      nav.querySelectorAll('.saas-nav-label').forEach(el => el.classList.toggle('epa-omitted', !!query));
      count.textContent = query ? (matches ? matches + (matches > 1 ? ' résultats' : ' résultat') : 'Aucun résultat') : '';
    };
    input.addEventListener('input', update);
    input.addEventListener('keydown', e => {
      if (e.key === 'Escape' && input.value) {
        e.stopPropagation();
        input.value = '';
        update();
      }
    });
  });
  const bar = document.createElement('div');
  bar.className = 'epa-busy';
  bar.setAttribute('aria-hidden', 'true');
  let timer;
  const stop = () => { clearTimeout(timer); bar.remove(); };
  window.addEventListener('pageshow', stop);
  window.addEventListener('pagehide', stop);
  window.navigation?.addEventListener('navigate', event => {
    const url = new URL(event.destination.url);
    if (event.hashChange || event.downloadRequest != null || url.origin !== location.origin ||
        /pdf|excel|export|imprimer|telecharger|recu\/|\.xlsx/i.test(url.pathname)) return;
    stop();
    document.body.append(bar);
    event.signal.addEventListener('abort', stop, {once:true});
    timer = setTimeout(stop, 6000);
  });
})();
