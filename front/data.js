// Données page. Talks only to the contract: GET/PATCH/DELETE /v1/datasets. All rules live in the back end.
(function () {
  "use strict";

  var API = window.API_BASE || "";
  var TABLE_LABELS = { assets: "moyens", failure_modes: "modes de défaillance", incidents: "incidents" };
  var list = document.getElementById("datasets");
  var toast = document.getElementById("toast");
  var toastTimer = null;

  function showToast(text) {
    toast.textContent = text;
    toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.classList.remove("show"); }, 2200);
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function fmtDate(s) {
    var d = new Date(String(s).replace(" ", "T") + (/[zZ+]/.test(s) ? "" : "Z"));
    return isNaN(d) ? s : d.toLocaleString("fr-FR", { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  async function api(method, path, body) {
    var res = await fetch(API + path, {
      method: method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined
    });
    if (!res.ok) {
      var detail = "";
      try { detail = (await res.json()).detail || ""; } catch (e) { /* not JSON */ }
      throw new Error("Erreur " + res.status + (detail ? " : " + detail : ""));
    }
    return res.json();
  }

  function renderDataset(d) {
    var card = el("div", "ds" + (d.enabled ? "" : " off"));
    var head = el("div", "ds-head");
    var title = el("div", "ds-title");
    title.appendChild(el("strong", null, d.name));
    title.appendChild(el("span", "muted", (d.source ? d.source + " · " : "") + "mis à jour " + fmtDate(d.updated_at)));
    head.appendChild(title);

    var sw = el("label", "switch");
    var cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = d.enabled;
    cb.setAttribute("aria-label", "Visible par le modèle : " + d.name);
    sw.appendChild(cb);
    sw.appendChild(el("span", "track"));
    sw.appendChild(el("span", "switch-label", d.enabled ? "Visible" : "Masqué"));
    cb.addEventListener("change", async function () {
      cb.disabled = true;
      try {
        await api("PATCH", "/v1/datasets/" + d.id, { enabled: cb.checked });
        showToast(cb.checked ? "« " + d.name + " » visible par le modèle" : "« " + d.name + " » masqué au modèle");
      } catch (e) { showToast(e.message); }
      load();
    });
    head.appendChild(sw);

    var del = el("button", "icon-btn danger");
    del.type = "button";
    del.title = "Supprimer le dataset";
    del.setAttribute("aria-label", "Supprimer " + d.name);
    del.innerHTML = '<svg viewBox="0 0 24 24"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg>';
    del.addEventListener("click", async function () {
      var total = Object.keys(d.counts).reduce(function (n, k) { return n + d.counts[k]; }, 0);
      if (prompt("Supprimer définitivement « " + d.name + " » et ses " + total + " lignes ?\nTapez le nom du dataset pour confirmer :") !== d.name) return;
      try { await api("DELETE", "/v1/datasets/" + d.id); showToast("Dataset supprimé"); }
      catch (e) { showToast(e.message); }
      load();
    });
    head.appendChild(del);
    card.appendChild(head);

    var counts = el("div", "ds-counts");
    Object.keys(TABLE_LABELS).forEach(function (t) {
      var c = el("span", "chip");
      c.appendChild(el("b", null, String(d.counts[t] || 0)));
      c.appendChild(document.createTextNode(" " + TABLE_LABELS[t]));
      counts.appendChild(c);
    });
    card.appendChild(counts);
    return card;
  }

  async function load() {
    try {
      var data = (await api("GET", "/v1/datasets")).data;
      list.innerHTML = "";
      if (!data.length) {
        list.appendChild(el("div", "muted", "Aucun dataset. Chargez des données avec « make load ». L'import visuel arrive dans une prochaine version."));
        return;
      }
      data.forEach(function (d) { list.appendChild(renderDataset(d)); });
    } catch (e) {
      list.innerHTML = "";
      list.appendChild(el("div", "error-box", e instanceof TypeError ? "Impossible de joindre le back end. Est-il lancé ?" : e.message));
    }
  }

  document.getElementById("refresh").addEventListener("click", load);
  load();
})();
