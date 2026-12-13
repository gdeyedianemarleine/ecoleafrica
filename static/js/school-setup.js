(() => {
  const root = document.querySelector('#ecole-setup');
  const form = root.querySelector('form');
  const panels = [...form.querySelectorAll('fieldset')];
  const tabs = [...root.querySelectorAll('nav button')];
  const back = root.querySelector('#ec-back');
  const next = root.querySelector('#ec-next');
  const save = form.querySelector('[type=submit]');
  let current = 0;
  function show(i, focus = true) {
    current = i;
    panels.forEach((panel, n) => {
      panel.hidden = i !== n;
      if (n === i) tabs[n].setAttribute('aria-current', 'step');
      else tabs[n].removeAttribute('aria-current');
    });
    back.hidden = !i;
    next.hidden = i === panels.length - 1;
    if (focus) panels[i].querySelector('legend').focus();
  }
  root.querySelector('nav').hidden = false;
  tabs.forEach((tab, i) => tab.onclick = () => show(i));
  back.onclick = () => show(current - 1);
  next.onclick = () => {
    const invalid = panels[current].querySelector(':invalid');
    if (invalid) invalid.reportValidity();
    else show(current + 1);
  };
  show(Math.max(0, panels.findIndex(panel => panel.querySelector('.errorlist'))), false);
  if (save) {
    form.noValidate = true;
    form.addEventListener('submit', e => {
      const i = panels.findIndex(panel => panel.querySelector(':invalid'));
      if (i >= 0) {
        e.preventDefault();
        show(i);
        panels[i].querySelector(':invalid').reportValidity();
      }
    });
  }
  const el = form.elements;
  function preview() {
    const year = Number(el.annee.value);
    root.querySelector('output').textContent = year ? year + ' – ' + (year + 1) : '';
    const levels = root.querySelector('[data-field=niveaux_programme]');
    levels.hidden = !el.programme.value;
    levels.querySelectorAll('input').forEach(input => input.disabled = levels.hidden);
    const names = [];
    form.querySelectorAll('[data-level]').forEach(input => {
      const count = Math.min(26, Number(input.value));
      for (let i = 1; i <= count; i++) {
        names.push(input.dataset.level + ' ' + (el.nommage.value === 'lettres' ? String.fromCharCode(64+i) : i));
      }
    });
    root.querySelector('#ec-summary').textContent = names.length ?
      names.length + ' classe(s) · ' + names.slice(0, 8).join(', ') + (names.length > 8 ? '…' : '') :
      'Aucune classe à créer';
  }
  form.addEventListener('input', preview);
  preview();
  let url;
  el.logo.onchange = () => {
    if (url) URL.revokeObjectURL(url);
    const file = el.logo.files[0];
    root.querySelector('.ec-upload span').textContent = file ? file.name : 'Choisir un logo';
    if (!file) return;
    const image = root.querySelector('#ec-logo');
    image.src = url = URL.createObjectURL(file);
    image.hidden = false;
  };
})();
