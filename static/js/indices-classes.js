(() => {
  const options = JSON.parse(document.getElementById('options-classes').textContent);
  const level = document.querySelector('#modifNiveau, #niveau_label, #libelleniveau');
  const index = document.querySelector('#modifIndice, #id_classe_indice, select[name="libelleindice"]');
  if (!level || !index) return;
  function update() {
    const values = options[level.value] || [];
    const selected = index.value;
    index.disabled = !level.value;
    index.required = Boolean(level.value);
    index.replaceChildren(new Option('Choisir une classe', ''));
    values.forEach(value => index.add(new Option(level.value + ' ' + value, value)));
    if (values.includes(selected)) index.value = selected;
    else if (values.length === 1) index.value = values[0];
  }
  level.addEventListener('change', update);
  update();
})();
