/* Indian rupee display: 12,00,000 grouping and L / Cr compact labels. */
(function (global) {
  "use strict";

  function group(n, maxFrac) {
    if (n === null || n === undefined || n === "") return "";
    var x = Number(n);
    if (!isFinite(x)) return "";
    var d = maxFrac == null ? 2 : maxFrac;
    return x.toLocaleString("en-IN", {
      maximumFractionDigits: d,
      minimumFractionDigits: maxFrac == null ? 0 : d
    });
  }

  function full(n, frac) {
    var x = Number(n);
    if (!isFinite(x)) return "";
    var sign = x < 0 ? "-" : "";
    var d = frac == null ? 2 : frac;
    return sign + "₹" + Math.abs(x).toLocaleString("en-IN", {
      minimumFractionDigits: d,
      maximumFractionDigits: d
    });
  }

  function trimFixed(v, d) {
    return Number(v.toFixed(d)).toLocaleString("en-IN", {
      maximumFractionDigits: d,
      minimumFractionDigits: 0
    });
  }

  function compact(n) {
    var x = Number(n);
    if (!isFinite(x)) return "";
    var sign = x < 0 ? "-" : "";
    var a = Math.abs(x);
    if (a >= 1e7) return sign + "₹" + (a / 1e7).toFixed(2) + " Cr";
    if (a >= 1e5) {
      var v = a / 1e5;
      if (v >= 10) return sign + "₹" + v.toFixed(1) + " L";
      return sign + "₹" + v.toFixed(2) + " L";
    }
    return sign + "₹" + group(a, 0);
  }

  function tick(n) {
    var x = Number(n);
    if (!isFinite(x)) return "";
    var sign = x < 0 ? "-" : "";
    var a = Math.abs(x);
    if (a >= 1e7) return sign + trimFixed(a / 1e7, 2) + " Cr";
    if (a >= 1e5) return sign + trimFixed(a / 1e5, 2) + " L";
    return sign + group(a, 0);
  }

  function parsed(ctx) {
    if (!ctx || ctx.parsed == null) return ctx && ctx.raw;
    if (typeof ctx.parsed === "number") return ctx.parsed;
    if (ctx.parsed.y != null) return ctx.parsed.y;
    return ctx.raw;
  }

  function install() {
    if (!global.Chart || global.Chart._inr) return;
    global.Chart._inr = true;
    global.Chart.defaults.locale = "en-IN";
  }

  function moneyChart(config) {
    install();
    var opts = config.options || (config.options = {});
    opts.locale = "en-IN";
    opts.plugins = opts.plugins || {};
    var tip = opts.plugins.tooltip || (opts.plugins.tooltip = {});
    var cbs = tip.callbacks || (tip.callbacks = {});
    if (!cbs.label) {
      cbs.label = function (ctx) {
        var name = ctx.dataset && ctx.dataset.label ? ctx.dataset.label + ": " : "";
        var x = Number(parsed(ctx));
        var txt = isFinite(x) ? x.toLocaleString("en-IN", {
          minimumFractionDigits: 2, maximumFractionDigits: 2
        }) : "";
        return name + txt;
      };
    }
    opts.scales = opts.scales || {};
    var y = opts.scales.y || (opts.scales.y = {});
    y.ticks = Object.assign({}, y.ticks || {}, {
      callback: function (value) { return tick(value); }
    });
    return config;
  }

  function moneyDoughnut(config) {
    install();
    var opts = config.options || (config.options = {});
    opts.locale = "en-IN";
    opts.plugins = opts.plugins || {};
    var tip = opts.plugins.tooltip || (opts.plugins.tooltip = {});
    var cbs = tip.callbacks || (tip.callbacks = {});
    if (!cbs.label) {
      cbs.label = function (ctx) {
        var name = ctx.label ? ctx.label + ": " : "";
        return name + full(parsed(ctx));
      };
    }
    return config;
  }

  global.INR = {
    group: group,
    full: full,
    compact: compact,
    tick: tick,
    install: install,
    moneyChart: moneyChart,
    moneyDoughnut: moneyDoughnut
  };
})(window);
