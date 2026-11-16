// Minimal, safe Markdown renderer: everything is HTML-escaped first, then a small subset is re-created.
// Supported: headings, paragraphs, bold, italic, inline code, code blocks (with copy button), lists, tables,
// blockquotes, horizontal rules, links, /files/ images and download links.
// Links are limited to http(s) and same-origin paths. No raw HTML ever passes through.
// To add Mermaid or a full Markdown library later, put it in front/vendor/ (copied in, no CDN).
(function () {
  var FILE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M12 12v6m0 0-3-3m3 3 3-3"/></svg>';
  var COPY_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/></svg>';

  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function inline(s) {
    var codes = [];
    s = esc(s).replace(/`([^`]+)`/g, function (_, c) { codes.push(c); return "\u0000" + (codes.length - 1) + "\u0000"; });
    s = s.replace(/!\[([^\]]*)\]\((\/files\/[0-9a-f]{32})\)/g, '<img class="fig" alt="$1" data-src="$2">');
    s = s.replace(/\[([^\]]+)\]\((\/files\/[0-9a-f]{32})\)/g, '<a class="file" href="$2" download>' + FILE_ICON + "$1</a>");
    s = s.replace(/\[([^\]]+)\]\(((?:https?:\/\/|\/)[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*\w])\*(?!\s)([^*]+?)\*(?!\w)/g, "$1<em>$2</em>");
    s = s.replace(/(^|[^\w])_(?!\s)([^_]+?)_(?!\w)/g, "$1<em>$2</em>");
    return s.replace(/\u0000(\d+)\u0000/g, function (_, i) { return "<code>" + codes[+i] + "</code>"; });
  }

  function cells(line) {
    return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(function (c) { return c.trim(); });
  }

  var LIST = /^\s*([-*+]|\d+[.)])\s+/;
  var BLOCK_START = /^(```|#{1,4}\s|\s*\||>\s?|\s*(-{3,}|\*{3,})\s*$)/;

  function renderMarkdown(text) {
    var lines = text.replace(/\r\n/g, "\n").split("\n");
    var out = [];
    var i = 0;
    while (i < lines.length) {
      var line = lines[i];
      if (/^\s*```/.test(line)) {
        var lang = line.replace(/^\s*```/, "").trim().split(/\s/)[0];
        var buf = [];
        i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) { buf.push(lines[i]); i++; }
        i++;
        out.push('<div class="code"><div class="code-head"><span>' + esc(lang || "texte") +
          '</span><button type="button" class="copy-code">' + COPY_ICON + "Copier</button></div><pre><code>" +
          esc(buf.join("\n")) + "</code></pre></div>");
      } else if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1])) {
        var head = cells(line);
        i += 2;
        var body = [];
        while (i < lines.length && /^\s*\|/.test(lines[i])) { body.push(cells(lines[i])); i++; }
        out.push('<div class="table-wrap"><table><thead><tr>' + head.map(function (c) { return "<th>" + inline(c) + "</th>"; }).join("") +
          "</tr></thead><tbody>" + body.map(function (r) {
            return "<tr>" + r.map(function (c) { return "<td>" + inline(c) + "</td>"; }).join("") + "</tr>";
          }).join("") + "</tbody></table></div>");
      } else if (/^#{1,4}\s/.test(line)) {
        var level = line.match(/^#+/)[0].length;
        out.push("<h" + level + ">" + inline(line.replace(/^#+\s*/, "")) + "</h" + level + ">");
        i++;
      } else if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) {
        out.push("<hr>");
        i++;
      } else if (/^>\s?/.test(line)) {
        var quote = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) { quote.push(lines[i].replace(/^>\s?/, "")); i++; }
        out.push("<blockquote>" + renderMarkdown(quote.join("\n")) + "</blockquote>");
      } else if (LIST.test(line)) {
        var ordered = /^\s*\d+[.)]/.test(line);
        var items = [];
        while (i < lines.length && (LIST.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
          if (LIST.test(lines[i])) items.push(lines[i].replace(LIST, ""));
          else items[items.length - 1] += " " + lines[i].trim();
          i++;
        }
        var tag = ordered ? "ol" : "ul";
        out.push("<" + tag + ">" + items.map(function (it) { return "<li>" + inline(it) + "</li>"; }).join("") + "</" + tag + ">");
      } else if (line.trim() === "") {
        i++;
      } else {
        var para = [];
        while (i < lines.length && lines[i].trim() !== "" && !BLOCK_START.test(lines[i]) && !LIST.test(lines[i])) {
          para.push(lines[i]);
          i++;
        }
        out.push("<p>" + para.map(inline).join("<br>") + "</p>");
      }
    }
    return out.join("\n");
  }

  window.renderMarkdown = renderMarkdown;
})();
