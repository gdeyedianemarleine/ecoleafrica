// Les identifiants AGFNE restent sur le site du ministère. Seul l’extrait choisi
// pour le contrôle est envoyé à la vue Django de l’école.
(() => {
  const form = document.getElementById('desps-form');
  const result = document.getElementById('desps-response');
  const file = document.getElementById('desps-reference');
  if (!form || !result || !file) return;

  result.addEventListener('change', event => {
    if (event.target.id !== 'desps-filter') return;
    const filter = event.target.value;
    let shown = 0;
    for (const row of document.getElementById('desps-rows').rows) {
      row.hidden = Boolean(filter) && !row.dataset.issues.split(' ').includes(filter);
      if (!row.hidden) shown++;
    }
    document.getElementById('desps-empty').hidden = shown !== 0;
    const report = form.elements.report_filter;
    if (report) report.value = filter;
  });

  // Éviter d'associer les résultats précédents à une nouvelle sélection.
  for (const field of [file, form.elements.code, form.elements.department, form.elements.matricule]) {
    field.addEventListener('input', () => {
      result.replaceChildren();
      if (form.elements.report_filter) form.elements.report_filter.value = '';
    });
  }

  form.addEventListener('submit', async event => {
    const button = event.submitter;
    if (!button || button.value !== 'check' || !window.fetch) return;
    event.preventDefault();
    if (!file.files.length) {
      file.focus();
      file.setCustomValidity('Sélectionnez votre extrait Excel.');
      file.reportValidity();
      file.setCustomValidity('');
      return;
    }
    const data = new FormData(form);
    data.set('action', 'check');
    data.delete('template');
    const controls = Array.from(form.elements).filter(control => !control.disabled);
    controls.forEach(control => control.disabled = true);
    const label = button.textContent;
    button.textContent = 'Vérification en cours…';
    result.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(location.pathname, {
        method: 'POST', mode: 'same-origin', redirect: 'error', body: data,
      });
      if (!response.ok) throw new Error();
      const page = document.createElement('template');
      page.innerHTML = await response.text();
      const next = page.content.querySelector('#desps-response');
      if (!next) throw new Error();
      result.replaceChildren(...next.childNodes);
      if (form.elements.report_filter) form.elements.report_filter.value = '';
    } catch {
      result.textContent = 'Contrôle indisponible. Vérifiez votre connexion et votre session avant de réessayer.';
    } finally {
      controls.forEach(control => control.disabled = false);
      button.textContent = label;
      result.removeAttribute('aria-busy');
      result.focus();
      result.scrollIntoView({block: 'start'});
    }
  });
})();
