/* Live preview for the page design forms. It only changes how this page looks; nothing is saved until the form is sent. */
(function () {
  var form = document.querySelector(".design-form");
  var holder = document.getElementById("design-data");
  if (!form || !holder) return;
  var cfg = JSON.parse(holder.textContent);
  var root = document.documentElement;
  var style = document.getElementById("design-css");
  var personal = !!form.elements.custom_columns;          // the personal form has "use the site's" choices

  function ink(hex) {
    var r = parseInt(hex.substr(1, 2), 16), g = parseInt(hex.substr(3, 2), 16), b = parseInt(hex.substr(5, 2), 16);
    return (0.299 * r + 0.587 * g + 0.114 * b) < 150 ? "#ffffff" : "#0e1622";
  }
  function customCss(hex) {
    var rule = "--accent:" + hex + ";--accent-ink:" + ink(hex);
    return ":root{" + rule + "}@media (prefers-color-scheme:dark){:root:not([data-theme=\"light\"]){" + rule + "}}:root[data-theme=\"dark\"]{" + rule + "}";
  }
  function value(name) { var el = form.elements[name]; return el ? el.value : ""; }

  function apply() {
    ["theme", "font", "density", "width", "view"].forEach(function (key) {
      root.setAttribute("data-" + key, value(key) || cfg.base[key]);
    });
    var accent = value("accent") || cfg.base.accent;
    if (accent === "custom") accent = /^#[0-9a-fA-F]{6}$/.test(value("accent_custom")) ? value("accent_custom") : "default";
    style.textContent = accent.charAt(0) === "#" ? customCss(accent) : (cfg.css[accent] || "");

    var hide = cfg.base.columns;
    if (!personal || (form.elements.custom_columns && form.elements.custom_columns.checked)) {
      hide = Array.prototype.map.call(form.querySelectorAll("input[name=hide_columns]:checked"), function (box) { return box.value; });
    }
    var table = document.querySelector("#preview table");
    Array.prototype.forEach.call(table.querySelectorAll("thead th"), function (th, i) {
      var gone = hide.indexOf(th.textContent.trim()) >= 0;
      th.hidden = gone;
      table.querySelectorAll("tbody tr").forEach(function (tr) { if (tr.children[i]) tr.children[i].hidden = gone; });
    });

    document.querySelectorAll("#preview [data-preview-page]").forEach(function (list) {
      var page = list.getAttribute("data-preview-page"), ids = cfg.pages[page], order = ids, shown = null;
      var own = form.elements["custom_" + page];
      if (personal && !(own && own.checked)) {
        var inherited = (cfg.base.sections || {})[page];
        if (inherited) { order = inherited.order; shown = function (id) { return inherited.hidden.indexOf(id) < 0; }; }
      } else {
        order = ids.slice().sort(function (a, b) {
          return (parseInt(value("order_" + page + "_" + a), 10) || 99) - (parseInt(value("order_" + page + "_" + b), 10) || 99) || ids.indexOf(a) - ids.indexOf(b);
        });
        shown = function (id) { var box = form.elements["show_" + page + "_" + id]; return !box || box.checked; };
      }
      list.querySelectorAll("li").forEach(function (li) {
        var id = li.getAttribute("data-sid");
        li.style.order = order.indexOf(id);
        li.hidden = shown ? !shown(id) : false;
      });
    });
  }
  form.addEventListener("input", apply);
  form.addEventListener("change", apply);
  apply();
})();
