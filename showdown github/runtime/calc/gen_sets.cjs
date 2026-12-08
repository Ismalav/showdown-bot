// Sets probables par espece (comme Calcdex) a partir des stats d'utilisation Smogon.
// usage : node gen_sets.js <stats.json> <out.json>
const fs = require('fs');
const [statsFile, outFile] = process.argv.slice(2);
const data = JSON.parse(fs.readFileSync(statsFile, 'utf8')).data;
const id = (s) => String(s).toLowerCase().replace(/[^a-z0-9]/g, '');
const top = (o, n) => Object.entries(o || {}).filter(([k]) => k && k !== 'nothing').sort((a, b) => b[1] - a[1]).slice(0, n);
const STAT = ['hp', 'atk', 'def', 'spa', 'spd', 'spe'];
const out = {};
for (const [name, v] of Object.entries(data)) {
  if (!v['Raw count'] || v['Raw count'] < 3) continue;
  const total = Object.values(v.Items || {}).reduce((a, b) => a + b, 0) || 1;
  const [spread] = top(v.Spreads, 1)[0] || ['Hardy:0/0/0/0/0/0'];
  const [nature, pts] = spread.split(':');
  const evs = {}; pts.split('/').forEach((x, i) => { if (+x) evs[STAT[i]] = +x; });
  const items = top(v.Items, 3).map(([k, w]) => [k, +(w / total).toFixed(3)]);
  out[id(name)] = {
    name,
    ability: (top(v.Abilities, 1)[0] || [''])[0],
    item: items.length ? items[0][0] : '',
    items,
    nature, evs,
    moves: top(v.Moves, 8).map(([k]) => k),
  };
}
fs.writeFileSync(outFile, JSON.stringify(out));
console.log('sets', Object.keys(out).length);
