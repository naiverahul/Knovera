/* Prefix absolute /paths when the app is mounted under FORCE_SCRIPT_NAME (e.g. /ytna_dev). */
(function () {
  var p = (window.__SCRIPT_PREFIX__ || "").replace(/\/$/, "");
  if (!p) return;

  function withPrefix(url) {
    if (typeof url !== "string") return url;
    if (!url.startsWith("/") || url.startsWith("//")) return url;
    if (url === p || url.startsWith(p + "/")) return url;
    return p + url;
  }

  var origFetch = window.fetch;
  if (origFetch) {
    window.fetch = function (input, init) {
      if (typeof input === "string") input = withPrefix(input);
      else if (input && typeof Request !== "undefined" && input instanceof Request) {
        input = new Request(withPrefix(input.url), input);
      }
      return origFetch.call(this, input, init);
    };
  }

  var open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    arguments[1] = withPrefix(url);
    return open.apply(this, arguments);
  };

  document.addEventListener(
    "click",
    function (e) {
      var a = e.target && e.target.closest && e.target.closest("a[href]");
      if (!a) return;
      var href = a.getAttribute("href");
      if (!href || href.startsWith("#") || href.startsWith("mailto:") || href.startsWith("javascript:")) return;
      if (href.startsWith("/") && !href.startsWith("//") && href !== p && !href.startsWith(p + "/")) {
        a.setAttribute("href", p + href);
      }
    },
    true
  );

  document.addEventListener(
    "submit",
    function (e) {
      var form = e.target;
      if (!form || !form.getAttribute) return;
      var action = form.getAttribute("action");
      if (action && action.startsWith("/") && !action.startsWith("//") && action !== p && !action.startsWith(p + "/")) {
        form.setAttribute("action", p + action);
      }
    },
    true
  );

  try {
    var desc = Object.getOwnPropertyDescriptor(Location.prototype, "href") ||
      Object.getOwnPropertyDescriptor(window.location, "href");
    if (desc && desc.set) {
      Object.defineProperty(window.location, "href", {
        configurable: true,
        enumerable: true,
        get: desc.get ? desc.get.bind(window.location) : function () { return window.location.toString(); },
        set: function (v) { desc.set.call(window.location, withPrefix(v)); },
      });
    }
  } catch (err) { /* ignore */ }

  var assign = window.location.assign.bind(window.location);
  window.location.assign = function (v) { return assign(withPrefix(v)); };
  var replace = window.location.replace.bind(window.location);
  window.location.replace = function (v) { return replace(withPrefix(v)); };
})();
