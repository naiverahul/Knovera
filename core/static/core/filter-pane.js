/* Side filter rail. Markup contract: Readme_files/FILTER_PANE.md */
(function () {
  document.querySelectorAll("[data-sf-filter]").forEach(function (root) {
    var btn = root.querySelector(".sf-filter__tab");
    var pane = root.querySelector(".sf-filter__pane");
    var chev = root.querySelector(".sf-filter__chev");
    if (!btn || !pane) return;
    var key = root.getAttribute("data-sf-remember") || "";

    function setOpen(open, remember) {
      root.dataset.open = open ? "1" : "0";
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      btn.setAttribute("aria-label", open ? "Hide filters" : "Show filters");
      pane.setAttribute("aria-hidden", open ? "false" : "true");
      pane.inert = !open;
      if (chev) chev.textContent = open ? "<" : ">";
      if (remember && key) {
        try { sessionStorage.setItem(key, open ? "1" : "0"); } catch (e) {}
      }
    }

    if (key) {
      try {
        var saved = sessionStorage.getItem(key);
        if (saved === "0" || saved === "1") setOpen(saved === "1", false);
      } catch (e) {}
    }

    btn.addEventListener("click", function () {
      setOpen(root.dataset.open !== "1", true);
    });

    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape" || root.dataset.open !== "1") return;
      if (document.querySelector('[role="dialog"][data-open="1"]')) return;
      setOpen(false, true);
    });
  });
})();
