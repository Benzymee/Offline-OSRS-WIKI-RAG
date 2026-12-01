(function () {
  const q = document.getElementById('q'), hits = document.getElementById('hits');
  if (!q) return;
  let index = null, loading = null;
  function load() {
    if (index) return Promise.resolve(index);
    if (!loading) loading = fetch('/data/index.json').then(r => r.json()).then(rows => index = rows).catch(() => index = []);
    return loading;
  }
  q.addEventListener('input', () => {
    const text = q.value.trim().toLowerCase();
    if (!text) { hits.innerHTML = ''; return; }
    load().then(rows => {
      const out = [];
      for (const r of rows) {
        if (r[1].toLowerCase().includes(text) || r[0].includes(text)) { out.push(r); if (out.length >= 80) break; }
      }
      hits.innerHTML = out.length ? out.map(r =>
        '<a class="hit" href="/wiki/' + r[0] + '.html">' + r[1].replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])) + '</a>'
      ).join('') : '<p class="dim">No matches.</p>';
    });
  });
})();
