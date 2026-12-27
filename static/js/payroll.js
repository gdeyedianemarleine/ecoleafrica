(function () {
  'use strict';
  var root = document.querySelector('.pay');
  if (!root) return;
  var $ = function (s, r) { return (r || root).querySelector(s); };
  var all = function (s, r) { return Array.from((r || root).querySelectorAll(s)); };
  var token = function () { return $('[name=csrfmiddlewaretoken]').value; };
  var format = function (n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, '\u202f'); };

  // Mode sombre, mémorisé sur cet appareil.
  var mode = $('[data-toggle-mode]');
  function setMode(dark) {
    root.dataset.mode = dark ? 'dark' : 'light';

    mode.textContent = dark ? 'Mode clair' : 'Mode sombre';
  }
  try { setMode(localStorage.getItem('paie-mode') === 'dark'); } catch (e) { /* stockage refusé */ }
  mode.addEventListener('click', function () {
    var dark = root.dataset.mode !== 'dark';
    setMode(dark);
    try { localStorage.setItem('paie-mode', dark ? 'dark' : 'light'); } catch (e) { /* stockage refusé */ }
  });

  // Messages.
  function toast(text, error) {
    var box = document.createElement('div');
    box.className = 'toast2' + (error ? ' error' : '');
    box.setAttribute('role', error ? 'alert' : 'status');
    var p = document.createElement('span');
    p.textContent = text;
    box.append(p);
    $('.toasts').append(box);
    dismiss(box, error);
  }
  function dismiss(box, error) {
    var close = document.createElement('button');
    close.type = 'button';
    close.setAttribute('aria-label', 'Fermer le message');
    close.textContent = '×';
    close.addEventListener('click', function () { box.remove(); });
    box.append(close);
    if (!error) setTimeout(function () { if (!box.matches(':hover,:focus-within')) box.remove(); }, 7000);
  }
  all('.toast2').forEach(function (b) { dismiss(b, b.classList.contains('error')); });

  // Confirmation des actions sensibles, puis état de chargement.
  var ask = $('#pay-confirm'), pending = null;
  document.addEventListener('submit', function (event) {
    var form = event.target;
    if (!root.contains(form) || form.method === 'dialog') return;
    var button = event.submitter, text = (button && button.dataset.confirm) || form.dataset.confirm;
    if (text && !form.dataset.sure) {
      event.preventDefault();
      pending = { form: form, button: button };
      $('p', ask).textContent = text;
      $('[value=yes]', ask).textContent = button ? button.textContent.trim() : 'Confirmer';
      ask.showModal();
      return;
    }
    delete form.dataset.sure;
    if (form.method === 'post' && button) setTimeout(function () {
      button.disabled = true;
      button.dataset.label = button.textContent;
      button.textContent = 'Traitement…';
    });
  });
  ask.addEventListener('close', function () {
    if (ask.returnValue === 'yes' && pending) {
      pending.form.dataset.sure = '1';
      pending.form.requestSubmit(pending.button);
    }
    ask.returnValue = '';
    pending = null;
  });
  window.addEventListener('pageshow', function () {
    all('button[data-label]').forEach(function (b) { b.disabled = false; b.textContent = b.dataset.label; });
  });

  // Onglets : l’adresse garde l’onglet ouvert.
  var tabs = all('.tabs [role=tab]');
  function open(tab, focus) {
    tabs.forEach(function (t) {
      var on = t === tab;
      t.setAttribute('aria-selected', on);
      t.tabIndex = on ? 0 : -1;
      document.getElementById(t.getAttribute('aria-controls')).hidden = !on;
    });
    if (focus) tab.focus();
  }
  if (tabs.length) {
    tabs.forEach(function (t, i) {
      t.addEventListener('click', function () { open(t); history.replaceState(null, '', '#' + t.getAttribute('aria-controls')); });
      t.addEventListener('keydown', function (e) {
        var step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
        if (step) open(tabs[(i + step + tabs.length) % tabs.length], true);
      });
    });
    open(tabs.find(function (t) { return '#' + t.getAttribute('aria-controls') === location.hash; }) || tabs[0]);
  }

  // Cases « tout sélectionner ».
  all('[data-check-all]').forEach(function (box) {
    box.addEventListener('change', function () {
      all(box.dataset.checkAll).forEach(function (c) {
        if (!c.disabled && !c.closest('tr').hidden) { c.checked = box.checked; c.dispatchEvent(new Event('change', { bubbles: true })); }
      });
    });
  });

  // Aperçu PDF.
  var viewer = $('#pay-pdf');
  all('[data-pdf]').forEach(function (link) {
    link.addEventListener('click', function (e) {
      if (window.innerWidth < 700 || e.ctrlKey || e.metaKey) return;
      e.preventDefault();
      $('iframe', viewer).src = link.href;
      $('a', viewer).href = link.href;
      viewer.showModal();
    });
  });

  // Traitement par lots, reprise automatique après une coupure passagère.
  var job = $('[data-job]');
  if (job) {
    var failures = 0;
    (function step() {
      fetch(job.dataset.job, { method: 'POST', headers: { 'X-CSRFToken': token(), 'X-Requested-With': 'XMLHttpRequest' } })
        .then(function (r) { if (!r.ok) throw r.status; return r.json(); })
        .then(function (d) {
          failures = 0;
          var percent = d.total ? Math.round(d.done * 100 / d.total) : 100;
          $('.meter span', job).style.width = percent + '%';
          $('.meter', job).setAttribute('aria-valuenow', percent);
          $('[data-count]', job).textContent = d.done + ' sur ' + d.total + ' (' + percent + ' %)';
          if (d.finished) location.reload(); else step();
        })
        .catch(function (status) {
          failures += 1;
          if (failures < 4 && status !== 403) { setTimeout(step, 1500 * failures); return; }
          $('[data-count]', job).textContent = 'Traitement interrompu. Les bulletins déjà traités sont conservés.';
          var again = $('[data-retry]', job);
          again.hidden = false;
          again.onclick = function () { again.hidden = true; failures = 0; step(); };
        });
    })();
  }

  // Tableur de configuration collective.
  var sheet = $('#pay-sheet');
  if (sheet) {
    var body = $('tbody', sheet), save = $('#sheet-save'), check = $('#sheet-check'), status = $('#sheet-status');
    var effective = $('#sheet-date'), reason = $('#sheet-reason'), dirty = false;
    var clean = function (t) { return t.replace(/[\s\u202f\u00a0]/g, '').replace(/(FCFA|XOF)$/i, ''); };
    var mark = function (cell) {
      var value = clean(cell.textContent) || '0', good = /^\d{1,9}$/.test(value);
      cell.classList.toggle('invalid', !good);
      cell.classList.toggle('changed', good && Number(value) !== Number(cell.dataset.old));
      if (good) cell.textContent = format(Number(value));
      count();
    };
    var count = function () {
      var changed = all('.changed', body).length, wrong = all('.invalid', body).length;
      dirty = changed > 0;
      save.disabled = true;
      check.disabled = !changed || wrong > 0;
      status.textContent = wrong ? wrong + ' cellule(s) à corriger' : changed ? changed + ' cellule(s) modifiée(s)' : 'Aucune modification';
    };
    body.addEventListener('focusin', function (e) {
      if (!e.target.matches('[contenteditable]')) return;
      e.target.textContent = clean(e.target.textContent);
      getSelection().selectAllChildren(e.target);
    });
    body.addEventListener('focusout', function (e) { if (e.target.matches('[contenteditable]')) mark(e.target); });
    var rows = function () { return all('tr', body).filter(function (r) { return !r.hidden; }); };
    var move = function (cell, down, right) {
      var list = rows(), r = list.indexOf(cell.parentNode) + down, cells = all('[contenteditable]', cell.parentNode);
      var c = cells.indexOf(cell) + right, target = list[r] && all('[contenteditable]', list[r])[c];
      if (target) target.focus();
    };
    body.addEventListener('keydown', function (e) {
      if (!e.target.matches('[contenteditable]')) return;
      if (e.key === 'Enter') { e.preventDefault(); move(e.target, e.shiftKey ? -1 : 1, 0); }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); move(e.target, e.key === 'ArrowDown' ? 1 : -1, 0); }
      if (e.key === 'Escape') { e.target.textContent = e.target.dataset.old; e.target.blur(); }
    });
    body.addEventListener('paste', function (e) {
      if (!e.target.closest('[contenteditable]')) return;
      e.preventDefault();
      var first = e.target.closest('[contenteditable]'), list = rows(), top = list.indexOf(first.parentNode);
      var left = all('[contenteditable]', first.parentNode).indexOf(first), lost = 0;
      e.clipboardData.getData('text/plain').replace(/\r?\n$/, '').split(/\r?\n/).forEach(function (line, y) {
        line.split('\t').forEach(function (value, x) {
          var cell = list[top + y] && all('[contenteditable]', list[top + y])[left + x];
          if (!cell) { lost += 1; return; }
          cell.textContent = value.trim();
          mark(cell);
        });
      });
      if (lost) toast(lost + ' valeur(s) collée(s) hors du tableau, ignorée(s).', true);
    });
    var filter = function () {
      var q = $('#sheet-search').value.toLocaleLowerCase(), f = $('#sheet-function').value, s = $('#sheet-state').value;
      all('tr', body).forEach(function (r) {
        r.hidden = !((!q || r.dataset.search.toLocaleLowerCase().includes(q)) && (!f || r.dataset.function === f) && (!s || r.dataset.state === s));
        if (r.hidden) { var c = $('input[type=checkbox]', r); if (c) c.checked = false; }
      });
      picked();
    };
    all('#sheet-search,#sheet-function,#sheet-state').forEach(function (i) { i.addEventListener('input', filter); });
    all('th button', sheet).forEach(function (b) {
      b.addEventListener('click', function () {
        var th = b.closest('th'), index = Array.from(th.parentNode.children).indexOf(th), up = th.getAttribute('aria-sort') !== 'ascending';
        all('th', sheet).forEach(function (h) { h.removeAttribute('aria-sort'); });
        th.setAttribute('aria-sort', up ? 'ascending' : 'descending');
        var numeric = th.classList.contains('n');
        all('tr', body).sort(function (a, z) {
          var x = a.children[index].textContent.trim(), y = z.children[index].textContent.trim();
          return (numeric ? Number(clean(x)) - Number(clean(y)) : x.localeCompare(y, 'fr')) * (up ? 1 : -1);
        }).forEach(function (r) { body.append(r); });
      });
    });
    var picked = function () {
      var n = all('[name=staff]:checked', body).length;
      all('[data-picked]').forEach(function (e) { e.textContent = n + ' salarié(s) sélectionné(s)'; });
    };
    body.addEventListener('change', picked);
    var send = function (commit) {
      var data = all('tr', body).map(function (r) {
        var out = { matricule: r.dataset.matricule }, any = false;
        all('.changed', r).forEach(function (c) { out[c.dataset.key] = clean(c.textContent); any = true; });
        return any ? out : null;
      }).filter(Boolean);
      check.disabled = save.disabled = true;
      status.textContent = commit ? 'Enregistrement…' : 'Contrôle…';
      return fetch(sheet.dataset.url, {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token() },
        body: JSON.stringify({ rows: data, commit: commit, effective_from: effective.value, reason: reason.value })
      }).then(function (r) {
        return r.json().catch(function () { return { error: 'Action refusée. Rechargez la page.' }; }).then(function (d) { if (!r.ok) throw d.error; return d; });
      }).catch(function (e) {
        throw typeof e === 'string' ? e : 'Connexion interrompue. Vos modifications sont encore à l’écran : réessayez.';
      });
    };
    var fail = function (e) { toast(e, true); count(); };
    check.addEventListener('click', function () {
      send(false).then(function (d) {
        var out = $('#sheet-preview tbody');
        out.textContent = '';
        d.rows.forEach(function (r) {
          var tr = document.createElement('tr');
          [r.matricule, r.name, r.changes.join(' · '), r.gross === null ? '—' : format(r.gross), r.net === null ? '—' : format(r.net),
            r.errors.join(' ') || 'Prêt'].forEach(function (v, i) {
            var td = document.createElement('td');
            td.textContent = v;
            if (i === 3 || i === 4) td.className = 'n';
            if (i === 5 && r.errors.length) td.className = 'wrong';
            tr.append(td);
          });
          out.append(tr);
        });
        $('#sheet-preview').hidden = false;
        count();
        save.disabled = d.errors > 0;
        status.textContent = d.errors ? d.errors + ' ligne(s) en erreur' : 'Contrôle réussi. Vous pouvez enregistrer.';
        $('#sheet-preview').scrollIntoView({ block: 'nearest' });
      }).catch(fail);
    });
    save.addEventListener('click', function () { send(true).then(function () { dirty = false; location.reload(); }).catch(fail); });
    all('#sheet-date,#sheet-reason').forEach(function (i) { i.addEventListener('input', count); });
    window.addEventListener('beforeunload', function (e) { if (dirty) e.preventDefault(); });
    count();
  }

  // Raccourcis : / recherche, Ctrl+S contrôle ou enregistre le tableur.
  document.addEventListener('keydown', function (e) {
    if (e.key === '/' && !e.target.matches('input,textarea,select,[contenteditable]')) {
      var search = $('input[type=search]');
      if (search) { e.preventDefault(); search.focus(); }
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && sheet) {
      e.preventDefault();
      if (document.activeElement) document.activeElement.blur();
      var target = $('#sheet-save').disabled ? $('#sheet-check') : $('#sheet-save');
      if (!target.disabled) target.click();
    }
  });
})();
