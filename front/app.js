// Chat front end. Talks only to the contract in contract/openapi.yaml:
// POST /v1/chat/completions (SSE), GET /v1/models, GET /files/{id}.
// Conversations are kept in this browser's localStorage only; nothing leaves the machine.
(function () {
  "use strict";

  var STORE_KEY = "chat.conversations.v1";
  var THEME_KEY = "chat.theme";
  var SIDE_KEY = "chat.sidebar";
  var PRESET_KEY = "chat.preset";
  var API = window.API_BASE || "";

  var TOOL_LABELS = {
    get_asset_status: "Lecture du statut du moyen",
    get_incident_history: "Recherche de l'historique des incidents",
    list_open_actions: "Recherche des actions ouvertes",
    export_history_xlsx: "Création de l'export Excel",
    export_health_sheet_docx: "Création de la fiche santé Word",
    plot_downtime_png: "Création du graphique"
  };

  var SUGGESTIONS = [
    { title: "Statut d'un moyen", text: "Quel est le statut du moyen A-001 ?" },
    { title: "Actions en retard", text: "Quelles actions sont en retard sur A-002 ?" },
    { title: "Historique des incidents", text: "Historique des incidents de A-003 depuis 2024" },
    { title: "Graphique des arrêts", text: "Trace les heures d'arrêt de A-006" }
  ];

  var ICON = {
    copy: '<svg viewBox="0 0 24 24"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>',
    check: '<svg viewBox="0 0 24 24"><path d="M20 6 9 17l-5-5"/></svg>',
    edit: '<svg viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
    trash: '<svg viewBox="0 0 24 24"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg>',
    retry: '<svg viewBox="0 0 24 24"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>',
    bot: '<svg viewBox="0 0 24 24"><rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 8V4M9 14h.01M15 14h.01"/></svg>',
    alert: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 8v4m0 4h.01"/></svg>',
    sun: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M2 12h2m16 0h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
    moon: '<svg viewBox="0 0 24 24"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>',
    auto: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 3v18a9 9 0 0 0 0-18z" fill="currentColor"/></svg>'
  };

  var $ = function (id) { return document.getElementById(id); };
  var app = $("app"), log = $("log"), thread = $("thread"), form = $("form"), input = $("input");
  var sendBtn = $("send"), stopBtn = $("stop"), convList = $("conv-list"), search = $("search");
  var titleEl = $("conv-title"), toBottom = $("to-bottom"), toast = $("toast");

  // ---------- State ----------
  var state = loadState();
  var streaming = null; // { convId, msgId, controller, timer }
  var stickToBottom = true;
  var editingId = null;
  var renamingId = null;

  function uid() { return Date.now().toString(36) + Math.random().toString(36).slice(2, 8); }

  function loadState() {
    try {
      var s = JSON.parse(localStorage.getItem(STORE_KEY));
      if (s && Array.isArray(s.convs)) {
        // A page closed mid-answer leaves a pending message: mark it as interrupted.
        s.convs.forEach(function (c) {
          c.messages.forEach(function (m) { if (m.pending) { m.pending = false; m.stopped = true; delete m.steps; } });
        });
        return s;
      }
    } catch (e) { /* corrupt storage: start fresh */ }
    return { convs: [], activeId: null };
  }

  var saveTimer = null;
  function writeState() {
    clearTimeout(saveTimer);
    saveTimer = null;
    try { localStorage.setItem(STORE_KEY, JSON.stringify(state)); }
    catch (e) { showToast("Stockage local plein : supprimez d'anciennes conversations."); }
  }
  function save(now) {
    if (now) writeState();
    else { clearTimeout(saveTimer); saveTimer = setTimeout(writeState, 300); }
  }
  // Never lose a pending write when the tab is closed or reloaded.
  window.addEventListener("pagehide", function () { if (saveTimer) writeState(); });

  function conv(id) { return state.convs.find(function (c) { return c.id === id; }) || null; }
  function active() { return conv(state.activeId); }

  function newConversation() {
    var cur = active();
    if (cur && !cur.messages.length) { renderAll(); closeSidebarMobile(); focusInput(); return cur; }
    var c = { id: uid(), title: "Nouvelle conversation", created: Date.now(), updated: Date.now(), messages: [] };
    state.convs.unshift(c);
    state.activeId = c.id;
    editingId = null;
    save();
    renderAll();
    closeSidebarMobile();
    focusInput();
    return c;
  }

  function selectConversation(id) {
    if (state.activeId === id) { closeSidebarMobile(); return; }
    // Drop the empty conversation we are leaving.
    state.convs = state.convs.filter(function (c) { return c.messages.length || c.id === id; });
    state.activeId = id;
    editingId = null;
    stickToBottom = true;
    save();
    renderAll();
    closeSidebarMobile();
    scrollToBottom();
  }

  function deleteConversation(id) {
    var c = conv(id);
    if (!c) return;
    if (c.messages.length && !confirm("Supprimer « " + c.title + " » ?")) return;
    if (streaming && streaming.convId === id) stop();
    state.convs = state.convs.filter(function (x) { return x.id !== id; });
    if (state.activeId === id) state.activeId = state.convs.length ? state.convs[0].id : null;
    save();
    if (!state.activeId) newConversation(); else renderAll();
  }

  function titleFrom(text) {
    var t = text.replace(/\s+/g, " ").trim();
    return t.length > 48 ? t.slice(0, 45).trim() + "…" : t;
  }

  // ---------- Sidebar ----------
  function groupLabel(ts) {
    var now = new Date();
    var startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    var day = 86400000;
    if (ts >= startToday) return "Aujourd'hui";
    if (ts >= startToday - day) return "Hier";
    if (ts >= startToday - 7 * day) return "7 derniers jours";
    if (ts >= startToday - 30 * day) return "30 derniers jours";
    return new Date(ts).toLocaleDateString("fr-FR", { month: "long", year: "numeric" });
  }

  function renderSidebar() {
    var q = search.value.trim().toLowerCase();
    var list = state.convs
      .filter(function (c) { return c.messages.length; })
      .filter(function (c) {
        if (!q) return true;
        return c.title.toLowerCase().indexOf(q) >= 0 ||
          c.messages.some(function (m) { return (m.content || "").toLowerCase().indexOf(q) >= 0; });
      })
      .sort(function (a, b) { return b.updated - a.updated; });
    convList.innerHTML = "";
    if (!list.length) {
      var empty = document.createElement("div");
      empty.className = "empty-list";
      empty.textContent = q ? "Aucun résultat" : "Aucune conversation";
      convList.appendChild(empty);
      return;
    }
    var lastGroup = null;
    list.forEach(function (c) {
      var g = groupLabel(c.updated);
      if (g !== lastGroup) {
        var label = document.createElement("div");
        label.className = "group-label";
        label.textContent = g;
        convList.appendChild(label);
        lastGroup = g;
      }
      convList.appendChild(renderConvRow(c));
    });
  }

  function renderConvRow(c) {
    var row = document.createElement("div");
    row.className = "conv" + (c.id === state.activeId ? " active" : "");
    if (renamingId === c.id) {
      var inp = document.createElement("input");
      inp.value = c.title;
      inp.setAttribute("aria-label", "Nouveau titre");
      var done = function (commit) {
        if (renamingId !== c.id) return;
        renamingId = null;
        if (commit && inp.value.trim()) { c.title = inp.value.trim().slice(0, 80); c.renamed = true; save(true); }
        renderAll();
      };
      inp.addEventListener("keydown", function (e) {
        e.stopPropagation();
        if (e.key === "Enter") done(true);
        if (e.key === "Escape") done(false);
      });
      inp.addEventListener("blur", function () { done(true); });
      row.appendChild(inp);
      setTimeout(function () { inp.focus(); inp.select(); }, 0);
      return row;
    }
    row.tabIndex = 0;
    row.setAttribute("role", "button");
    if (streaming && streaming.convId === c.id) {
      var sp = document.createElement("span");
      sp.className = "spin mini-spin";
      sp.title = "Réponse en cours";
      row.appendChild(sp);
    }
    var t = document.createElement("span");
    t.className = "conv-title";
    t.textContent = c.title;
    t.title = c.title;
    row.appendChild(t);
    var actions = document.createElement("span");
    actions.className = "conv-actions";
    actions.innerHTML = '<button type="button" class="ren" title="Renommer" aria-label="Renommer">' + ICON.edit +
      '</button><button type="button" class="del" title="Supprimer" aria-label="Supprimer">' + ICON.trash + "</button>";
    actions.querySelector(".ren").addEventListener("click", function (e) { e.stopPropagation(); renamingId = c.id; renderSidebar(); });
    actions.querySelector(".del").addEventListener("click", function (e) { e.stopPropagation(); deleteConversation(c.id); });
    row.appendChild(actions);
    row.addEventListener("click", function () { selectConversation(c.id); });
    row.addEventListener("dblclick", function () { renamingId = c.id; renderSidebar(); });
    row.addEventListener("keydown", function (e) {
      if (e.key === "Enter") selectConversation(c.id);
      if (e.key === "F2") { renamingId = c.id; renderSidebar(); }
      if (e.key === "Delete") deleteConversation(c.id);
    });
    return row;
  }

  // ---------- Thread ----------
  function renderWelcome() {
    var w = document.createElement("div");
    w.className = "welcome";
    w.innerHTML = '<div class="logo">' + ICON.bot + "</div><h2>Comment puis-je vous aider ?</h2>" +
      "<p>Assistant de maintenance, exécuté entièrement en local.</p>";
    var grid = document.createElement("div");
    grid.className = "suggestions";
    SUGGESTIONS.forEach(function (s) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "suggestion";
      b.innerHTML = "<strong></strong><span></span>";
      b.querySelector("strong").textContent = s.title;
      b.querySelector("span").textContent = s.text;
      b.disabled = !!streaming;
      b.addEventListener("click", function () { submit(s.text); });
      grid.appendChild(b);
    });
    w.appendChild(grid);
    return w;
  }

  function renderThread() {
    var c = active();
    var hasMsgs = c && c.messages.length;
    titleEl.textContent = hasMsgs ? c.title : "Nouvelle conversation";
    document.title = hasMsgs ? c.title + " · Assistant" : "Assistant";
    thread.innerHTML = "";
    if (!hasMsgs) { thread.appendChild(renderWelcome()); return; }
    c.messages.forEach(function (m, i) { thread.appendChild(renderMessage(c, m, i)); });
  }

  function lastAssistantIndex(c) {
    for (var i = c.messages.length - 1; i >= 0; i--) if (c.messages[i].role === "assistant") return i;
    return -1;
  }

  function metaButton(icon, title, onClick) {
    var b = document.createElement("button");
    b.type = "button";
    b.title = title;
    b.setAttribute("aria-label", title);
    b.innerHTML = icon;
    b.addEventListener("click", function () { onClick(b); });
    return b;
  }

  function copyText(text, btn) {
    var done = function () {
      if (btn) {
        var old = btn.innerHTML;
        btn.innerHTML = ICON.check + (btn.classList.contains("copy-code") ? "Copié" : "");
        setTimeout(function () { btn.innerHTML = old; }, 1200);
      }
      showToast("Copié dans le presse-papiers");
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
    } else { fallbackCopy(text); done(); }
  }

  function fallbackCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (e) { /* ignore */ }
    ta.remove();
  }

  function fmtDuration(ms) {
    var s = Math.max(0, Math.round(ms / 1000));
    return s < 60 ? s + " s" : Math.floor(s / 60) + " min " + (s % 60) + " s";
  }

  function fmtTime(ts) {
    return new Date(ts).toLocaleString("fr-FR", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  function renderMessage(c, m, index) {
    var el = document.createElement("div");
    el.className = "msg " + m.role;
    el.dataset.id = m.id;
    var col = document.createElement("div");
    col.className = "msg-col";
    el.appendChild(col);
    if (m.role === "user") renderUser(col, c, m, index);
    else {
      var av = document.createElement("div");
      av.className = "avatar";
      av.innerHTML = ICON.bot;
      el.insertBefore(av, col);
      renderAssistant(col, c, m, index);
    }
    return el;
  }

  function renderUser(col, c, m, index) {
    if (editingId === m.id) { col.appendChild(renderEditBox(c, m, index)); return; }
    var b = document.createElement("div");
    b.className = "bubble";
    b.textContent = m.content;
    col.appendChild(b);
    var meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.title = fmtTime(m.ts);
    meta.appendChild(metaButton(ICON.copy, "Copier", function (btn) { copyText(m.content, btn); }));
    var edit = metaButton(ICON.edit, "Modifier et renvoyer", function () { editingId = m.id; renderThread(); });
    edit.disabled = !!streaming;
    meta.appendChild(edit);
    col.appendChild(meta);
  }

  function renderAssistant(col, c, m, index) {
    if (m.pending && !m.content) {
      if (m.steps && m.steps.length) col.appendChild(renderSteps(m.steps));
      var running = (m.steps || []).filter(function (s) { return s.status === "start"; }).pop();
      var th = document.createElement("div");
      th.className = "thinking";
      th.innerHTML = running ? '<span class="spin"></span>' : '<span class="dots"><i></i><i></i><i></i></span>';
      var lbl = document.createElement("span");
      lbl.textContent = running ? (TOOL_LABELS[running.name] || "Outil : " + running.name) + "…"
        : (m.steps && m.steps.length ? "Rédaction de la réponse…" : "Réflexion…");
      th.appendChild(lbl);
      var elapsed = document.createElement("span");
      elapsed.className = "elapsed";
      elapsed.textContent = fmtDuration(Date.now() - m.ts);
      th.appendChild(elapsed);
      col.appendChild(th);
      return;
    }
    if (m.content) {
      var b = document.createElement("div");
      b.className = "bubble" + (m.pending ? " streaming" : "");
      b.innerHTML = window.renderMarkdown(m.content);
      prepareContent(b);
      col.appendChild(b);
    }
    if (m.pending) return;
    if (m.stopped) {
      var st = document.createElement("div");
      st.className = "stopped";
      st.textContent = m.content ? "Réponse interrompue." : "Génération arrêtée.";
      col.appendChild(st);
    }
    var isLast = index === c.messages.length - 1;
    if (m.error) {
      var eb = document.createElement("div");
      eb.className = "error-box";
      eb.innerHTML = ICON.alert;
      var et = document.createElement("span");
      et.textContent = m.error;
      eb.appendChild(et);
      if (isLast) {
        var rb = document.createElement("button");
        rb.type = "button";
        rb.textContent = "Réessayer";
        rb.disabled = !!streaming;
        rb.addEventListener("click", function () { regenerate(c); });
        eb.appendChild(rb);
      }
      col.appendChild(eb);
      return;
    }
    if (m.sources && m.sources.length) col.appendChild(renderSources(m.sources));
    var meta = document.createElement("div");
    meta.className = "msg-meta";
    if (m.content) meta.appendChild(metaButton(ICON.copy, "Copier", function (btn) { copyText(m.content, btn); }));
    if (isLast) {
      var rg = metaButton(ICON.retry, "Régénérer", function () { regenerate(c); });
      rg.disabled = !!streaming;
      meta.appendChild(rg);
    }
    var info = document.createElement("span");
    info.className = "meta-text";
    info.textContent = [m.duration ? "Répondu en " + fmtDuration(m.duration) : "", m.preset || "", m.model || ""].filter(Boolean).join(" · ");
    info.title = fmtTime(m.ts);
    meta.appendChild(info);
    col.appendChild(meta);
  }

  function renderSources(sources) {
    var d = document.createElement("details");
    d.className = "sources";
    var s = document.createElement("summary");
    s.textContent = "Sources (" + sources.length + ")";
    d.appendChild(s);
    var ul = document.createElement("ul");
    sources.forEach(function (src) {
      var li = document.createElement("li");
      li.appendChild(document.createTextNode((TOOL_LABELS[src.tool] || src.tool) + " "));
      var code = document.createElement("code");
      code.textContent = src.tool + "(" + JSON.stringify(src.arguments || {}) + ")";
      li.appendChild(code);
      ul.appendChild(li);
    });
    d.appendChild(ul);
    return d;
  }

  function renderSteps(steps) {
    var ul = document.createElement("ul");
    ul.className = "steps";
    steps.filter(function (s) { return s.status === "end"; }).forEach(function (s) {
      var li = document.createElement("li");
      li.innerHTML = ICON.check.replace("<svg", '<svg class="check"');
      li.appendChild(document.createTextNode(TOOL_LABELS[s.name] || s.name));
      ul.appendChild(li);
    });
    return ul;
  }

  function renderEditBox(c, m, index) {
    var box = document.createElement("div");
    box.className = "edit-box";
    var ta = document.createElement("textarea");
    ta.value = m.content;
    ta.setAttribute("aria-label", "Modifier le message");
    var row = document.createElement("div");
    row.className = "row";
    var cancel = document.createElement("button");
    cancel.type = "button";
    cancel.textContent = "Annuler";
    var ok = document.createElement("button");
    ok.type = "button";
    ok.className = "primary";
    ok.textContent = "Envoyer";
    var close = function () { editingId = null; renderThread(); };
    var commit = function () {
      var text = ta.value.trim();
      if (!text || streaming) return;
      editingId = null;
      m.content = text;
      m.ts = Date.now();
      c.messages = c.messages.slice(0, index + 1);
      if (index === 0 && !c.renamed) c.title = titleFrom(text);
      stickToBottom = true;
      runCompletion(c);
    };
    cancel.addEventListener("click", close);
    ok.addEventListener("click", commit);
    ta.addEventListener("keydown", function (e) {
      e.stopPropagation();
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); commit(); }
      if (e.key === "Escape") close();
    });
    row.appendChild(cancel);
    row.appendChild(ok);
    box.appendChild(ta);
    box.appendChild(row);
    setTimeout(function () { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }, 0);
    return box;
  }

  // Images and file links point at the back end; copy buttons on code blocks.
  function prepareContent(root) {
    root.querySelectorAll("img[data-src]").forEach(function (img) {
      img.src = API + img.getAttribute("data-src");
      img.removeAttribute("data-src");
      img.onerror = function () { img.replaceWith(document.createTextNode("(image indisponible)")); };
    });
    root.querySelectorAll('a[href^="/files/"]').forEach(function (a) {
      a.setAttribute("href", API + a.getAttribute("href"));
    });
    root.querySelectorAll(".copy-code").forEach(function (btn) {
      btn.addEventListener("click", function () { copyText(btn.closest(".code").querySelector("code").textContent, btn); });
    });
  }

  // Re-render a single message in place (used while streaming).
  function updateMessage(c, m) {
    if (state.activeId !== c.id) return;
    var old = thread.querySelector('.msg[data-id="' + m.id + '"]');
    var idx = c.messages.indexOf(m);
    if (!old || idx < 0) { renderThread(); }
    else old.replaceWith(renderMessage(c, m, idx));
    if (stickToBottom) scrollToBottom();
  }

  function renderAll() {
    renderSidebar();
    renderThread();
    updateComposer();
  }

  // ---------- Sending ----------
  function apiMessages(c) {
    return c.messages
      .filter(function (m) { return !m.pending && !m.error && m.content && m.content.trim(); })
      .map(function (m) { return { role: m.role, content: m.content }; });
  }

  function submit(text) {
    text = (text || "").trim();
    if (!text || streaming) return;
    var c = active() || newConversation();
    if (!c.messages.length && !c.renamed) c.title = titleFrom(text);
    c.messages.push({ id: uid(), role: "user", content: text, ts: Date.now() });
    input.value = "";
    autoGrow();
    stickToBottom = true;
    runCompletion(c);
  }

  function regenerate(c) {
    if (streaming) return;
    var i = lastAssistantIndex(c);
    if (i >= 0 && i === c.messages.length - 1) c.messages.splice(i, 1);
    if (!c.messages.length || c.messages[c.messages.length - 1].role !== "user") return;
    stickToBottom = true;
    runCompletion(c);
  }

  function handleEvent(c, m, obj) {
    if (obj.x_error) throw new Error("Erreur du serveur de modèle : " + obj.x_error.message);
    if (obj.model) m.model = obj.model;
    if (obj.x_sources) m.sources = obj.x_sources;
    if (obj.x_event && obj.x_event.type === "tool") {
      var ev = obj.x_event;
      if (ev.status === "start") m.steps.push({ name: ev.name, status: "start" });
      else {
        var s = m.steps.filter(function (x) { return x.name === ev.name && x.status === "start"; }).pop();
        if (s) s.status = "end";
      }
      updateMessage(c, m);
    }
    var delta = obj.choices && obj.choices[0] && obj.choices[0].delta;
    if (delta && delta.content) {
      m.content += delta.content;
      updateMessage(c, m);
    }
  }

  async function runCompletion(c) {
    var m = { id: uid(), role: "assistant", content: "", pending: true, steps: [], ts: Date.now(), preset: preset.label };
    var history = apiMessages(c);
    c.messages.push(m);
    c.updated = Date.now();
    var controller = new AbortController();
    streaming = { convId: c.id, msgId: m.id, controller: controller };
    streaming.timer = setInterval(function () {
      if (state.activeId !== c.id || m.content) return;
      var e = thread.querySelector('.msg[data-id="' + m.id + '"] .elapsed');
      if (e) e.textContent = fmtDuration(Date.now() - m.ts);
    }, 1000);
    save();
    renderAll();
    scrollToBottom();

    try {
      var res = await fetch(API + "/v1/chat/completions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: history, stream: true, x_preset: preset.id }),
        signal: controller.signal
      });
      if (!res.ok) {
        var detail = "";
        try { var j = await res.json(); detail = (j.error && j.error.message) || j.detail || ""; } catch (e) { /* not JSON */ }
        if (typeof detail !== "string") detail = JSON.stringify(detail);
        throw new Error(res.status === 502
          ? "Le serveur de modèle local ne répond pas. Vérifiez qu'Ollama (ou votre serveur) est lancé."
          : "Erreur " + res.status + (detail ? " : " + detail : "."));
      }
      var reader = res.body.getReader();
      var decoder = new TextDecoder();
      var buffer = "";
      while (true) {
        var chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        var parts = buffer.split("\n\n");
        buffer = parts.pop();
        for (var k = 0; k < parts.length; k++) {
          var line = parts[k].trim();
          if (line.indexOf("data:") !== 0) continue;
          var data = line.slice(5).trim();
          if (data !== "[DONE]") handleEvent(c, m, JSON.parse(data));
        }
      }
      if (!m.content) m.content = "_(réponse vide)_";
    } catch (err) {
      if (err.name === "AbortError") m.stopped = true;
      else if (err instanceof TypeError) m.error = "Impossible de joindre le back end. Est-il lancé ?";
      else m.error = err.message;
    } finally {
      clearInterval(streaming && streaming.timer);
      m.pending = false;
      m.duration = Date.now() - m.ts;
      delete m.steps;
      streaming = null;
      c.updated = Date.now();
      save(true);
      renderAll();
      if (stickToBottom) scrollToBottom();
    }
  }

  function stop() {
    if (streaming) streaming.controller.abort();
  }

  // ---------- Composer ----------
  function autoGrow() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 220) + "px";
  }

  function updateComposer() {
    var mine = !!streaming && streaming.convId === state.activeId;
    stopBtn.hidden = !mine;
    sendBtn.hidden = mine;
    sendBtn.disabled = !!streaming || !input.value.trim();
    presetSel.disabled = !!streaming;
    sendBtn.title = streaming && !mine ? "Une réponse est en cours dans une autre conversation" : "Envoyer (Entrée)";
  }

  function focusInput() {
    if (window.matchMedia("(pointer: fine)").matches) input.focus();
  }

  form.addEventListener("submit", function (e) { e.preventDefault(); submit(input.value); });
  input.addEventListener("input", function () { autoGrow(); updateComposer(); });
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(input.value); }
  });
  stopBtn.addEventListener("click", stop);

  // ---------- Scrolling ----------
  function scrollToBottom() {
    log.scrollTop = log.scrollHeight;
    toBottom.hidden = true;
  }
  log.addEventListener("scroll", function () {
    var dist = log.scrollHeight - log.scrollTop - log.clientHeight;
    stickToBottom = dist < 80;
    toBottom.hidden = stickToBottom;
  });
  toBottom.addEventListener("click", function () {
    stickToBottom = true;
    log.scrollTo({ top: log.scrollHeight, behavior: "smooth" });
  });

  // ---------- Sidebar toggle ----------
  var mobile = window.matchMedia("(max-width: 800px)");
  function setSidebar(open) {
    if (mobile.matches) app.classList.toggle("side-open", open);
    else { app.classList.toggle("side-collapsed", !open); localStorage.setItem(SIDE_KEY, open ? "open" : "closed"); }
  }
  function sidebarOpen() { return mobile.matches ? app.classList.contains("side-open") : !app.classList.contains("side-collapsed"); }
  function closeSidebarMobile() { if (mobile.matches) app.classList.remove("side-open"); }
  if (localStorage.getItem(SIDE_KEY) === "closed") app.classList.add("side-collapsed");
  $("open-side").addEventListener("click", function () { setSidebar(true); });
  $("close-side").addEventListener("click", function () { setSidebar(false); });
  $("backdrop").addEventListener("click", closeSidebarMobile);
  $("new-chat").addEventListener("click", newConversation);
  search.addEventListener("input", renderSidebar);

  // ---------- Theme ----------
  var themes = ["system", "light", "dark"];
  var themeNames = { system: "Thème : système", light: "Thème : clair", dark: "Thème : sombre" };
  var darkMq = window.matchMedia("(prefers-color-scheme: dark)");
  function currentTheme() { var t = localStorage.getItem(THEME_KEY); return themes.indexOf(t) >= 0 ? t : "system"; }
  function applyTheme() {
    var t = currentTheme();
    document.documentElement.setAttribute("data-theme", t === "system" ? (darkMq.matches ? "dark" : "light") : t);
    var btn = $("theme");
    btn.innerHTML = t === "system" ? ICON.auto : t === "light" ? ICON.sun : ICON.moon;
    btn.title = themeNames[t];
    btn.setAttribute("aria-label", themeNames[t]);
  }
  $("theme").addEventListener("click", function () {
    var next = themes[(themes.indexOf(currentTheme()) + 1) % themes.length];
    localStorage.setItem(THEME_KEY, next);
    applyTheme();
    showToast(themeNames[next]);
  });
  darkMq.addEventListener("change", applyTheme);

  // ---------- Export ----------
  $("export").addEventListener("click", function () {
    var c = active();
    if (!c || !c.messages.length) { showToast("Rien à exporter"); return; }
    var md = "# " + c.title + "\n\n" + c.messages.filter(function (m) { return m.content; }).map(function (m) {
      return "**" + (m.role === "user" ? "Vous" : "Assistant") + "** · " + fmtTime(m.ts) + "\n\n" + m.content;
    }).join("\n\n---\n\n") + "\n";
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
    a.download = c.title.replace(/[\\/:*?"<>|]+/g, "_").slice(0, 60) + ".md";
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  });

  // ---------- Model preset ----------
  // Offered by GET /v1/presets; the choice is remembered in this browser. Without the endpoint the selector stays hidden.
  var preset = { id: "default", label: "" };
  var presetSel = $("preset");
  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } }

  async function loadPresets() {
    try {
      var r = await fetch(API + "/v1/presets");
      if (!r.ok) throw new Error(String(r.status));
      var j = await r.json();
      var list = j.data || [];
      if (list.length < 2) { $("preset-wrap").hidden = true; return; }  // nothing to choose from
      var saved = lsGet(PRESET_KEY);
      var chosen = list.find(function (p) { return p.id === saved; }) || list.find(function (p) { return p.id === j.default; }) || list[0];
      presetSel.innerHTML = "";
      list.forEach(function (p) {
        var o = document.createElement("option");
        o.value = p.id;
        o.textContent = p.label;
        o.title = (p.description ? p.description + " · " : "") + p.model;
        o.dataset.label = p.label;
        o.dataset.desc = o.title;
        presetSel.appendChild(o);
      });
      presetSel.value = chosen.id;
      preset = { id: chosen.id, label: chosen.id === j.default ? "" : chosen.label };
      presetSel.title = chosen.description || "Préréglage du modèle";
      $("preset-wrap").hidden = false;
      presetSel.disabled = !!streaming;
    } catch (e) { $("preset-wrap").hidden = true; }
  }
  presetSel.addEventListener("change", function () {
    var o = presetSel.options[presetSel.selectedIndex];
    preset = { id: o.value, label: o.value === "default" ? "" : o.dataset.label };
    presetSel.title = o.dataset.desc;
    lsSet(PRESET_KEY, o.value);
    showToast("Mode : " + o.dataset.label);
  });

  // ---------- Server status ----------
  async function checkServer() {
    var dot = $("status-dot"), name = $("model-name"), box = $("server");
    try {
      var r = await fetch(API + "/v1/models");
      if (!r.ok) throw new Error(String(r.status));
      var j = await r.json();
      dot.className = "dot ok";
      name.textContent = (j.data && j.data[0] && j.data[0].id) || "Modèle local";
      box.title = "Modèle local connecté";
    } catch (e) {
      dot.className = "dot err";
      name.textContent = "Modèle indisponible";
      box.title = "Le back end ou le serveur de modèle ne répond pas";
    }
  }

  // ---------- Toast ----------
  var toastTimer = null;
  function showToast(text) {
    toast.textContent = text;
    toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.classList.remove("show"); }, 1600);
  }

  // ---------- Keyboard shortcuts ----------
  document.addEventListener("keydown", function (e) {
    var mod = e.metaKey || e.ctrlKey;
    var key = e.key.toLowerCase();
    if (e.key === "Escape" && streaming) { e.preventDefault(); stop(); }
    else if (mod && e.shiftKey && key === "o") { e.preventDefault(); newConversation(); }
    else if (mod && key === "k") { e.preventDefault(); setSidebar(true); search.focus(); search.select(); }
    else if (mod && key === "b" && !e.shiftKey) { e.preventDefault(); setSidebar(!sidebarOpen()); }
  });

  // Keep several open tabs in sync.
  window.addEventListener("storage", function (e) {
    if (e.key !== STORE_KEY || streaming) return;
    var keep = state.activeId;
    state = loadState();
    if (conv(keep)) state.activeId = keep;
    renderAll();
  });

  // ---------- Start ----------
  applyTheme();
  if (!active()) state.activeId = (state.convs.find(function (c) { return c.messages.length; }) || {}).id || null;
  if (!active()) newConversation(); else renderAll();
  scrollToBottom();
  autoGrow();
  focusInput();
  loadPresets();
  checkServer();
  setInterval(checkServer, 20000);
})();
