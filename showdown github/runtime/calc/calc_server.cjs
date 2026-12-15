// Calculateur de degats pour le bot (le meme moteur que le calc Smogon et Calcdex).
// Lit une requete JSON par ligne sur stdin, repond une ligne JSON sur stdout.
//   {"op":"team","text":"<equipe exportee>"}          -> retient nos sets exacts
//   {"op":"turn","me":{...},"opp":{...},"field":{...}}  -> degats des deux cotes + vitesses
const path = require('path');
const readline = require('readline');
const { calculate, Pokemon, Move, Field, Generations, toID } = require('@smogon/calc');
const { getFinalSpeed } = require('@smogon/calc/dist/mechanics/util');

const gen = Generations.get(0); // 0 = Pokemon Champions
const SETS = require(path.join(__dirname, 'sets_bss.json'));
let Teams = null;
let Dex = null;
try {
  ({ Teams, Dex } = require(path.join(__dirname, '..', 'pokemon-showdown', 'dist', 'sim')));
} catch (e) { /* sans Showdown : pas d'import d'equipe, megas via le nom de la pierre */ }
const dex = Dex ? Dex.forFormat('gen9championsbssregmd') : null;

let mySets = {};

const STATUS = { brn: 'brn', par: 'par', psn: 'psn', tox: 'tox', slp: 'slp', frz: 'frz' };
const WEATHER = { sunnyday: 'Sun', raindance: 'Rain', sandstorm: 'Sand', snowscape: 'Snow', snow: 'Snow', hail: 'Snow',
  desolateland: 'Harsh Sunshine', primordialsea: 'Heavy Rain', deltastream: 'Strong Winds' };
const TERRAIN = { electricterrain: 'Electric', grassyterrain: 'Grassy', psychicterrain: 'Psychic', mistyterrain: 'Misty' };

function megaForme(species, item) {
  if (!item) return null;
  if (dex) {
    const it = dex.items.get(item);
    if (it.exists && it.megaStone) {
      const forme = typeof it.megaStone === 'string' ? it.megaStone : Object.values(it.megaStone)[0];
      return forme;
    }
  }
  return null;
}

const itemName = (x) => { if (!x) return ''; const it = gen.items.get(toID(x)); return it ? it.name : ''; };
const abilityName = (x) => { if (!x) return ''; const a = gen.abilities.get(toID(x)); return a ? a.name : ''; };

function speciesOk(name) {
  const s = gen.species.get(toID(name));
  return s ? s.name : null;
}

function guessSet(species) {
  return SETS[toID(species)] || SETS[toID(species.split('-')[0])] || null;
}

// Construit un Pokemon du calc. who = 'me' (set exact) ou 'opp' (set probable + infos revelees).
function build(p, who) {
  const known = who === 'me' ? (mySets[toID(p.species)] || mySets[toID(p.base || '')]) : null;
  let name = p.forme || p.species;
  let item = p.item || (known && known.item) || '';
  if (p.mega || p.willMega) {
    const m = megaForme(name, p.megaItem || item || (guessSet(name) || {}).item);
    if (m) { name = m; item = p.megaItem || item; }
  }
  name = speciesOk(name) || speciesOk(p.species);
  if (!name) return null;
  const guess = who === 'opp' ? (guessSet(name) || guessSet(p.species)) : null;
  const src = known || guess || {};
  if (!item) item = src.item || '';
  const sp = gen.species.get(toID(name));
  let ability = p.ability || src.ability || '';
  if (/-Mega/.test(name) && sp.abilities) ability = sp.abilities[0];
  item = itemName(item);
  ability = abilityName(ability);
  const opts = {
    level: p.level || 50,
    nature: src.nature || 'Hardy',
    evs: src.evs || {},
    item: item || undefined,
    ability: ability || undefined,
    boosts: p.boosts || {},
    status: STATUS[p.status] || '',
    alliesFainted: p.alliesFainted || 0,
  };
  const mon = new Pokemon(gen, name, opts);
  if (p.hpFrac != null) mon.originalCurHP = Math.max(1, Math.round(mon.maxHP() * p.hpFrac));
  if (p.curHP != null) mon.originalCurHP = p.curHP;
  return mon;
}

function sideOf(s = {}) {
  return { isReflect: !!s.reflect, isLightScreen: !!s.lightscreen, isAuroraVeil: !!s.auroraveil, isTailwind: !!s.tailwind };
}

function field(f, attackerSide, defenderSide) {
  return new Field({
    gameType: 'Singles',
    weather: WEATHER[f.weather] || undefined,
    terrain: TERRAIN[f.terrain] || undefined,
    attackerSide: sideOf(attackerSide),
    defenderSide: sideOf(defenderSide),
  });
}

function damages(att, def, moves, fld) {
  const out = {};
  const maxHP = def.maxHP();
  for (const id of moves) {
    try {
      const mv = new Move(gen, id);
      if (!mv || mv.category === 'Status') continue;
      const r = calculate(gen, att, def, mv, fld);
      const range = r.range();
      out[toID(id)] = { min: range[0] / maxHP, max: range[1] / maxHP, priority: mv.priority || 0 };
    } catch (e) { /* attaque inconnue du calc : ignoree */ }
  }
  return out;
}

function turn(req) {
  const f = req.field || {};
  const me = build(req.me, 'me');
  const opp = build(req.opp, 'opp');
  if (!me || !opp) return { ok: false, error: 'species' };
  const fMe = field(f, f.mySide, f.oppSide);
  const fOpp = field(f, f.oppSide, f.mySide);
  const guess = guessSet(opp.name) || guessSet(req.opp.species) || {};
  const oppMoves = Array.from(new Set([...(req.opp.moves || []), ...((guess.moves || []).slice(0, 6))]));
  const mySpe = getFinalSpeed(gen, me, fMe, fMe.attackerSide);
  // Vitesse adverse sans objet devine (le Mouchoir Choix est signale a part).
  const oppNoItem = opp.clone(); if (!req.opp.item) oppNoItem.item = undefined;
  const oppSpe = getFinalSpeed(gen, oppNoItem, fOpp, fOpp.attackerSide);
  const scarf = !req.opp.item && (guess.items || []).some(([it, w]) => it === 'choicescarf' && w >= 0.15);
  return {
    ok: true,
    me: { species: me.name, hp: me.curHP(), maxHP: me.maxHP(), spe: mySpe },
    opp: { species: opp.name, hp: opp.curHP(), maxHP: opp.maxHP(), spe: oppSpe, maybeScarf: scarf, item: opp.item || '' },
    myMoves: damages(me, opp, req.me.moves || [], fMe),
    oppMoves: damages(opp, me, oppMoves, fOpp),
  };
}

function handle(req) {
  if (req.op === 'ping') return { ok: true };
  if (req.op === 'team') {
    mySets = {};
    if (Teams && req.text) {
      for (const s of Teams.import(req.text) || []) {
        mySets[toID(s.species)] = { nature: s.nature, evs: s.evs, item: s.item, ability: s.ability };
      }
    }
    return { ok: true, n: Object.keys(mySets).length };
  }
  if (req.op === 'turn') return turn(req);
  return { ok: false, error: 'op' };
}

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', (line) => {
  let res;
  try { res = handle(JSON.parse(line)); } catch (e) { res = { ok: false, error: String(e && e.message || e) }; }
  process.stdout.write(JSON.stringify(res) + '\n');
});
