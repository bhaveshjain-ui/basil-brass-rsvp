// Shared helpers. Text is always set with textContent so file contents are never parsed as HTML.
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
}

function duration(min) {
  const h = Math.floor(min / 60), m = min % 60;
  if (h && m) return min + " minutes (" + h + " h " + m + " min)";
  if (h) return min + " minutes (" + h + " h)";
  return min + " minutes";
}

function detailList(pairs) {
  const dl = el("dl");
  pairs.forEach(function (p) {
    dl.appendChild(el("dt", null, p[0]));
    dl.appendChild(el("dd", null, p[1]));
  });
  return dl;
}

function statTiles(pairs) {
  const stats = el("div", "stats");
  pairs.forEach(function (p) {
    const d = el("div");
    d.appendChild(el("span", null, String(p[1])));
    d.appendChild(document.createTextNode(p[0]));
    stats.appendChild(d);
  });
  return stats;
}

function errorCard(data, heading) {
  const card = el("section", "card bad");
  card.appendChild(el("h2", null, "✗ " + heading));
  if (data.filename) card.appendChild(el("p", "muted", data.filename));
  const ul = el("ul");
  data.errors.forEach(function (e) { ul.appendChild(el("li", null, e)); });
  card.appendChild(ul);
  return card;
}
