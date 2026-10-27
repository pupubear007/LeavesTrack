// small helpers shared by all pages
async function api(url, body) {
  const opt = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const r = await fetch(url, opt);
  let j = {};
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function $(s, el) { return (el || document).querySelector(s); }
function $$(s, el) { return Array.from((el || document).querySelectorAll(s)); }
function show(el, text) { el.textContent = text; el.style.display = text ? 'block' : 'none'; }
function fmt(v, d) {
  if (v === '' || v === null || v === undefined) return '';
  const n = Number(v); return isNaN(n) ? v : n.toFixed(d === undefined ? 1 : d);
}
async function pick(inputId, kind, prompt) {
  const j = await api('/api/pick', { kind: kind || 'folder', prompt: prompt || 'Choose a folder' });
  if (j.path) $('#' + inputId).value = j.path;
  else if (!navigator.platform.includes('Mac')) alert('Type or paste the full path.');
}
