// Les formulaires Django restent utilisables sans JavaScript.
(() => {
  document.querySelectorAll('main table').forEach(table => {
    if (table.closest('.table-responsive,.table-scroll,.dataTables_wrapper,.table-container') ||
        table.matches('[data-datatable],.dataTable') || table.parentElement.closest('table')) return;
    const wrapper = document.createElement('div');
    wrapper.className = 'table-scroll';
    wrapper.tabIndex = 0;
    wrapper.setAttribute('role', 'region');
    wrapper.setAttribute('aria-label', table.caption?.textContent.trim() || 'Tableau défilant');
    table.before(wrapper);
    wrapper.append(table);
  });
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
