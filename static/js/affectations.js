(() => {
  const panel = document.getElementById('ped-work');
  if (!panel) return;

  const bulk = panel.querySelector('#pa-bulk');
  if (bulk) {
    const normalize = text => text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
    bulk.querySelectorAll('fieldset').forEach(group => {
      const search = group.querySelector('input[type="search"]');
      const options = Array.from(group.querySelectorAll('.pa-options label'), label => ({
        label, text: normalize(label.textContent),
      }));
      const empty = document.createElement('p');
      empty.textContent = 'Aucun résultat.';
      empty.hidden = true;
      group.append(empty);
      search.hidden = false;
      search.addEventListener('keydown', event => {
        if (event.key === 'Enter') event.preventDefault();
      });
      function filter() {
        const term = normalize(search.value);
        options.forEach(({label, text}) => { label.hidden = !text.includes(term); });
        empty.hidden = options.some(({label}) => !label.hidden);
      }
      search.addEventListener('input', filter);
      filter();
    });

    const total = panel.querySelector('#pa-total');
    const preview = panel.querySelector('#pa-preview');
    const limit = Number(bulk.dataset.limit);
    const subjects = bulk.querySelectorAll('input[name="subjects"]');
    function update() {
      const classes = bulk.querySelectorAll('input[name="department"]:checked').length;
      const count = bulk.querySelectorAll('input[name="subjects"]:checked').length;
      subjects.forEach(box => { box.disabled = !box.checked && count >= limit; });
      const valid = classes > 0 && count > 0 && count <= limit;
      bulk.querySelectorAll('button[name="action"]').forEach(button => { button.disabled = !valid; });
      const quantity = (n, word) => n + ' ' + word + (n > 1 ? 's' : '');
      const summary = quantity(classes, 'classe') + ' × ' + quantity(count, 'matière');
      total.textContent = summary + ' · ' + (valid ? quantity(classes * count, 'affectation')
        : count > limit ? 'Limitez votre sélection à ' + limit + ' matières.'
        : 'Sélectionnez au moins une classe et une matière.');
    }
    bulk.addEventListener('change', event => {
      if (!event.target.name) return;
      if (preview) preview.hidden = true;
      update();
    });
    update();
    window.addEventListener('pageshow', update);
  }

  const principal = panel.querySelector('#pa-pp');
  if (principal) {
    const department = principal.elements.department;
    const index = principal.elements.classe_indice;
    function syncIndex() {
      const indexed = Boolean(department.selectedOptions[0]?.dataset.indexed);
      index.closest('label').hidden = index.disabled = indexed;
      if (indexed) index.value = '';
    }
    department.addEventListener('change', syncIndex);
    syncIndex();
    window.addEventListener('pageshow', syncIndex);
  }

  panel.addEventListener('submit', event => {
    const message = event.target.dataset.confirm;
    if (message && !window.confirm(message)) event.preventDefault();
  });
  const checks = panel.querySelector('#a-verifier');
  panel.querySelectorAll('a[href="#a-verifier"]').forEach(link => {
    link.addEventListener('click', () => { checks.open = true; });
  });
  if (location.hash === '#a-verifier') checks.open = true;
  window.addEventListener('load', () => {
    const status = panel.querySelector('.alert, #pa-preview');
    if (status && !status.hidden) status.scrollIntoView({block: 'center'});
  });
})();
