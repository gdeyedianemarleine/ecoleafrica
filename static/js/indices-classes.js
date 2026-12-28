// Niveau + indice à l'inscription : indique si la classe existe déjà ou si elle sera ouverte.
(() => {
  const source = document.getElementById('choix-classes');
  if (!source) return;
  const {indices, libre, classes} = JSON.parse(source.textContent);

  function etat(row) {
    if (!row || (!row[0] && !row[2])) return 'sera ouverte';
    const [count, limit, total] = row;
    const pupils = count + ' élève' + (count > 1 ? 's' : '');
    if (limit === null) return pupils;
    return total >= limit ? 'complète, ' + total + '/' + limit : pupils + ' sur ' + limit;
  }

  document.querySelectorAll('select[data-niveau]').forEach(level => {
    const index = level.form.querySelector('select[data-indice]');
    const note = level.form.querySelector('[data-etat-classe]');
    if (!index) return;
    const empty = index.options[0].text;
    let wanted = index.value;
    const name = value => (level.value + ' ' + (value === '-' ? '' : value)).trim();
    const row = value => (classes[level.value] || {})[value === '-' ? '' : value];

    function show() {
      if (!note) return;
      if (!level.value || !index.value) note.textContent = '';
      else if (row(index.value)) note.textContent = name(index.value) + ' existe déjà : ' + etat(row(index.value)) + '.';
      else note.textContent = name(index.value) + ' sera ouverte à l’enregistrement.';
    }
    function fill() {
      const known = classes[level.value] || {};
      const values = [...new Set([...indices, ...Object.keys(known).filter(Boolean)])];
      if (libre || '' in known) values.push('-');
      index.disabled = !level.value || level.disabled;
      index.required = Boolean(level.value);
      index.replaceChildren(new Option(level.value ? 'Choisir l’indice' : empty, ''));
      if (level.value) values.forEach(value => index.add(new Option(
        (value === '-' ? level.value + ' sans indice' : name(value)) + ' · ' + etat(row(value)), value)));
      index.value = values.includes(wanted) && level.value ? wanted : '';
      show();
    }
    level.addEventListener('change', () => { wanted = index.value; fill(); });
    index.addEventListener('change', show);
    level.form.addEventListener('reset', () => setTimeout(fill));
    fill();
  });
})();
