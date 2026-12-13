// Les formulaires Django restent utilisables sans JavaScript.
(() => {
  const shortcuts = document.getElementById('schoolShortcuts');
  const toggle = document.querySelector('[aria-controls="schoolShortcuts"]');
  if (shortcuts && toggle) {
    const links = Array.from(shortcuts.querySelectorAll('a[href]'));
    const updateShortcuts = () => {
      const columns = getComputedStyle(shortcuts).gridTemplateColumns.split(' ').length;
      const limit = Math.max(6, columns * 2);
      const expanded = toggle.getAttribute('aria-expanded') === 'true';
      toggle.hidden = links.length <= limit;
      toggle.textContent = expanded ? 'Réduire' : 'Tout afficher (' + links.length + ')';
      links.forEach((link, index) => link.hidden = !expanded && index >= limit);
    };
    toggle.addEventListener('click', () => {
      toggle.setAttribute('aria-expanded', toggle.getAttribute('aria-expanded') !== 'true');
      updateShortcuts();
    });
    updateShortcuts();
    if (window.ResizeObserver) new ResizeObserver(updateShortcuts).observe(shortcuts);
    else window.addEventListener('resize', updateShortcuts);
  }
  document.querySelectorAll('main table').forEach(table => {
    if (table.closest('.table-responsive,.table-scroll,.dataTables_wrapper,.table-container') ||
        table.matches('[data-datatable],.dataTable') || table.parentElement.closest('table')) return;
    const wrapper = document.createElement('div');
    wrapper.className = 'table-scroll';
    wrapper.setAttribute('role', 'region');
    wrapper.setAttribute('aria-label', table.caption?.textContent.trim() || 'Tableau défilant');
    table.before(wrapper);
    wrapper.append(table);
  });
  // Seuls les tableaux qui défilent nécessitent un arrêt au clavier.
  if (window.ResizeObserver) {
    const observer = new ResizeObserver(entries => {
      entries.forEach(({target}) => {
        const region = target.closest('.table-scroll,.table-responsive');
        if (!region || region.matches('[tabindex]:not([data-scroll-focus])')) return;
        if (region.scrollWidth > region.clientWidth) {
          region.tabIndex = 0;
          region.dataset.scrollFocus = 'true';
        } else {
          region.removeAttribute('tabindex');
          delete region.dataset.scrollFocus;
        }
      });
    });
    document.querySelectorAll('main :is(.table-scroll,.table-responsive)').forEach(region => {
      observer.observe(region);
      region.querySelectorAll(':scope > table').forEach(table => observer.observe(table));
    });
  } else {
    document.querySelectorAll('main .table-scroll').forEach(region => region.tabIndex = 0);
  }
  document.querySelectorAll('form label:not([for])').forEach((label, index) => {
    const field = label.nextElementSibling;
    if (field?.matches('input:not([type=hidden]),textarea,select')) {
      if (!field.id) field.id = 'field-label-' + index;
      label.htmlFor = field.id;
    }
  });
  document.querySelectorAll('form .errorlist').forEach((errors, index) => {
    errors.setAttribute('role', 'alert');
    const field = [errors.previousElementSibling, errors.nextElementSibling,
      errors.parentElement.previousElementSibling].find(el => el?.matches('input,select,textarea'));
    if (!field) return;
    if (!errors.id) errors.id = 'field-error-' + index;
    field.setAttribute('aria-invalid', 'true');
    field.setAttribute('aria-describedby', [field.getAttribute('aria-describedby'), errors.id].filter(Boolean).join(' '));
  });
  document.querySelectorAll('.finance-nav a,.saas-nav-link.active').forEach(link => {
    if (location.pathname === link.pathname) link.setAttribute('aria-current', 'page');
  });
})();
