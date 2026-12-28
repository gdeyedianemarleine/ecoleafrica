/*!
 * ÉCOLE PRO AFRICA — ecole-ui.js
 * Interactions dynamiques & UX institutionnelle (Vanilla JS, zéro dépendance)
 * Compatible Bootstrap 4 + Tailwind CSS
 */
(function (window, document) {
  "use strict";

  // Évite une double initialisation si le script est inclus deux fois
  if (window.__epaUiInitialized) {
    return;
  }
  window.__epaUiInitialized = true;

  /* ========================================================================
   * Utilitaires internes
   * ======================================================================== */

  function pad2(n) {
    return n < 10 ? "0" + n : String(n);
  }

  /**
   * Normalise une chaîne pour la recherche (minuscules, sans accents).
   */
  function normalizeText(str) {
    if (!str) return "";
    var s = String(str).trim().toLowerCase();
    if (typeof s.normalize === "function") {
      s = s.normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    }
    return s;
  }

  /**
   * Injecte une seule fois les styles autonomes pour les composants dynamiques
   * (palette Ctrl+K, toasts, backdrop mobile, spinner bouton).
   */
  function ensureBaseStyles() {
    if (document.getElementById("epa-ui-styles")) return;

    var css = [
      /* Palette de commande Ctrl+K */
      "#epaCmdPalette {",
      "  position: fixed; inset: 0; z-index: 10900;",
      "  display: none; align-items: flex-start; justify-content: center;",
      "  padding: 10vh 16px 16px;",
      "  background: rgba(6, 27, 68, 0.55);",
      "  backdrop-filter: blur(4px); -webkit-backdrop-filter: blur(4px);",
      "  font-family: 'Roboto', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;",
      "}",
      "#epaCmdPalette.epa-open { display: flex; }",
      "#epaCmdPalette .epa-cmd-dialog {",
      "  width: 100%; max-width: 580px; background: #FFFFFF;",
      "  border-radius: 14px; border: 1px solid #E2E8F0;",
      "  box-shadow: 0 24px 60px rgba(6, 27, 68, 0.30);",
      "  overflow: hidden; animation: epaCmdIn 0.16s ease-out;",
      "}",
      "@keyframes epaCmdIn {",
      "  from { opacity: 0; transform: translateY(-10px) scale(0.98); }",
      "  to   { opacity: 1; transform: translateY(0) scale(1); }",
      "}",
      "#epaCmdPalette .epa-cmd-header {",
      "  display: flex; align-items: center; gap: 10px;",
      "  padding: 14px 16px; border-bottom: 1px solid #E2E8F0;",
      "  background: #F8FAFC;",
      "}",
      "#epaCmdPalette .epa-cmd-search-icon {",
      "  color: #64748B; font-size: 16px; flex-shrink: 0; line-height: 1;",
      "}",
      "#epaCmdPalette .epa-cmd-input {",
      "  flex: 1; border: 0; outline: none; background: transparent;",
      "  font-size: 15px; color: #0F172A; padding: 2px 0;",
      "}",
      "#epaCmdPalette .epa-cmd-input::placeholder { color: #94A3B8; }",
      "#epaCmdPalette .epa-cmd-esc {",
      "  font-size: 11px; font-weight: 700; color: #64748B;",
      "  background: #FFFFFF; border: 1px solid #CBD5E1;",
      "  border-radius: 6px; padding: 2px 7px; cursor: pointer;",
      "}",
      "#epaCmdPalette .epa-cmd-list {",
      "  max-height: 360px; overflow-y: auto; padding: 8px; margin: 0; list-style: none;",
      "}",
      "#epaCmdPalette .epa-cmd-item {",
      "  display: flex; align-items: center; justify-content: space-between; gap: 12px;",
      "  padding: 10px 12px; border-radius: 10px; cursor: pointer;",
      "  color: #0F172A; text-decoration: none; transition: background 0.12s ease;",
      "}",
      "#epaCmdPalette .epa-cmd-item:hover,",
      "#epaCmdPalette .epa-cmd-item.epa-active {",
      "  background: #EFF6FF; color: #0A2463;",
      "}",
      "#epaCmdPalette .epa-cmd-item.epa-active {",
      "  box-shadow: inset 3px 0 0 #1D63ED;",
      "}",
      "#epaCmdPalette .epa-cmd-item-main {",
      "  display: flex; align-items: center; gap: 10px; min-width: 0;",
      "}",
      "#epaCmdPalette .epa-cmd-item-icon {",
      "  width: 30px; height: 30px; border-radius: 8px;",
      "  background: #E2E8F0; color: #0A2463;",
      "  display: inline-flex; align-items: center; justify-content: center;",
      "  font-size: 13px; flex-shrink: 0;",
      "}",
      "#epaCmdPalette .epa-cmd-item.epa-active .epa-cmd-item-icon {",
      "  background: #1D63ED; color: #FFFFFF;",
      "}",
      "#epaCmdPalette .epa-cmd-item-title {",
      "  font-size: 14px; font-weight: 600; white-space: nowrap;",
      "  overflow: hidden; text-overflow: ellipsis;",
      "}",
      "#epaCmdPalette .epa-cmd-item-cat {",
      "  font-size: 11px; font-weight: 600; color: #64748B;",
      "  background: #F1F5F9; padding: 2px 8px; border-radius: 999px; flex-shrink: 0;",
      "}",
      "#epaCmdPalette .epa-cmd-empty {",
      "  padding: 28px 16px; text-align: center; color: #64748B; font-size: 13.5px;",
      "}",
      "#epaCmdPalette .epa-cmd-footer {",
      "  display: flex; align-items: center; justify-content: space-between; gap: 12px;",
      "  padding: 9px 16px; border-top: 1px solid #E2E8F0;",
      "  background: #F8FAFC; font-size: 11.5px; color: #64748B;",
      "}",
      "#epaCmdPalette .epa-cmd-kbd {",
      "  display: inline-block; padding: 1px 5px; border-radius: 4px;",
      "  border: 1px solid #CBD5E1; background: #FFFFFF;",
      "  font-size: 10.5px; font-weight: 700; color: #334155; margin: 0 2px;",
      "}",

      /* Toasts flottants */
      "#epaToastContainer {",
      "  position: fixed; top: 20px; right: 20px; z-index: 11000;",
      "  display: flex; flex-direction: column; gap: 10px;",
      "  max-width: 380px; width: calc(100vw - 32px); pointer-events: none;",
      "  font-family: 'Roboto', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;",
      "}",
      ".epa-toast {",
      "  pointer-events: auto; display: flex; align-items: flex-start; gap: 10px;",
      "  padding: 13px 14px; border-radius: 12px; background: #FFFFFF;",
      "  color: #0F172A; border: 1px solid #E2E8F0; border-left: 4px solid #1D63ED;",
      "  box-shadow: 0 12px 30px rgba(6, 27, 68, 0.16);",
      "  font-size: 13.5px; line-height: 1.45;",
      "  opacity: 0; transform: translateX(24px);",
      "  transition: opacity 0.22s ease, transform 0.22s ease;",
      "}",
      ".epa-toast.epa-toast-show { opacity: 1; transform: translateX(0); }",
      ".epa-toast.epa-toast-hide { opacity: 0; transform: translateX(24px); }",
      ".epa-toast-success { border-left-color: #059669; }",
      ".epa-toast-info    { border-left-color: #1D63ED; }",
      ".epa-toast-warning { border-left-color: #D97706; }",
      ".epa-toast-error   { border-left-color: #DC2626; }",
      ".epa-toast-badge {",
      "  width: 22px; height: 22px; border-radius: 50%; flex-shrink: 0;",
      "  display: inline-flex; align-items: center; justify-content: center;",
      "  font-size: 12px; font-weight: 800; color: #FFFFFF; margin-top: 1px;",
      "}",
      ".epa-toast-success .epa-toast-badge { background: #059669; }",
      ".epa-toast-info    .epa-toast-badge { background: #1D63ED; }",
      ".epa-toast-warning .epa-toast-badge { background: #D97706; }",
      ".epa-toast-error   .epa-toast-badge { background: #DC2626; }",
      ".epa-toast-msg { flex: 1; word-break: break-word; font-weight: 500; }",
      ".epa-toast-close {",
      "  border: 0; background: transparent; color: #94A3B8; cursor: pointer;",
      "  font-size: 18px; line-height: 1; padding: 0 2px; flex-shrink: 0;",
      "}",
      ".epa-toast-close:hover { color: #0F172A; }",

      /* Backdrop mobile sidebar */
      ".epa-sidebar-backdrop {",
      "  position: fixed; inset: 0; background: rgba(6, 27, 68, 0.48);",
      "  backdrop-filter: blur(2px); -webkit-backdrop-filter: blur(2px);",
      "  z-index: 999; opacity: 0; visibility: hidden;",
      "  transition: opacity 0.2s ease, visibility 0.2s ease;",
      "}",
      ".epa-sidebar-backdrop.epa-visible { opacity: 1; visibility: visible; }",

      /* Spinner léger pour anti double-soumission */
      ".epa-btn-spinner {",
      "  display: inline-block; width: 14px; height: 14px; margin-right: 7px;",
      "  border: 2px solid currentColor; border-right-color: transparent;",
      "  border-radius: 50%; vertical-align: -2px;",
      "  animation: epaSpin 0.65s linear infinite;",
      "}",
      "@keyframes epaSpin { to { transform: rotate(360deg); } }"
    ].join("\n");

    var style = document.createElement("style");
    style.id = "epa-ui-styles";
    style.type = "text/css";
    style.appendChild(document.createTextNode(css));
    (document.head || document.documentElement).appendChild(style);
  }

  /* ========================================================================
   * 1. Horloge & Date temps réel (#epaLiveDate, #epaLiveTime)
   * ======================================================================== */

  var JOURS_FR = [
    "Dimanche",
    "Lundi",
    "Mardi",
    "Mercredi",
    "Jeudi",
    "Vendredi",
    "Samedi"
  ];

  var MOIS_FR = [
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre"
  ];

  function initLiveClock() {
    var dateEl = document.getElementById("epaLiveDate");
    var timeEl = document.getElementById("epaLiveTime");
    if (!dateEl && !timeEl) return;

    function tick() {
      var now = new Date();
      if (dateEl) {
        var formattedDate =
          JOURS_FR[now.getDay()] +
          " " +
          now.getDate() +
          " " +
          MOIS_FR[now.getMonth()] +
          " " +
          now.getFullYear();
        if (dateEl.textContent !== formattedDate) {
          dateEl.textContent = formattedDate;
        }
      }
      if (timeEl) {
        timeEl.textContent =
          pad2(now.getHours()) +
          ":" +
          pad2(now.getMinutes()) +
          ":" +
          pad2(now.getSeconds());
      }
    }

    tick();
    window.setInterval(tick, 1000);
  }

  /* ========================================================================
   * 2. Palette de Recherche Rapide Globale (Ctrl+K / #epaOpenCmdBtn)
   * ======================================================================== */

  function initCommandPalette() {
    var paletteEl = null;
    var inputEl = null;
    var listEl = null;
    var allItems = [];
    var filteredItems = [];
    var selectedIndex = 0;
    var lastFocused = null;
    var isOpen = false;

    /**
     * Collecte dynamiquement tous les liens valides du menu latéral.
     */
    function collectSidebarLinks() {
      var links = document.querySelectorAll(".sidebar-menu a.sidebar-link");
      var items = [];
      var seen = Object.create(null);

      for (var i = 0; i < links.length; i++) {
        var a = links[i];
        var rawHref = (a.getAttribute("href") || "").trim();
        if (
          !rawHref ||
          rawHref === "#" ||
          rawHref.toLowerCase().indexOf("javascript:") === 0
        ) {
          continue;
        }

        // Extraction du libellé propre
        var titleNode = a.querySelector(".title, .nav-label, span:not(.icon-holder):not(.arrow)");
        var label = (titleNode ? titleNode.textContent : a.textContent || "")
          .replace(/\s+/g, " ")
          .trim();
        if (!label) continue;

        // Détection éventuelle du groupe parent (dropdown)
        var category = "";
        var dropdownLi = a.closest ? a.closest("li.dropdown") : null;
        if (dropdownLi) {
          var parentLink = dropdownLi.querySelector(":scope > a");
          if (parentLink && parentLink !== a) {
            var parentTitle = parentLink.querySelector(".title, .nav-label");
            category = (parentTitle ? parentTitle.textContent : parentLink.textContent || "")
              .replace(/\s+/g, " ")
              .trim();
          }
        }

        // Classe d'icône FontAwesome / Themify si présente
        var iconEl = a.querySelector("i");
        var iconClass = iconEl ? iconEl.className : "";

        var key = rawHref + "::" + label.toLowerCase();
        if (seen[key]) continue;
        seen[key] = true;

        items.push({
          label: label,
          href: rawHref,
          category: category,
          iconClass: iconClass,
          searchText: normalizeText(label + " " + category + " " + rawHref)
        });
      }

      return items;
    }

    function ensurePaletteDom() {
      ensureBaseStyles();
      paletteEl = document.getElementById("epaCmdPalette");

      if (!paletteEl) {
        paletteEl = document.createElement("div");
        paletteEl.id = "epaCmdPalette";
        paletteEl.setAttribute("role", "dialog");
        paletteEl.setAttribute("aria-modal", "true");
        paletteEl.setAttribute("aria-label", "Recherche rapide de modules");

        paletteEl.innerHTML =
          '<div class="epa-cmd-dialog">' +
            '<div class="epa-cmd-header">' +
              '<span class="epa-cmd-search-icon" aria-hidden="true">&#128269;</span>' +
              '<input type="text" class="epa-cmd-input" placeholder="Rechercher un module, une page, un menu..." autocomplete="off" spellcheck="false" />' +
              '<button type="button" class="epa-cmd-esc" title="Fermer (Échap)">ESC</button>' +
            '</div>' +
            '<ul class="epa-cmd-list" role="listbox"></ul>' +
            '<div class="epa-cmd-footer">' +
              '<span><kbd class="epa-cmd-kbd">&uarr;</kbd><kbd class="epa-cmd-kbd">&darr;</kbd> Naviguer</span>' +
              '<span><kbd class="epa-cmd-kbd">Entrée</kbd> Ouvrir &bull; <kbd class="epa-cmd-kbd">Échap</kbd> Fermer</span>' +
            '</div>' +
          '</div>';

        document.body.appendChild(paletteEl);
      }

      inputEl = paletteEl.querySelector(".epa-cmd-input, input[type='text'], input[type='search']");
      listEl = paletteEl.querySelector(".epa-cmd-list, ul");

      // Liaison des événements une seule fois sur la palette
      if (!paletteEl.dataset.epaBound) {
        paletteEl.dataset.epaBound = "1";

        paletteEl.addEventListener("click", function (e) {
          if (e.target === paletteEl) {
            closePalette();
          }
        });

        var escBtn = paletteEl.querySelector(".epa-cmd-esc");
        if (escBtn) {
          escBtn.addEventListener("click", closePalette);
        }

        if (inputEl) {
          inputEl.addEventListener("input", function () {
            filterItems(inputEl.value);
          });

          inputEl.addEventListener("keydown", function (e) {
            if (e.key === "ArrowDown") {
              e.preventDefault();
              if (filteredItems.length > 0) {
                selectedIndex = (selectedIndex + 1) % filteredItems.length;
                updateActiveItem();
              }
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              if (filteredItems.length > 0) {
                selectedIndex =
                  (selectedIndex - 1 + filteredItems.length) % filteredItems.length;
                updateActiveItem();
              }
            } else if (e.key === "Enter") {
              if (filteredItems.length > 0 && filteredItems[selectedIndex]) {
                e.preventDefault();
                openSelectedItem(filteredItems[selectedIndex]);
              } else if (listEl && listEl.querySelector("a.epa-cmd-item")) {
                e.preventDefault();
                openSelectedItem(listEl.querySelector("a.epa-cmd-item"));
              }
            } else if (e.key === "Escape") {
              e.preventDefault();
              closePalette();
            }
          });
        }
      }
    }

    function openSelectedItem(item) {
      if (!item || !item.href) return;
      closePalette();
      window.location.href = item.href;
    }

    function updateActiveItem() {
      if (!listEl) return;
      var nodes = listEl.querySelectorAll(".epa-cmd-item");
      for (var i = 0; i < nodes.length; i++) {
        var active = i === selectedIndex;
        nodes[i].classList.toggle("epa-active", active);
        nodes[i].setAttribute("aria-selected", active ? "true" : "false");
        if (active && typeof nodes[i].scrollIntoView === "function") {
          nodes[i].scrollIntoView({ block: "nearest" });
        }
      }
    }

    function renderList() {
      if (!listEl) return;
      listEl.innerHTML = "";

      if (filteredItems.length === 0) {
        var emptyLi = document.createElement("li");
        emptyLi.className = "epa-cmd-empty";
        emptyLi.textContent =
          allItems.length === 0
            ? "Aucun lien de menu disponible sur cette page."
            : "Aucun module ne correspond à votre recherche.";
        listEl.appendChild(emptyLi);
        // La phrase tapée peut être une demande sur les élèves (« 6ème sans photo »).
        var ask = document.querySelector('a[href$="/demander/"]');
        var phrase = inputEl ? inputEl.value.trim() : "";
        if (ask && phrase) {
          var askLi = document.createElement("li");
          var askLink = document.createElement("a");
          askLink.className = "epa-cmd-item epa-active";
          askLink.href = ask.getAttribute("href") + "?q=" + encodeURIComponent(phrase);
          askLink.textContent = "Chercher « " + phrase + " » dans les données de l’école";
          askLi.appendChild(askLink);
          listEl.appendChild(askLi);
        }
        return;
      }

      var frag = document.createDocumentFragment();
      for (var i = 0; i < filteredItems.length; i++) {
        (function (index, item) {
          var li = document.createElement("li");
          li.setAttribute("role", "option");

          var link = document.createElement("a");
          link.className = "epa-cmd-item" + (index === selectedIndex ? " epa-active" : "");
          link.href = item.href;
          link.setAttribute("aria-selected", index === selectedIndex ? "true" : "false");

          var main = document.createElement("span");
          main.className = "epa-cmd-item-main";

          var iconBox = document.createElement("span");
          iconBox.className = "epa-cmd-item-icon";
          if (item.iconClass) {
            var iconI = document.createElement("i");
            iconI.className = item.iconClass;
            iconBox.appendChild(iconI);
          } else {
            iconBox.textContent = "\u2192";
          }

          var titleSpan = document.createElement("span");
          titleSpan.className = "epa-cmd-item-title";
          titleSpan.textContent = item.label;

          main.appendChild(iconBox);
          main.appendChild(titleSpan);
          link.appendChild(main);

          if (item.category) {
            var catSpan = document.createElement("span");
            catSpan.className = "epa-cmd-item-cat";
            catSpan.textContent = item.category;
            link.appendChild(catSpan);
          }

          link.addEventListener("mouseenter", function () {
            selectedIndex = index;
            updateActiveItem();
          });

          link.addEventListener("click", function (e) {
            e.preventDefault();
            openSelectedItem(item);
          });

          li.appendChild(link);
          frag.appendChild(li);
        })(i, filteredItems[i]);
      }

      listEl.appendChild(frag);
    }

    function filterItems(query) {
      var q = normalizeText(query);
      if (!q) {
        filteredItems = allItems.slice();
      } else {
        var terms = q.split(/\s+/).filter(Boolean);
        filteredItems = allItems.filter(function (item) {
          for (var i = 0; i < terms.length; i++) {
            if (item.searchText.indexOf(terms[i]) === -1) {
              return false;
            }
          }
          return true;
        });
      }
      selectedIndex = 0;
      renderList();
    }

    function openPalette() {
      ensurePaletteDom();
      allItems = collectSidebarLinks();
      lastFocused = document.activeElement;
      isOpen = true;

      if (inputEl) {
        inputEl.value = "";
      }
      filterItems("");

      paletteEl.classList.add("epa-open");
      if (inputEl) {
        window.setTimeout(function () {
          inputEl.focus();
        }, 10);
      }
    }

    function closePalette() {
      if (!paletteEl || !isOpen) return;
      isOpen = false;
      paletteEl.classList.remove("epa-open");
      if (lastFocused && typeof lastFocused.focus === "function") {
        try {
          lastFocused.focus();
        } catch (_) {
          // Ignore si l'élément n'est plus focusable
        }
      }
    }

    // Raccourci global Ctrl+K / Cmd+K et Escape
    document.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (isOpen) {
          closePalette();
        } else {
          openPalette();
        }
      } else if (e.key === "Escape" && isOpen) {
        e.preventDefault();
        closePalette();
      }
    });

    // Clic délégué sur #epaOpenCmdBtn (ou attribut data-epa-open-cmd)
    document.addEventListener("click", function (e) {
      var trigger =
        e.target && e.target.closest
          ? e.target.closest("#epaOpenCmdBtn, [data-epa-open-cmd]")
          : null;
      if (trigger) {
        e.preventDefault();
        openPalette();
      }
    });
  }

  /* ========================================================================
   * 3. Toasts flottants dynamiques — window.epaToast(message, type)
   * ======================================================================== */

  var TOAST_META = {
    success: { cls: "epa-toast-success", icon: "\u2713" },
    info: { cls: "epa-toast-info", icon: "i" },
    warning: { cls: "epa-toast-warning", icon: "!" },
    error: { cls: "epa-toast-error", icon: "\u00D7" }
  };

  function getToastContainer() {
    ensureBaseStyles();
    var container = document.getElementById("epaToastContainer");
    if (!container) {
      container = document.createElement("div");
      container.id = "epaToastContainer";
      container.setAttribute("aria-live", "polite");
      container.setAttribute("aria-atomic", "false");
      document.body.appendChild(container);
    }
    return container;
  }

  /**
   * Affiche un toast flottant avec fermeture automatique (4,5 s) et bouton fermer.
   * @param {string} message - Texte du message à afficher.
   * @param {"success"|"info"|"warning"|"error"} [type="info"] - Type visuel du toast.
   */
  function epaToast(message, type) {
    if (message === undefined || message === null || String(message).trim() === "") {
      return null;
    }

    var safeType = TOAST_META[type] ? type : "info";
    var meta = TOAST_META[safeType];
    var container = getToastContainer();

    var toast = document.createElement("div");
    toast.className = "epa-toast " + meta.cls;
    toast.setAttribute("role", safeType === "error" ? "alert" : "status");

    var badge = document.createElement("span");
    badge.className = "epa-toast-badge";
    badge.setAttribute("aria-hidden", "true");
    badge.textContent = meta.icon;

    var msgSpan = document.createElement("span");
    msgSpan.className = "epa-toast-msg";
    msgSpan.textContent = String(message);

    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "epa-toast-close";
    closeBtn.setAttribute("aria-label", "Fermer la notification");
    closeBtn.innerHTML = "&times;";

    toast.appendChild(badge);
    toast.appendChild(msgSpan);
    toast.appendChild(closeBtn);
    container.appendChild(toast);

    var dismissed = false;
    var timerId = null;

    function dismiss() {
      if (dismissed) return;
      dismissed = true;
      if (timerId) {
        window.clearTimeout(timerId);
        timerId = null;
      }
      toast.classList.remove("epa-toast-show");
      toast.classList.add("epa-toast-hide");
      window.setTimeout(function () {
        if (toast.parentNode) {
          toast.parentNode.removeChild(toast);
        }
      }, 240);
    }

    closeBtn.addEventListener("click", dismiss);

    // Déclenche la transition d'entrée
    window.requestAnimationFrame(function () {
      toast.classList.add("epa-toast-show");
    });

    // Fermeture automatique après 4,5 secondes
    timerId = window.setTimeout(dismiss, 4500);

    return toast;
  }

  window.epaToast = epaToast;

  /* ========================================================================
   * 4. Protection anti double-soumission sur les formulaires
   *    (attribut data-no-double-submit)
   * ======================================================================== */

  function lockSubmitButton(btn, customText) {
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");

    if (btn.tagName === "INPUT") {
      if (!btn.dataset.epaOrigValue) {
        btn.dataset.epaOrigValue = btn.value;
      }
      btn.value = customText || "Traitement...";
    } else {
      if (!btn.dataset.epaOrigHtml) {
        btn.dataset.epaOrigHtml = btn.innerHTML;
      }
      var labelText = customText || btn.getAttribute("data-loading-text") || "Traitement...";
      btn.innerHTML = '<span class="epa-btn-spinner" aria-hidden="true"></span>' + labelText;
    }
  }

  function unlockFormButtons(form) {
    if (!form) return;
    delete form.dataset.epaSubmitting;
    var btns = form.querySelectorAll(
      'button[type="submit"], button:not([type]), input[type="submit"]'
    );
    for (var i = 0; i < btns.length; i++) {
      var btn = btns[i];
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
      if (btn.tagName === "INPUT" && btn.dataset.epaOrigValue !== undefined) {
        btn.value = btn.dataset.epaOrigValue;
      } else if (btn.dataset.epaOrigHtml !== undefined) {
        btn.innerHTML = btn.dataset.epaOrigHtml;
      }
    }
  }

  function initNoDoubleSubmit() {
    ensureBaseStyles();

    document.addEventListener("submit", function (e) {
      var form = e.target;
      if (!form || form.nodeName !== "FORM" || !form.hasAttribute("data-no-double-submit")) {
        return;
      }

      // Ne bloque pas si la validation HTML5 native échoue
      if (typeof form.checkValidity === "function" && !form.checkValidity()) {
        return;
      }

      if (form.dataset.epaSubmitting === "true") {
        e.preventDefault();
        return;
      }

      form.dataset.epaSubmitting = "true";
      var customText = form.getAttribute("data-loading-text") || "";

      // Si e.submitter est connu, on affiche le spinner dessus et on désactive les autres
      var submitter = e.submitter || null;
      var submitBtns = form.querySelectorAll(
        'button[type="submit"], button:not([type]), input[type="submit"]'
      );

      if (submitter && submitter.form === form) {
        lockSubmitButton(submitter, customText);
        for (var i = 0; i < submitBtns.length; i++) {
          if (submitBtns[i] !== submitter) {
            submitBtns[i].disabled = true;
          }
        }
      } else {
        for (var j = 0; j < submitBtns.length; j++) {
          lockSubmitButton(submitBtns[j], customText);
        }
      }
    });

    // Réactive proprement les boutons lors d'un retour arrière navigateur (bfcache)
    window.addEventListener("pageshow", function (e) {
      if (!e.persisted) return;
      var forms = document.querySelectorAll("form[data-no-double-submit]");
      for (var i = 0; i < forms.length; i++) {
        unlockFormButtons(forms[i]);
      }
    });
  }

  /* ========================================================================
   * 5. Backdrop mobile de la sidebar (.epa-sidebar-backdrop / #sidebar-toggle)
   * ======================================================================== */

  function initMobileSidebarBackdrop() {
    var MOBILE_BREAKPOINT = 991;
    var backdrop = null;

    function isMobile() {
      return window.innerWidth <= MOBILE_BREAKPOINT;
    }

    function isSidebarOpenOnMobile() {
      // Dans le thème Adminator/ÉCOLE PRO AFRICA, body.app.is-collapsed ouvre
      // la sidebar en tiroir (left: 0) sur les écrans <= 991px.
      var body = document.body;
      if (!body) return false;
      return body.classList.contains("is-collapsed");
    }

    function ensureBackdrop() {
      ensureBaseStyles();
      backdrop = document.querySelector(".epa-sidebar-backdrop");
      if (!backdrop) {
        backdrop = document.createElement("div");
        backdrop.className = "epa-sidebar-backdrop";
        backdrop.setAttribute("aria-hidden", "true");

        // Ajuste le z-index juste sous la sidebar si elle possède un z-index numérique
        var sidebar = document.querySelector(".sidebar");
        if (sidebar && window.getComputedStyle) {
          var z = parseInt(window.getComputedStyle(sidebar).zIndex, 10);
          if (!isNaN(z) && z > 1) {
            backdrop.style.zIndex = String(z - 1);
          }
        }

        backdrop.addEventListener("click", function () {
          if (document.body) {
            document.body.classList.remove("is-collapsed");
          }
          hideBackdrop();
        });

        document.body.appendChild(backdrop);
      }
      return backdrop;
    }

    function showBackdrop() {
      var el = ensureBackdrop();
      el.classList.add("epa-visible");
    }

    function hideBackdrop() {
      if (!backdrop) {
        backdrop = document.querySelector(".epa-sidebar-backdrop");
      }
      if (backdrop) {
        backdrop.classList.remove("epa-visible");
      }
    }

    function syncBackdrop() {
      if (isMobile() && isSidebarOpenOnMobile()) {
        showBackdrop();
      } else {
        hideBackdrop();
      }
    }

    // Délégation de clic sur #sidebar-toggle (laisse sidebar.js basculer la classe d'abord)
    document.addEventListener("click", function (e) {
      var toggle =
        e.target && e.target.closest
          ? e.target.closest("#sidebar-toggle, [data-toggle-sidebar], .sidebar-toggle")
          : null;
      if (!toggle) return;

      if (!isMobile()) {
        hideBackdrop();
        return;
      }

      // Synchronise juste après le handler de sidebar.js
      window.setTimeout(syncBackdrop, 0);
    });

    // Nettoyage si l'utilisateur redimensionne vers desktop
    window.addEventListener("resize", function () {
      if (!isMobile()) {
        hideBackdrop();
      } else {
        syncBackdrop();
      }
    });

    // Ferme aussi la sidebar mobile avec Escape si le backdrop est visible
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && isMobile() && isSidebarOpenOnMobile()) {
        document.body.classList.remove("is-collapsed");
        hideBackdrop();
      }
    });
  }

  /* ========================================================================
   * 6. Filtrage dynamique des tableaux (data-table-filter="#monTableau")
   * ======================================================================== */

  function applyTableFilter(inputEl) {
    if (!inputEl) return;
    var selector = (inputEl.getAttribute("data-table-filter") || "").trim();
    if (!selector) return;

    var table = null;
    try {
      table = document.querySelector(selector);
    } catch (_) {
      return;
    }
    if (!table) return;

    var tbody = table.tBodies && table.tBodies.length ? table.tBodies[0] : table.querySelector("tbody");
    if (!tbody) return;

    var query = normalizeText(inputEl.value);
    var terms = query ? query.split(/\s+/).filter(Boolean) : [];
    var rows = tbody.querySelectorAll("tr");
    var visibleCount = 0;
    var emptyRow = null;

    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (row.getAttribute("data-epa-filter-empty") === "true") {
        emptyRow = row;
        continue;
      }

      if (terms.length === 0) {
        row.style.display = "";
        visibleCount++;
      } else {
        var rowText = normalizeText(row.textContent || "");
        var match = true;
        for (var t = 0; t < terms.length; t++) {
          if (rowText.indexOf(terms[t]) === -1) {
            match = false;
            break;
          }
        }
        row.style.display = match ? "" : "none";
        if (match) visibleCount++;
      }
    }

    // Affiche ou masque une ligne d'état vide si aucun résultat ne correspond
    if (visibleCount === 0 && terms.length > 0) {
      if (!emptyRow) {
        emptyRow = document.createElement("tr");
        emptyRow.setAttribute("data-epa-filter-empty", "true");
        var td = document.createElement("td");
        var headerCells = table.querySelectorAll("thead th");
        td.colSpan = headerCells.length > 0 ? headerCells.length : 1;
        td.style.textAlign = "center";
        td.style.padding = "20px 14px";
        td.style.color = "#64748B";
        td.style.fontStyle = "italic";
        td.textContent = "Aucun résultat ne correspond à votre recherche.";
        emptyRow.appendChild(td);
        tbody.appendChild(emptyRow);
      } else {
        emptyRow.style.display = "";
      }
    } else if (emptyRow) {
      emptyRow.style.display = "none";
    }
  }

  function initTableFilters() {
    function handleFilterEvent(e) {
      var target = e.target;
      if (target && target.hasAttribute && target.hasAttribute("data-table-filter")) {
        applyTableFilter(target);
      }
    }

    document.addEventListener("input", handleFilterEvent);
    document.addEventListener("search", handleFilterEvent);

    // Applique immédiatement si un champ est pré-rempli au chargement
    var existing = document.querySelectorAll("[data-table-filter]");
    for (var i = 0; i < existing.length; i++) {
      if (existing[i].value) {
        applyTableFilter(existing[i]);
      }
    }
  }

  /* ========================================================================
   * Bootstrap à DOMContentLoaded
   * ======================================================================== */

  function initActiveSidebarHighlight() {
    var path = window.location.pathname;
    var links = document.querySelectorAll(".sidebar-menu a.sidebar-link");
    var best = null;
    for (var i = 0; i < links.length; i++) {
      var href = links[i].getAttribute("href") || "";
      if (!href || href === "#" || href.indexOf("javascript:") === 0) continue;
      var linkPath = href.split("?")[0].split("#")[0];
      if (linkPath === path) {
        best = links[i];
        break;
      }
      if (!best && linkPath.length > 1 && path.indexOf(linkPath) === 0) {
        best = links[i];
      }
    }
    if (!best) return;
    best.classList.add("active");
    best.style.background = "#1D63ED";
    best.style.color = "#FFFFFF";
    best.style.borderRadius = "8px";
    best.style.fontWeight = "700";
    var parentDrop = best.closest("li.dropdown");
    if (parentDrop) {
      parentDrop.classList.add("open");
    }
  }

  function initCardReveal() {
    if (!("IntersectionObserver" in window)) return;
    var targets = document.querySelectorAll(".acl-card, .stat-card, .epa-quick-tile");
    if (!targets.length) return;
    var obs = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add("ecole-fade-up");
          obs.unobserve(entry.target);
        }
      });
    }, { threshold: 0.05 });
    for (var i = 0; i < targets.length; i++) {
      obs.observe(targets[i]);
    }
  }

  function initDjangoMessageToasts() {
    var banners = document.querySelectorAll("#mainContent .bg-emerald-50, #mainContent .bg-red-50, #mainContent .bg-amber-50");
    var shown = 0;
    for (var i = 0; i < banners.length && shown < 2; i++) {
      var el = banners[i];
      if (el.closest("form") || el.closest("table")) continue;
      var txt = (el.textContent || "").trim();
      if (!txt || txt.length > 220) continue;
      var type = "info";
      if (el.className.indexOf("emerald") !== -1) type = "success";
      else if (el.className.indexOf("red") !== -1) type = "error";
      else if (el.className.indexOf("amber") !== -1) type = "warning";
      if (typeof window.epaToast === "function") {
        window.epaToast(txt, type);
        shown++;
      }
    }
  }

  function boot() {
    initLiveClock();
    initCommandPalette();
    initNoDoubleSubmit();
    initMobileSidebarBackdrop();
    initTableFilters();
    initActiveSidebarHighlight();
    initCardReveal();
    initDjangoMessageToasts();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})(window, document);
