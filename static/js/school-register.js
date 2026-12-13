(() => {
  const form = document.querySelector('#registration');
  const fields = form.elements;
  const steps = [...form.querySelectorAll('section')];
  const markers = [...document.querySelectorAll('aside li')];
  const next = document.querySelector('#next');
  const back = document.querySelector('#previous');
  const send = document.querySelector('#send');
  const progress = document.querySelector('#progress');
  const controls = [...form.querySelectorAll('input:not([type=hidden]), select')];
  let current = 0;

  function show(index, focus = true) {
    current = index;
    steps.forEach((step, i) => {
      step.hidden = i !== index;
      const marker = markers[i];
      marker.classList.toggle('done', i < index);
      marker.querySelector('b').textContent = i < index ? '✓' : i + 1;
      if (i === index) marker.setAttribute('aria-current', 'step');
      else marker.removeAttribute('aria-current');
    });
    back.hidden = !index;
    next.hidden = index === steps.length - 1;
    send.hidden = !next.hidden;
    progress.textContent = 'Étape ' + (index + 1) + ' sur ' + steps.length;
    if (focus) steps[index].querySelector('h2').focus();
  }

  function updateSubject() {
    const teacher = fields.fonction.value === 'professeur';
    fields.matiere.closest('.field').hidden = !teacher;
    fields.matiere.disabled = !teacher;
    fields.matiere.required = teacher;
  }

  function message(field) {
    const value = field.value.trim();
    if (field.disabled) return '';
    if (field.required && !value) return 'Ce champ est obligatoire.';
    if (!value) return '';
    if (field.validity.typeMismatch) return 'Saisissez une adresse e-mail valide.';
    if (field.validity.rangeOverflow) return 'La date de naissance ne peut pas être dans le futur.';
    if (field.name.startsWith('telephone')) {
      const digits = value.replace(/\D/g, '');
      if (!/^[+\d ().-]+$/.test(value) || digits.length < 8 || digits.length > 15)
        return 'Indiquez un numéro de 8 à 15 chiffres.';
      if (field.name === 'telephone_confirmation' && digits !== fields.telephone.value.replace(/\D/g, ''))
        return 'Les numéros sont différents.';
    }
    if (field.name === 'email_confirmation' && value.toLowerCase() !== fields.email.value.trim().toLowerCase())
      return 'Les adresses e-mail sont différentes.';
    if (field.name === 'login' && !/^[a-zA-Z0-9@.+_-]+$/.test(value)) return 'Utilisez les caractères indiqués ci-dessus.';
    if (field.name === 'password' && (value.length < 8 || /^\d+$/.test(value)))
      return 'Utilisez au moins 8 caractères et évitez un mot de passe entièrement numérique.';
    if (field.name === 'password_confirmation' && field.value !== fields.password.value)
      return 'Les mots de passe sont différents.';
    return '';
  }

  function check(field) {
    const error = message(field);
    document.getElementById('error_' + field.name).textContent = error;
    field.setAttribute('aria-invalid', String(!!error));
    return !error;
  }

  function validate(step) {
    const invalid = controls.filter(f => step.contains(f) && !check(f));
    if (!invalid.length) return true;
    if (step.hidden) show(steps.indexOf(step), false);
    invalid[0].focus();
    return false;
  }

  fields.fonction.addEventListener('change', updateSubject);
  updateSubject();
  for (const field of controls) {
    if (document.getElementById('error_' + field.name).textContent.trim()) field.setAttribute('aria-invalid', 'true');
    field.addEventListener('blur', () => check(field));
    field.addEventListener('input', () => {
      if (field.getAttribute('aria-invalid') === 'true' || field.name.endsWith('_confirmation')) check(field);
      const repeat = fields[field.name + '_confirmation'];
      if (repeat && repeat.value) check(repeat);
    });
  }
  for (const toggle of form.querySelectorAll('.reveal')) {
    toggle.hidden = false;
    toggle.addEventListener('click', () => {
      const password = document.getElementById(toggle.getAttribute('aria-controls'));
      const visible = password.type === 'password';
      password.type = visible ? 'text' : 'password';
      toggle.setAttribute('aria-pressed', String(visible));
      toggle.setAttribute('aria-label', visible ? 'Masquer le mot de passe' : 'Afficher le mot de passe');
      toggle.querySelector('i').className = visible ? 'fas fa-eye-slash' : 'fas fa-eye';
    });
  }
  back.addEventListener('click', () => show(current - 1));
  next.addEventListener('click', () => {
    if (validate(steps[current])) show(current + 1);
  });
  form.addEventListener('submit', event => {
    if (current < steps.length - 1) {
      event.preventDefault();
      next.click();
    } else if (!steps.every(validate)) {
      event.preventDefault();
    } else {
      send.disabled = true;
      send.textContent = 'Envoi en cours…';
    }
  });
  window.addEventListener('pageshow', () => {
    send.disabled = false;
    send.textContent = 'Demander mon accès';
    updateSubject();
  });
  form.noValidate = true;
  const first = steps.findIndex(step => step.querySelector('[aria-invalid=true]:not(:disabled)'));
  show(Math.max(0, first), false);
})();
