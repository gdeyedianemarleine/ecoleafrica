(function($) {
  "use strict";

  var currentPath = window.location.pathname;

  // ── Sidebar dropdown toggle ──
  $(".sidebar .sidebar-menu > li.dropdown > a").on("click", function(e) {
    var $li = $(this).parent();
    var $sub = $li.children(".dropdown-menu");
    if (!$sub.length) return;

    e.preventDefault();
    $(this).attr('aria-expanded', String(!$li.hasClass("open")));
    $li.siblings("li.open").children(".dropdown-toggle").attr("aria-expanded", "false");

    if ($li.hasClass("open")) {
      $sub.slideUp(200, function() {
        $li.removeClass("open");
      });
    } else {
      $li.siblings("li.open").each(function() {
        var $sib = $(this);
        $sib.children(".dropdown-menu").slideUp(200);
        $sib.removeClass("open");
      });
      $li.addClass("open");
      $sub.slideDown(200);
    }
  });

  // ── Active link detection ──
  var $menu = $(".sidebar .sidebar-menu");
  var $active = null;
  var bestLen = 0;

  // La rubrique connue du serveur prime ; sinon, on compare les adresses.
  if (!$menu.find('a.sidebar-link.active').length) $menu.find("a.sidebar-link").each(function() {
    var href = $(this).attr("href");
    if (!href || href.length < 2 || href === "#") return;

    var normHref = href.replace(/\/+$/, "");
    var normPath = currentPath.replace(/\/+$/, "");

    if (normPath === normHref) {
      $active = $(this);
      bestLen = href.length;
      return false;
    }
    if (currentPath.indexOf(href) === 0 && href.length > bestLen) {
      bestLen = href.length;
      $active = $(this);
    }
  });

  if ($active && $active.length) {
    $menu.find("a.sidebar-link").removeClass("active");
    $active.addClass("active").attr("aria-current", "page");
    $active.closest("li").addClass("actived");

    var $parentDropdown = $active.closest("li.dropdown");
    if ($parentDropdown.length) {
      $parentDropdown.addClass("open").children(".dropdown-toggle").attr("aria-expanded", "true");
      $parentDropdown.children(".dropdown-menu").css("display", "block");
    }
  }

  // ── Sidebar collapse toggle ──
  $("[data-toggle-sidebar], .sidebar-toggle").on("click", function(e) {
    e.preventDefault();
    $("body.app").toggleClass("is-collapsed");
  });

  // Le fond, la touche Échap et les boutons partagent la même classe d’ouverture.
  const drawer = document.getElementById('schoolNavigation');
  const openButton = document.getElementById('sidebar-toggle');
  if (drawer && openButton) {
    const mobile = window.matchMedia('(max-width:991px)');
    const content = document.querySelector('.page-container');
    const closeButton = drawer.querySelector('.mobile-toggle');
    let wasOpen = false;
    function syncDrawer() {
      const open = mobile.matches && document.body.classList.contains('is-collapsed');
      if (mobile.matches) openButton.setAttribute('aria-expanded', String(open));
      else openButton.removeAttribute('aria-expanded');
      drawer.inert = mobile.matches && !open;
      content.inert = open;
      if (open && !wasOpen) {
        // Attendre le rendu du tiroir et la fin du geste tactile avant le transfert du focus.
        const delay = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 220;
        window.setTimeout(() => {
          if (!drawer.inert && mobile.matches && !drawer.contains(document.activeElement)) {
            closeButton.focus({preventScroll:true});
          }
        }, delay);
      }
      if (!open && wasOpen) openButton.focus({preventScroll:true});
      wasOpen = open;
    }
    new MutationObserver(syncDrawer).observe(document.body, {attributes:true, attributeFilter:['class']});
    mobile.addEventListener('change', () => {
      document.body.classList.remove('is-collapsed');
      syncDrawer();
    });
    drawer.addEventListener('keydown', event => {
      if (event.key === ' ' && event.target.matches('.dropdown-toggle')) {
        event.preventDefault();
        event.target.click();
      }
    });
    syncDrawer();
  }

  // ── Header search toggle ──
  $(".search-toggle, .search-box .search-icon").closest("a").on("click", function(e) {
    e.preventDefault();
    var $box = $(this).closest(".search-box");
    $box.toggleClass("active");
    $box.closest("ul").find(".search-input").toggleClass("active");
  });

  // ── Masonry init (if library loaded) ──
  if (typeof Masonry !== "undefined" && $(".masonry").length) {
    window.addEventListener("load", function() {
      new Masonry(".masonry", {
        itemSelector: ".masonry-item",
        columnWidth: ".masonry-sizer",
        percentPosition: true
      });
    });
  }

})(jQuery);
