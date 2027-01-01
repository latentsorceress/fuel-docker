'use strict';
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let writes = 0;                          // changes sent so far, see the start of the app at the bottom
const api = async (path, opts = {}) => {
  if (opts.method) writes++;
  const r = await fetch('/api' + path, { headers: { 'Content-Type': 'application/json' }, ...opts, body: opts.body ? JSON.stringify(opts.body) : undefined });
  if (r.status === 401) { localStorage.removeItem('snap'); location.href = '/login'; return new Promise(() => {}); }
  if (!r.ok) { let d = ''; try { d = (await r.json()).detail || ''; } catch (_) {} const e = new Error(d || r.status); e.status = r.status; throw e; }
  return r.json();
};
const iso = d => { const z = new Date(d.getTime() - d.getTimezoneOffset() * 60000); return z.toISOString().slice(0, 10); };
const fromIso = s => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
const fmt = (n, d = 0) => Number(n || 0).toLocaleString(undefined, { maximumFractionDigits: d });

const S = { tab: 'diary', day: iso(new Date()), meta: null, diary: null, lastMeal: localStorage.getItem('lastMeal') || guessMeal() };

function guessMeal() { const h = new Date().getHours(); return h < 10 ? 'breakfast' : h < 14 ? 'lunch' : h < 17 ? 'snacks' : 'dinner'; }

function toast(msg, undo) {
  const t = $('#toast');
  t.innerHTML = `<span>${esc(msg)}</span>${undo ? '<button>Undo</button>' : ''}`;
  t.classList.remove('hidden');
  clearTimeout(toast.t);
  if (undo) $('button', t).onclick = async () => { t.classList.add('hidden'); await undo(); };
  toast.t = setTimeout(() => t.classList.add('hidden'), 5000);
}

// ------------------------------------------------------------ diary
async function loadDiary() {
  const day = S.day, d = await api('/diary?day=' + day);
  if (day !== S.day) return;                                // moved on to another day meanwhile
  S.diary = d; render();
  if ((S.meta.layout || []).some(sec => sec.keys.includes('steps'))) syncSteps();
}

// Android app only: daily steps come from the phone's step counter (see Steps.kt).
let stepsAt = 0, stepsManual = false;
function syncSteps(manual) {
  if (!(window.FuelNative && FuelNative.steps)) return;
  if (!manual && Date.now() - stepsAt < 60000) return;
  stepsAt = Date.now(); stepsManual = !!manual; FuelNative.steps();
}
window.onNativeSteps = async r => {
  const say = m => stepsManual && toast(m);
  if (r.status === 'nosensor') return say('This phone has no step counter.');
  if (r.status === 'denied') return say('Allow "Physical activity" for Fuel in the phone settings to count steps.');
  if (r.status !== 'ok') return say('Could not read the step counter.');
  try {
    for (const p of r.past || []) { await api('/track', { method: 'POST', body: { day: p.day, key: 'steps', value: p.steps } }); FuelNative.ackSteps(p.day); }
    const t = await api('/track', { method: 'POST', body: { day: r.day, key: 'steps', value: r.steps } });
    if (S.tab === 'diary' && S.day === r.day && S.diary) { S.diary.track = t.track; renderDiary(); }
    say(`Today: ${fmt(r.steps)} steps`);
  } catch (e) { say(e.message || 'Could not save steps'); }
};

// Settings > Preferences in the Android app: count all day (needs a service on the phone) and whether its notification shows.
window.onNativeStepsCfg = c => {
  const el = $('#stpcfg'); if (!el || !c.sensor) return;
  const sw = (id, on) => `<div class="seg" id="${id}"><button data-v="1" class="${on ? 'on' : ''}">On</button><button data-v="" class="${on ? '' : 'on'}">Off</button></div>`;
  el.innerHTML = `<span class="lbl" style="margin-top:14px">Count steps all day</span>${sw('stpall', c.allDay)}
    <div class="sub" style="color:var(--mute)">${c.allDay ? 'Steps are counted even when Fuel is closed, also after the phone restarts.' : 'Off: steps count from the first time you open Fuel each day.'}</div>
    ${c.allDay ? `<span class="lbl" style="margin-top:14px">Show the “Counting steps” notification</span>${sw('stpnot', c.notif)}<div class="sub" style="color:var(--mute)">Silent. Counting works the same without it. ${c.notif ? 'Off opens the phone’s notification settings for Fuel, where you turn it off.' : ''}</div>` : ''}`;
  const bind = (id, cur, go) => { const b = $('#' + id); if (b) b.onclick = e => { const v = e.target.dataset.v; if (v != null && !!v !== cur) go(!!v); }; };
  bind('stpall', c.allDay, on => FuelNative.setStepsAllDay(on)); bind('stpnot', c.notif, on => FuelNative.setStepsNotif(on));
  if (c.denied) toast('Allow "Physical activity" for Fuel in the phone settings to count steps.');
};

function dayLabel() {
  const d = fromIso(S.day), today = iso(new Date());
  const diff = Math.round((fromIso(S.day) - fromIso(today)) / 864e5);
  const nm = diff === 0 ? 'Today' : diff === -1 ? 'Yesterday' : diff === 1 ? 'Tomorrow' : d.toLocaleDateString(undefined, { weekday: 'long' });
  return `${nm}<small>${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })}</small>`;
}

function bar(val, target, color, goal) {      // goal: reaching/exceeding the target is good, so never turn red
  const pct = target ? Math.min(100, val / target * 100) : 0;
  return `<div class="bar ${!goal && target && val > target * 1.05 ? 'over' : ''}"><i style="width:${pct}%;${color ? 'background:' + color : ''}"></i></div>`;
}

// ------------------------------------------------------------ pinned metrics + manual trackers
const unitLbl = u => u === 'ug' ? 'µg' : u;
const trackerDef = k => (S.meta.trackers || []).find(t => t.key === k);

function pinRow(k) {
  const t = S.diary.totals, tg = S.meta.targets, tr = S.diary.track || {};
  const n = S.meta.nutrients.find(x => x.key === k), d = trackerDef(k);
  if (n) {
    const v = t[k] || 0, target = tg[k];
    return `<div class="nut"><span>${n.label}</span><span>${fmt(v, v < 10 ? 1 : 0)}${target ? ' / ' + fmt(target, target < 10 ? 1 : 0) : ''} ${unitLbl(n.unit)}</span>${target ? bar(v, target) : ''}</div>`;
  }
  if (d) {
    const v = (tr[k] || {}).v, has = v != null;
    return `<div class="nut pin" data-trk="${esc(k)}"><span>${esc(d.label)}</span><span>${has ? fmt(v, v < 10 ? 1 : 0) : '–'}${d.target ? ' / ' + fmt(d.target, d.target < 10 ? 1 : 0) : ''} ${esc(unitLbl(d.unit))} <b class="pplus">+</b></span>${d.target ? bar(v || 0, d.target, null, true) : ''}</div>`;
  }
  return '';
}

function pinsCard() {
  const lay = (S.meta.layout || []).filter(sec => sec.keys.length);
  if (!lay.length) return `<div class="card"><h2>Metrics <a href="#" id="pinedit" style="float:right;font-weight:400;text-transform:none;letter-spacing:0;color:var(--acc);text-decoration:none">Edit</a></h2><div class="empty">Pin metrics like caffeine or water here.</div></div>`;
  return lay.map((sec, i) => `<div class="card"><h2>${esc(sec.title || 'Metrics')}${i === 0 ? ' <a href="#" id="pinedit" style="float:right;font-weight:400;text-transform:none;letter-spacing:0;color:var(--acc);text-decoration:none">Edit</a>' : ''}</h2>${sec.keys.map(pinRow).join('')}</div>`).join('');
}

function bindPins() {
  const e = $('#pinedit'); if (e) e.onclick = ev => { ev.preventDefault(); localStorage.setItem('settingsTab', 'metrics'); setTab('settings'); };
  document.querySelectorAll('[data-trk]').forEach(r => r.onclick = () => trackSheet(r.dataset.trk));
}

function trackSheet(key) {
  const d = trackerDef(key), cur = (S.diary.track || {})[key] || { v: null, entries: [] };
  const u = unitLbl(d.unit), steps = d.amounts || [];
  openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Close">✕</button><b>${esc(d.label)}</b></div><div class="body">
    <div class="sub" style="color:var(--mute)">${dayLabel().replace(/<small>.*<\/small>/, '')} · ${d.agg === 'sum' ? 'adds up through the day' : 'one reading per day, a new one replaces it'}</div>
    <h2 style="margin:10px 0">${cur.v != null ? fmt(cur.v, 1) : '–'} ${esc(u)}${d.target ? ' <span style="color:var(--mute);font-weight:400">/ ' + fmt(d.target, 1) + '</span>' : ''}</h2>
    ${cur.food ? `<div class="sub" style="color:var(--mute)">Includes ${fmt(cur.food, 1)} ${esc(u)} from drinks logged in your diary (water, coffee, tea, milk...).</div>` : ''}
    ${steps.length ? `<div class="seg" id="tq">${steps.map(v => `<button data-v="${v}">+${fmt(v, 2)}</button>`).join('')}<button id="tqe">Edit amounts</button></div>` : ''}
    <span class="lbl">${d.agg === 'sum' ? 'Add amount' : 'Reading'} (${esc(u)})</span>
    <div class="qtyrow"><input id="tv" type="number" inputmode="decimal" step="any" style="width:auto;flex:1;text-align:left;font-size:16px;font-weight:400"><button class="btn" id="tgo">${d.agg === 'sum' ? 'Add' : 'Save'}</button></div>
    ${cur.entries.length ? `<h2 style="margin-top:16px">${d.agg === 'sum' ? "Today's entries" : "Today's reading"}</h2>${cur.entries.map(en => `<div class="trow"><input data-ev="${en.id}" type="number" inputmode="decimal" step="any" value="${en.v}" style="flex:1;width:auto"><span class="sub" style="color:var(--mute)">${esc(u)}</span><button class="btn ghost" data-es="${en.id}">Save</button><button class="btn ghost" data-del="${en.id}" aria-label="Delete">✕</button></div>`).join('')}` : ''}
    ${cur.food ? `<div class="sub" style="color:var(--mute);margin-top:10px">${fmt(cur.food, 1)} ${esc(u)} more comes from drinks in your food log; remove or edit those there.</div>` : ''}</div>`);
  const save = async v => {
    if (!isFinite(v)) return;
    const r = await api('/track', { method: 'POST', body: { day: S.day, key, value: v } });
    S.diary.track = r.track; closeSheet(); render(); toast(`${d.label}: ${fmt(r.track[key].v, 1)} ${u}`);
  };
  $('#x').onclick = closeSheet;
  $('#tgo').onclick = () => save(parseFloat($('#tv').value));
  $('#tv').onkeydown = e => { if (e.key === 'Enter') $('#tgo').click(); };
  const qe = $('#tqe'); if (qe) qe.onclick = ev => { ev.stopPropagation(); amountsSheet(key); };
  const q = $('#tq'); if (q) q.onclick = e => e.target.dataset.v && save(parseFloat(e.target.dataset.v));
  document.querySelectorAll('#sheet [data-es]').forEach(b => b.onclick = async () => {
    const v = parseFloat(document.querySelector(`[data-ev="${b.dataset.es}"]`).value); if (!isFinite(v)) return;
    const r = await api('/track/' + b.dataset.es, { method: 'PATCH', body: { value: v } }); S.diary.track = r.track; closeSheet(); render(); toast('Updated');
  });
  document.querySelectorAll('#sheet [data-del]').forEach(b => b.onclick = async () => {
    const r = await api('/track/' + b.dataset.del, { method: 'DELETE' }); S.diary.track = r.track; closeSheet(); render();
  });
  if (d.agg === 'last') setTimeout(() => $('#tv').focus(), 50);
}

// Choose the quick-add buttons of a tracker, e.g. the sizes of your own glass and bottle.
function amountsSheet(key) {
  const d = trackerDef(key), u = unitLbl(d.unit);
  openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Back">‹</button><b style="flex:1">${esc(d.label)} amounts</b><button class="btn" id="go">Save</button></div><div class="body">
    <div class="sub" style="color:var(--mute);margin-bottom:10px">Your one-tap amounts in ${esc(u)}, such as your usual glass or bottle. Leave a box empty to have fewer buttons.</div>
    <div class="grid2">${[0, 1, 2, 3, 4, 5].map(i => `<div><span class="lbl">Button ${i + 1}</span><input data-am type="number" inputmode="decimal" step="any" min="0" value="${d.amounts[i] ?? ''}"></div>`).join('')}</div>
    <button class="btn ghost" style="width:100%;margin-top:14px" id="amreset">Reset to defaults</button></div>`);
  const put = async amounts => {
    try { S.meta = await api(`/trackers/${encodeURIComponent(key)}/amounts`, { method: 'PUT', body: { amounts } }); trackSheet(key); toast('Amounts saved'); }
    catch (e) { toast(e.message || 'Could not save'); }
  };
  $('#x').onclick = () => trackSheet(key);
  $('#go').onclick = () => {
    const v = [...document.querySelectorAll('[data-am]')].filter(i => i.value !== '' || i.validity.badInput).map(i => parseFloat(i.value));
    if (!v.length || v.some(x => !(x > 0))) return toast(v.length ? 'Amounts must be above zero' : 'Enter at least one amount');
    put(v);
  };
  $('#amreset').onclick = () => put([]);
}

// Weight of the day shown. Until it is logged, the row shows the last one before it.
const toUnit = kg => S.meta.weight_unit === 'lb' ? kg * 2.20462 : kg;
function weightCard() {
  if (S.day > iso(new Date())) return '';
  const w = S.diary.weight, has = w && w.day === S.diary.day, u = S.meta.weight_unit;
  return `<div class="card"><div class="nut pin" id="wrow" style="border-top:0;padding:0"><span>Weight</span><span>${has ? fmt(toUnit(w.kg), 1) + ' ' + u : w ? `Last: ${fmt(toUnit(w.kg), 1)} ${u}, ${shortDay(w.day)}` : '– ' + u} <b class="pplus">+</b></span></div></div>`;
}

function weightSheet() {
  const day = S.diary.day, w = S.diary.weight, has = w && w.day === day, u = S.meta.weight_unit;
  openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Close">✕</button><b style="flex:1">Weight</b><button class="btn" id="go">Save</button></div><div class="body">
    <div class="sub" style="color:var(--mute)">${dayLabel().replace(/<small>.*<\/small>/, '')} · one weight per day, a new one replaces it</div>
    <span class="lbl">Weight (${u})</span><input id="wv" type="number" inputmode="decimal" step="0.1" min="0" enterkeyhint="done" value="${has ? Math.round(toUnit(w.kg) * 10) / 10 : ''}">
    ${w && !has ? `<div class="sub" style="color:var(--mute);margin-top:4px;font-size:13px">Last: ${fmt(toUnit(w.kg), 1)} ${u}, ${shortDay(w.day)}</div>` : ''}</div>`);
  $('#x').onclick = closeSheet;
  $('#wv').onkeydown = e => { if (e.key === 'Enter') $('#go').click(); };
  $('#go').onclick = async () => {
    const v = parseFloat($('#wv').value); if (!(v > 0)) return toast('Enter your weight');
    $('#go').disabled = true;
    let r;
    try { r = await api('/weight', { method: 'POST', body: { day, kg: u === 'lb' ? v / 2.20462 : v } }); }
    catch (e) { if ($('#go')) $('#go').disabled = false; return toast(e.message || 'Could not save'); }
    S.meta = r.meta; closeSheet();
    const c = r.targets.changes || {}, st = r.targets.status;
    toast(('Weight saved\n' + (st === 'updated' ? (c.kcal ? `Calories: ${fmt(c.kcal[0])} → ${fmt(c.kcal[1])}` + (c.protein ? `\nProtein: ${fmt(c.protein[0])} → ${fmt(c.protein[1])} g` : '') : 'Targets updated.')
      : { same: 'Targets stay the same.', manual: 'Your own calorie and macro targets were kept.', no_profile: 'Fill in the calculator in Settings to have targets follow it.', invalid: 'Targets not changed: that weight is outside what the calculator accepts.' }[st] || '')).trim());
    if (S.tab === 'diary') await loadDiary();
  };
  setTimeout(() => $('#wv') && $('#wv').focus(), 50);
}

function renderDiary() {
  const t = S.diary.totals, tg = S.meta.targets;
  const kcal = t.kcal || 0, over = tg.kcal && kcal > tg.kcal;
  const pct = Math.min(1, kcal / (tg.kcal || 1)), C = 2 * Math.PI * 44;
  const mac = (k, name, color) => `<div class="mac"><div class="t"><span>${name}</span><span>${fmt(t[k])} / ${fmt(tg[k])} g</span></div>${bar(t[k] || 0, tg[k], color)}</div>`;
  let h = `<div class="datebar"><button id="prev">‹</button><div class="d" id="dpick">${dayLabel()}</div><button id="next">›</button></div>
  <div class="card hero"><div class="ring"><svg viewBox="0 0 100 100"><circle cx="50" cy="50" r="44" fill="none" stroke="var(--line)" stroke-width="9"/><circle cx="50" cy="50" r="44" fill="none" stroke="${over ? 'var(--over)' : 'var(--acc)'}" stroke-width="9" stroke-linecap="round" stroke-dasharray="${C * pct} ${C}"/></svg>
  <div class="n">${fmt(tg.kcal ? Math.abs(Math.round(tg.kcal) - Math.round(kcal)) : kcal)}<small>kcal${tg.kcal ? (over ? ' over' : ' left') : ''}</small></div></div>
  <div class="macros"><div class="mac"><div class="t"><span>Kcals</span><span>${fmt(kcal)}${tg.kcal ? ' / ' + fmt(tg.kcal) : ''}</span></div>${bar(kcal, tg.kcal)}</div>${mac('protein', 'Protein', 'var(--p)')}${mac('carbs', 'Carbs', 'var(--c)')}${mac('fat', 'Fat', 'var(--f)')}</div></div>`;
  h += pinsCard() + weightCard();
  for (const meal of S.meta.meals) {
    const es = S.diary.entries.filter(e => e.meal === meal);
    const mk = es.reduce((a, e) => a + (e.nutrients.kcal || 0), 0);
    h += `<div class="card meal"><div class="hd"><b>${meal}</b><span>${es.length ? fmt(mk) + ' kcal' : ''}</span><button class="add" data-add="${meal}" aria-label="Add food to ${meal}">+</button></div>`;
    if (!es.length) h += `<div class="empty">Nothing logged</div>`;
    for (const e of es) {
      h += `<div class="row" data-edit="${e.id}"><div class="m"><div class="nm">${esc(e.name)}</div><div class="sub">${fmt(e.qty, 2)} × ${esc(e.serving_label)}${e.brand ? ' · ' + esc(e.brand) : ''}</div></div><div class="k">${fmt(e.nutrients.kcal)}</div></div>`;
    }
    if (es.filter(e => e.food_id).length > 1) h += `<button class="link" data-mix="${meal}">Combine into one meal</button>`;
    h += `</div>`;
  }
  h += `<div class="card"><button class="btn ghost" id="copyy">Copy yesterday's log to this day</button></div>`;
  $('#view').innerHTML = h; keepSnap();
  $('#prev').onclick = () => shiftDay(-1);
  $('#next').onclick = () => shiftDay(1);
  $('#dpick').onclick = () => { const i = document.createElement('input'); i.type = 'date'; i.value = S.day; i.onchange = () => { if (i.value) { S.day = i.value; loadDiary(); } }; i.showPicker ? i.showPicker() : i.click(); };
  $('#copyy').onclick = async () => {
    const y = iso(new Date(fromIso(S.day).getTime() - 864e5));
    const r = await api('/diary/copy', { method: 'POST', body: { src: y, dst: S.day } });
    toast(r.copied ? `Copied ${r.copied} entries` : 'Yesterday was empty'); loadDiary();
  };
  bindPins();
  const wr = $('#wrow'); if (wr) wr.onclick = weightSheet;
  document.querySelectorAll('[data-add]').forEach(b => b.onclick = () => openAdd(b.dataset.add));
  document.querySelectorAll('[data-mix]').forEach(b => b.onclick = () => {
    const es = S.diary.entries.filter(e => e.meal === b.dataset.mix && e.food_id);
    mixForm(b.dataset.mix, { name: '', items: es.map(e => ({ eid: e.id, food_id: e.food_id, name: e.name, brand: e.brand, qty: e.qty, serving_label: e.serving_label, serving_grams: e.serving_grams, per100: e.per100, servings: e.servings })), entries: es });
  });
  document.querySelectorAll('[data-edit]').forEach(r => r.onclick = () => openEdit(S.diary.entries.find(e => e.id == r.dataset.edit)));
}

function shiftDay(n) { S.day = iso(new Date(fromIso(S.day).getTime() + n * 864e5 + 36e5)); loadDiary(); }

// ------------------------------------------------------------ sheets
function openSheet(html) { const s = $('#sheet'); s.innerHTML = html; s.classList.remove('hidden'); document.body.style.overflow = 'hidden'; syncBack(); return s; }
function closeSheet() { stopScan(); $('#sheet').classList.add('hidden'); $('#sheet').innerHTML = ''; document.body.style.overflow = ''; syncBack(); }

// The phone's Back button does what ‹ does: one sheet back, then from any tab to the Diary, and only then out of Fuel.
const canBack = () => !$('#sheet').classList.contains('hidden') || S.tab !== 'diary';
function goBack() {                       // -> false when there is nothing left to go back from
  const menu = $('#snav'), x = $('#sheet #x');
  if (menu && menu.open) menu.close();
  else if (x) x.click();
  else if (!$('#sheet').classList.contains('hidden')) closeSheet();
  else if (S.tab !== 'diary') setTab('diary');
  else return false;
  return true;
}
window.fuelBack = goBack;                 // the Android app asks this directly
// In a browser, Back walks the history. While something is open it holds a few spare entries, taken away again after.
// Several, because Chrome skips entries that are added without a tap in between, as when Back is pressed twice.
const SPARE = 3;
let spare = (history.state && history.state.fuel) || 0, leaving = false, tapped = true, backTimer;
function syncBack() {
  if (window.FuelNative) return;
  clearTimeout(backTimer);
  backTimer = setTimeout(() => {
    if (leaving) return;
    if (canBack()) { if (!spare || tapped) while (spare < SPARE) history.pushState({ fuel: ++spare }, ''); }
    else if (spare) { leaving = true; history.go(-spare); }
  }, 0);
}
for (const ev of ['pointerdown', 'keydown']) addEventListener(ev, () => { tapped = true; }, true);
addEventListener('popstate', () => {
  const was = spare; spare = (history.state && history.state.fuel) || 0;
  if (leaving) leaving = false;
  else if (spare < was) { tapped = false; goBack(); }
  syncBack();
});

const foodRow = (f, extra = '') => `<div class="row" data-food="${esc(f.id)}"><div class="m"><div class="nm">${esc(f.name)}</div>
  <div class="sub">${f.brand ? esc(f.brand) + ' · ' : ''}${f.qty && f.qty !== 1 ? fmt(f.qty, 2) + ' × ' : ''}${esc(f.serving)} · P${fmt(f.protein)} C${fmt(f.carbs)} F${fmt(f.fat)}${f.recipe ? '<span class="pill">meal</span>' : f.source === 'custom' ? '<span class="pill">mine</span>' : ''}</div></div>
  <div class="k">${fmt(f.kcal)}</div><button class="plus" data-quick="${esc(f.id)}" aria-label="Add">+</button></div>`;

// Search, with help for typos: nothing found = show the corrected search, few found = offer it above them.
async function searchFoods(q) {
  let r = await api('/search?q=' + encodeURIComponent(q)), head = '';
  if (r.suggest && !r.results.length) {
    const fixed = await api('/search?q=' + encodeURIComponent(r.suggest));
    if (fixed.results.length) { head = `<div class="empty">No matches for “${esc(q)}”. Showing <b>${esc(r.suggest)}</b>.</div>`; r = fixed; }
  } else if (r.suggest) head = `<button class="link" data-fix="${esc(r.suggest)}">Did you mean <b>${esc(r.suggest)}</b>?</button>`;
  return { items: r.results, head };
}
const bindFix = list => { const b = list.querySelector('[data-fix]'); if (b) b.onclick = () => { const q = $('#q'); q.value = b.dataset.fix; q.dispatchEvent(new Event('input')); }; };

async function openAdd(meal) {
  S.lastMeal = meal; localStorage.setItem('lastMeal', meal);
  let mode = 'recent';
  const s = openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Close">✕</button><input id="q" placeholder="Search foods or brands" enterkeyhint="search"><button class="iconbtn" id="scan" aria-label="Scan barcode"><svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"/><path d="M7 8v8M11 8v8M14 8v8M17 8v8" stroke-width="1.8"/></svg></button></div>
  <div class="body"><div class="seg" id="mealseg">${S.meta.meals.map(m => `<button data-m="${m}" class="${m === meal ? 'on' : ''}">${m}</button>`).join('')}</div>
  <div class="seg" id="aibar"><button data-ai="chat">✨ Log with AI</button><button data-ai="label">🏷 Scan label</button><button id="mkmeal">🥣 Make a meal</button></div><div id="list"></div></div>`);
  $('#x').onclick = closeSheet;
  $('#scan').onclick = () => scanSheet(meal);
  $('#aibar').onclick = e => { const k = e.target.dataset.ai; if (k) aiStart(k, () => meal); };
  $('#mkmeal').onclick = () => mixForm(meal);
  $('#mealseg').onclick = e => { if (e.target.dataset.m) { meal = e.target.dataset.m; S.lastMeal = meal; localStorage.setItem('lastMeal', meal); document.querySelectorAll('#mealseg button').forEach(b => b.classList.toggle('on', b.dataset.m === meal)); } };
  const list = $('#list');

  const bind = () => {
    list.querySelectorAll('[data-quick]').forEach(b => b.onclick = async ev => {
      ev.stopPropagation();
      const f = list._items.find(x => x.id === b.dataset.quick);
      await logFood(f.id, meal, f.qty || 1, f.serving, f.serving_grams, f.name);
      b.textContent = '✓';
    });
    list.querySelectorAll('[data-food]').forEach(r => r.onclick = () => pickFood(r.dataset.food, meal));
    const nb = $('#newfood'); if (nb) nb.onclick = () => customForm(meal, $('#q').value);
    const qa = $('#quickadd'); if (qa) qa.onclick = () => quickForm(meal);
  };
  const show = (items, head, tail = '') => { list._items = items; list.innerHTML = head + items.map(f => foodRow(f)).join('') + tail; bind(); };
  const tailBtns = `<div style="display:flex;gap:8px;margin-top:14px"><button class="btn ghost" style="flex:1" id="newfood">Create food</button><button class="btn ghost" style="flex:1" id="quickadd">Quick add kcal</button></div>`;

  const showRecent = async () => {
    const r = await api('/recent?limit=40');
    if (!list.isConnected || $('#q').value.trim().length > 1) return;             // a search was typed meanwhile
    if (!r.results.length) { list.innerHTML = `<div class="empty">Search above, or scan a barcode. Foods you log show up here with your usual serving, one tap to re-add.</div>` + tailBtns; bind(); return; }
    show(r.results, '<h2>Your usual foods</h2>', tailBtns);
  };
  let t;
  $('#q').oninput = e => {
    clearTimeout(t); const q = e.target.value.trim();
    if (q.length < 2) return showRecent();
    t = setTimeout(async () => {
      const r = await searchFoods(q);
      if (!list.isConnected || $('#q').value.trim() !== q) return;      // closed, or typed on meanwhile
      if (!r.items.length) { list.innerHTML = `<div class="empty">No matches for “${esc(q)}”.</div>` + tailBtns; bind(); return; }
      show(r.items, r.head, tailBtns); bindFix(list);
    }, 180);
  };
  $('#q').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
  showRecent();
  setTimeout(() => $('#q') && $('#q').focus(), 50);
}

const partsBody = r => ({ items: r.items.map(({ food_id, qty, serving_label, serving_grams }) => ({ food_id, qty, serving_label, serving_grams })), total_grams: r.total_grams });
async function logFood(id, meal, qty, label, grams, name, replace, parts) {
  const e = await api('/diary', { method: 'POST', body: { day: S.day, meal, food_id: id, qty, serving_label: label, serving_grams: grams, ...(parts ? parts.body() : {}), ...(replace ? { replace: replace.map(r => r.id) } : {}) } });
  toast(`Added ${name || e.name}`, async () => {
    for (const r of replace || []) await api('/diary', { method: 'POST', body: { day: r.day, meal: r.meal, food_id: r.food_id, qty: r.qty, serving_label: r.serving_label, serving_grams: r.serving_grams, ...(r.recipe ? partsBody(r.recipe) : {}) } });
    await api('/diary/' + e.id, { method: 'DELETE' }); loadDiary();
  });
  loadDiary();
  return e;
}

const isWhole = servings => servings.find(s => s.label.startsWith('whole meal'));

// The amounts inside a meal, editable for one diary entry. The saved meal is not touched.
function mealParts(recipe) {
  const items = recipe.items.map(i => ({ ...i, servings: i.servings.some(s => s.label === i.serving_label) ? i.servings : [{ label: i.serving_label, grams: i.serving_grams }, ...i.servings] }));
  const g = i => (i.qty || 0) * i.serving_grams, sum = () => items.reduce((a, i) => a + g(i), 0), was = sum(), base = recipe.total_grams || was;
  const p = {
    dirty: false,
    // finished weight: added water stays the same amount, cooked-off weight stays the same share
    total: () => Math.round((base >= was ? base + sum() - was : base * sum() / was) * 10) / 10,
    per100() { const o = {}, t = p.total(); for (const i of items) for (const k in i.per100) o[k] = (o[k] || 0) + (t ? i.per100[k] * g(i) / t : 0); return o; },
    body: () => p.dirty ? partsBody({ items: items.filter(i => i.qty > 0), total_grams: recipe.total_grams ? p.total() : null }) : {},
    ok: () => items.some(i => i.qty > 0),
    html: (link = '') => `<div class="card" style="margin-top:12px"><h2>What's in it ${link}</h2><div class="sub" style="color:var(--mute)">Poured more or less? Changes here count for this entry only.</div><div id="parts">${items.map((i, n) => `<div class="mixrow"><div class="src mixsrc"><span>${esc(i.name)}</span><small data-pk="${n}"></small></div>
      <div class="qtyrow"><input data-pq="${n}" type="number" inputmode="decimal" step="any" min="0" value="${i.qty || ''}" placeholder="0" aria-label="Amount of ${esc(i.name)}"><select data-ps="${n}" aria-label="Unit">${i.servings.map((s, x) => `<option value="${x}" ${s.label === i.serving_label ? 'selected' : ''}>${esc(s.label)}</option>`).join('')}</select></div></div>`).join('')}</div></div>`,
    // servings: the entry's amount menu (#qty and #srv), whose "whole meal" follows the changes
    bind(servings, changed) {
      const kc = () => items.forEach((i, n) => { $(`[data-pk="${n}"]`).textContent = `${fmt((i.per100.kcal || 0) * g(i) / 100)} kcal`; });
      const upd = () => {
        p.dirty = true; kc();
        const w = isWhole(servings), t = p.total(), at = $('#srv').value;
        if (w) {
          if (servings[at].label === '1 g' && Math.abs(parseFloat($('#qty').value) - w.grams) < .06) $('#qty').value = t;      // all of it stays all of it
          w.grams = t; w.label = `whole meal (${t} g)`; $('#srv').options[servings.indexOf(w)].textContent = w.label;
        }
        changed();
      };
      kc();
      $('#parts').oninput = e => { const n = e.target.dataset.pq; if (n != null) { items[n].qty = parseFloat(e.target.value) || 0; upd(); } };
      $('#parts').onchange = e => {
        const n = e.target.dataset.ps; if (n == null) return;
        const i = items[n], s = i.servings[e.target.value], w = g(i);
        i.qty = Math.round(w / s.grams * 100) / 100; i.serving_label = s.label; i.serving_grams = s.grams;      // same weight in the new unit
        $(`[data-pq="${n}"]`).value = i.qty || ''; upd();
      };
    },
  };
  return p;
}

// swap: `existing` is becoming this food. Keep the amount: the same serving if the new food has it, else the same weight.
// replace: entries of this day that a new meal takes the place of.
async function pickFood(id, meal, existing, swap, replace) {
  const f = await api('/food/' + encodeURIComponent(id));
  const saved = f.recipe;
  if (existing && !swap && f.recipe) {                                // the saved meal may have changed since; show what was logged
    f.per100 = existing.per100; f.servings = existing.servings.map(s => ({ ...s })); f.recipe = existing.recipe || f.recipe;
  }
  const parts = f.recipe && mealParts(f.recipe);
  f.parts = parts;
  const entry = existing;
  if (swap) {
    const same = entry.food_id && !/serving/i.test(entry.serving_label) && f.servings.find(s => s.label === entry.serving_label);   // "1 serving" differs per food
    if (same) existing = { ...entry, serving_grams: same.grams };
    else if (entry.food_id) {
      if (!f.servings.some(s => s.label === '1 g')) f.servings.push({ label: '1 g', grams: 1 });
      existing = { ...entry, qty: Math.round(entry.qty * entry.serving_grams * 10) / 10, serving_label: '1 g', serving_grams: 1 };
    } else existing = { ...entry, qty: 1, serving_label: f.default.label, serving_grams: f.default.grams };   // quick add: no real weight
  }
  let qty = existing ? existing.qty : f.recipe ? f.default.grams : 1;      // a meal starts at all of it, in grams
  let idx = Math.max(0, f.servings.findIndex(s => existing ? s.label === existing.serving_label : false));
  if (existing && !f.servings.some(s => s.label === existing.serving_label)) { f.servings.unshift({ label: existing.serving_label, grams: existing.serving_grams }); idx = 0; }
  const s = openSheet(`<div class="top"><button class="iconbtn" id="x">‹</button><b style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${existing && !swap ? 'Edit' : esc(f.name)}</b>${existing ? '<button class="btn" id="go">Save</button>' : ''}</div>
  <div class="body">${existing && !swap ? `<b>${esc(f.name)}</b>` : ''}<div class="sub" style="color:var(--mute)">${f.brand ? esc(f.brand) : ''}</div>
  ${parts ? parts.html('<a href="#" id="mixedit" class="hlink">Edit saved meal</a>') : ''}
  <span class="lbl">${f.recipe ? 'How much did you eat?' : 'Amount'}</span><div class="qtyrow"><input id="qty" type="number" inputmode="decimal" step="any" min="0" value="${qty}"><select id="srv">${f.servings.map((x, i) => `<option value="${i}" ${i === idx ? 'selected' : ''}>${esc(x.label)}</option>`).join('')}</select></div>
  <div class="big" id="big"></div>
  <div class="card" id="full"></div>
  ${existing ? '' : `<button class="btn" style="width:100%" id="go">Add to ${meal}</button>`}${replace ? `<div class="empty">Takes the place of the ${replace.length} separate entries.</div>` : ''}</div>`);
  if (f.recipe) $('#mixedit').onclick = ev => { ev.preventDefault(); mixForm(meal, { id: f.id, hidden: f.hidden, name: f.name, items: saved.items, total: saved.total_grams, saved: existing && !swap ? 'Meal saved. This entry stays as it was.' : 'Meal saved', back: () => existing && !swap ? openEdit(entry) : pickFood(id, meal, entry, swap, replace), entries: replace }); };
  if (f.recipe && !existing) $('#qty').onfocus = ev => ev.target.select();
  const calc = () => {
    const q = parseFloat($('#qty').value) || 0, sv = f.servings[$('#srv').value], g = q * sv.grams;
    const v = k => (f.per100[k] || 0) * g / 100;
    $('#big').innerHTML = [['kcal', 'kcal', 0], ['protein', 'protein', 1], ['carbs', 'carbs', 1], ['fat', 'fat', 1]].map(([k, l, d]) => `<div><b>${fmt(v(k), d)}</b><small>${l}</small></div>`).join('');
    $('#full').innerHTML = `<div class="sub" style="color:var(--mute);margin-bottom:4px">${fmt(g, 1)} g total</div>` + S.meta.nutrients.filter(n => f.per100[n.key] != null && !['kcal', 'protein', 'carbs', 'fat'].includes(n.key)).map(n => `<div class="nut"><span>${n.label}</span><span>${fmt(v(n.key), 1)} ${n.unit === 'ug' ? 'µg' : n.unit}</span></div>`).join('');
  };
  $('#qty').oninput = calc; $('#srv').onchange = calc; calc();
  if (parts) parts.bind(f.servings, () => { f.per100 = parts.per100(); calc(); });
  $('#x').onclick = () => swap ? changeFood(entry) : existing ? closeSheet() : openAdd(meal);
  $('#go').onclick = async () => {
    const q = parseFloat($('#qty').value); if (!(q > 0)) return;
    if (parts && !parts.ok()) return toast('Enter at least one amount');
    const sv = f.servings[$('#srv').value];
    if (existing) {
      await api('/diary/' + existing.id, { method: 'PATCH', body: { qty: q, serving_label: sv.label, serving_grams: sv.grams, ...(parts ? parts.body() : {}), ...(swap ? { food_id: f.id } : {}) } });
      closeSheet(); loadDiary(); if (swap) toast('Changed to ' + f.name);
    }
    else { closeSheet(); await logFood(f.id, meal, q, sv.label, sv.grams, f.name, replace, parts); }
  };
  return f;
}

const SCAN_ICON = '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"/><path d="M7 8v8M11 8v8M14 8v8M17 8v8" stroke-width="1.8"/></svg>';
// Search for one food and hand it to `pick`. Starts with the usual foods.
function foodSearch(o) {
  const { hint, sub, back, pick, skip } = o;
  openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Back">‹</button><input id="q" placeholder="${hint}" enterkeyhint="search"><button class="iconbtn" id="scan" aria-label="Scan barcode">${SCAN_ICON}</button></div>
  <div class="body"><div class="sub" style="color:var(--mute)">${esc(sub)}</div><div id="list" class="swap"></div></div>`);
  $('#x').onclick = back;
  $('#scan').onclick = () => scanSheet(null, { back: () => foodSearch(o), pick });
  const list = $('#list'), q = $('#q');
  let t, seq = 0;
  const load = async () => {
    const typed = q.value.trim(), text = typed.length > 1 ? typed : '', n = ++seq;
    const r = text ? await searchFoods(text) : { items: (await api('/recent?limit=40')).results, head: '<h2>Your usual foods</h2>' };
    if (n !== seq || !list.isConnected) return;            // a newer search has started, or the sheet was closed
    const items = r.items.filter(f => f.id !== skip);
    list.innerHTML = r.head + (items.map(f => foodRow(f)).join('') || `<div class="empty">${text ? `No matches for “${esc(text)}”.` : 'Search above.'}</div>`);
    list.querySelectorAll('[data-food]').forEach(el => el.onclick = () => pick(el.dataset.food));
    bindFix(list);
  };
  q.oninput = () => { clearTimeout(t); t = setTimeout(load, 180); };
  q.onkeydown = ev => { if (ev.key === 'Enter') q.blur(); };
  load();
  setTimeout(() => q.isConnected && q.focus(), 50);
}

// Pick a different food for an entry that is already in the diary.
function changeFood(e) {
  foodSearch({ hint: 'Change to…', sub: `Changing “${e.name}”`, skip: e.food_id, back: () => openEdit(e), pick: id => pickFood(id, e.meal, e, true) });
}

const asCopy = m => ({ name: m.name.trim() + ' copy', items: m.items, total: m.total, copy_of: m.id });
// Mix several foods into one meal that is then logged by the gram.
// m: {id, name, items, total, back, saved, entries}. saved = message after saving, entries = separate ones it replaces.
function mixForm(meal, m = { name: '', items: [] }, focus = -1) {
  m = { ...m, items: m.items.map(i => ({ ...i })) };
  openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Back">‹</button><b style="flex:1">${m.id ? 'Edit meal' : m.copy_of ? 'Duplicate meal' : 'Make a meal'}</b><button class="btn" id="go">Save</button></div><div class="body">
  <span class="lbl">Name</span><input id="n" value="${esc(m.name)}">
  <div class="card" style="margin-top:12px"><h2>What's in it</h2><div id="mi"></div><button class="btn ghost" style="width:100%;margin-top:8px" id="madd">+ Add food</button></div>
  <span class="lbl">Finished weight in g (optional)</span><input id="mt" type="number" inputmode="decimal" step="any" min="0" value="${m.total || ''}">
  <div class="sub" style="color:var(--mute);margin-top:4px;font-size:13px">Added water or cooked it? Weigh the finished meal without the bowl and enter that here.</div>
  <div class="big" id="big"></div><div class="empty" id="mper" style="text-align:center"></div>
  ${m.id && !m.hidden ? '<button class="btn ghost" style="width:100%" id="mdup">Duplicate meal</button><button class="btn danger" style="width:100%;margin-top:10px" id="mdel">Delete meal</button><div class="empty">Days where you logged it stay as they are.</div>' : ''}</div>`);
  if ($('#mdel')) $('#mdel').onclick = async () => {
    const url = '/custom/' + m.id.slice(2);
    await api(url, { method: 'DELETE' }); closeSheet(); refresh();
    toast(`Deleted ${m.name}`, async () => { await api(url + '?undo=true', { method: 'DELETE' }); refresh(); toast('Meal restored'); });
  };
  if ($('#mdup')) $('#mdup').onclick = () => { keep(); mixForm(meal, { ...asCopy(m), back: m.back, saved: 'Meal saved' }); };
  const grams = i => (parseFloat(i.qty) || 0) * i.serving_grams, keep = () => { m.name = $('#n').value; m.total = parseFloat($('#mt').value) || null; };
  const sums = () => {
    const g = m.items.reduce((a, i) => a + grams(i), 0), v = k => m.items.reduce((a, i) => a + (i.per100[k] || 0) * grams(i) / 100, 0), total = parseFloat($('#mt').value) || g;
    $('#big').innerHTML = [['kcal', 0], ['protein', 1], ['carbs', 1], ['fat', 1]].map(([k, d]) => `<div><b>${fmt(v(k), d)}</b><small>${k}</small></div>`).join('');
    $('#mper').textContent = total ? `Whole meal: ${fmt(total, 1)} g · ${fmt(v('kcal') / total * 100)} kcal per 100 g` : '';
    m.items.forEach((i, n) => { const el = $(`[data-kc="${n}"]`); if (el) el.textContent = `${fmt((i.per100.kcal || 0) * grams(i) / 100)} kcal`; });
  };
  const draw = () => {
    $('#mi').innerHTML = m.items.map((i, n) => {
      if (!i.servings.some(s => s.label === i.serving_label)) i.servings = [{ label: i.serving_label, grams: i.serving_grams }, ...i.servings];
      return `<div class="mixrow"><div class="row"><div class="m"><div class="nm">${esc(i.name)}</div><div class="sub">${i.brand ? esc(i.brand) + ' · ' : ''}<span data-kc="${n}"></span></div></div><button class="iconbtn" data-rm="${n}" aria-label="Remove ${esc(i.name)}">✕</button></div>
      <div class="qtyrow"><input data-q="${n}" type="number" inputmode="decimal" step="any" min="0" value="${i.qty || ''}" aria-label="Amount of ${esc(i.name)}"><select data-s="${n}" aria-label="Unit">${i.servings.map((s, x) => `<option value="${x}" ${s.label === i.serving_label ? 'selected' : ''}>${esc(s.label)}</option>`).join('')}</select></div></div>`;
    }).join('') || '<div class="empty">Add each food and how much of it went in.</div>';
    sums();
  };
  draw();
  if (focus >= 0) setTimeout(() => { const el = $(`[data-q="${focus}"]`); if (el) { el.focus(); el.scrollIntoView({ block: 'center' }); } }, 50);
  $('#mi').oninput = e => { const n = e.target.dataset.q; if (n != null) { m.items[n].qty = parseFloat(e.target.value) || 0; sums(); } };
  $('#mi').onchange = e => {
    const n = e.target.dataset.s; if (n == null) return;
    const i = m.items[n], s = i.servings[e.target.value]; i.serving_label = s.label; i.serving_grams = s.grams;
    if (!i.qty && s.label !== '1 g') i.qty = 1;
    draw();
  };
  $('#mi').onclick = e => { const n = e.target.dataset.rm; if (n != null) { m.items.splice(n, 1); draw(); } };
  $('#mt').oninput = sums;
  $('#x').onclick = m.back || (m.entries ? closeSheet : () => openAdd(meal));
  $('#madd').onclick = () => {
    keep();
    foodSearch({ hint: 'Search foods or brands', sub: 'Add to ' + (m.name || 'your meal'), skip: m.id, back: () => mixForm(meal, m), pick: async id => {
      const f = await api('/food/' + encodeURIComponent(id));
      const g = f.servings.find(s => s.label === '1 g') || { label: '1 g', grams: 1 };
      m.items.push({ food_id: f.id, name: f.name, brand: f.brand, qty: 0, serving_label: g.label, serving_grams: g.grams, per100: f.per100, servings: f.servings });
      mixForm(meal, m, m.items.length - 1);
    } });
  };
  $('#go').onclick = async () => {
    keep();
    if (!m.name.trim()) { $('#n').focus(); return toast('Give the meal a name'); }
    if (!m.items.length) return toast('Add at least one food');
    const empty = m.items.findIndex(i => !(i.qty > 0)); if (empty >= 0) { $(`[data-q="${empty}"]`).focus(); return toast('Enter how much ' + m.items[empty].name); }
    $('#go').disabled = true;                       // a double tap must not make two meals
    try {
      const f = await api('/recipe' + (m.id ? '/' + m.id.slice(2) : ''), { method: m.id ? 'PUT' : 'POST', body: { name: m.name, total_grams: m.total, copy_of: m.id ? undefined : m.copy_of, items: m.items.map(({ food_id, qty, serving_label, serving_grams, eid }) => ({ food_id, qty, serving_label, serving_grams, entry: eid })) } });
      if (m.back) { if (m.saved) toast(m.saved); return m.back(); }
      const used = (m.entries || []).filter(e => m.items.some(i => i.eid === e.id));      // a food taken out of the mix stays in the diary
      await pickFood(f.id, meal, undefined, undefined, used.length ? used : undefined);
    } catch (err) { if ($('#go')) $('#go').disabled = false; toast(err.message || 'Could not save'); }
  };
}
const changeBtn = e => {
  const b = document.createElement('button'); b.className = 'btn ghost'; b.id = 'chg'; b.textContent = 'Change food';      // sits in the sheet's top bar
  b.onclick = () => changeFood(e); return b;
};

// Choose day, meal and amount for something that goes into the diary.
// o: {title, base: nutrients of baseGrams, baseGrams, servings, qty, label, meal, button, back, save(body) -> entry, done}
function placeSheet(o) {
  const servings = o.servings.map(s => ({ ...s })), parts = o.parts;
  if (parts && parts.dirty) { o.base = parts.per100(); o.baseGrams = 100; }
  const today = iso(new Date()), rel = n => iso(new Date(fromIso(today).getTime() + n * 864e5 + 36e5));
  const days = [['Yesterday', rel(-1)], ['Today', today], ['Tomorrow', rel(1)]];
  const idx = Math.max(0, servings.findIndex(s => s.label === o.label));
  let meal = o.meal;
  openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Back">‹</button><b style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(o.title)}</b></div>
  <div class="body"><span class="lbl">Day</span><div class="seg" id="cdays">${days.map(([n, d]) => `<button data-d="${d}">${n}</button>`).join('')}</div>
  <input id="cday" type="date" value="${today}" aria-label="Day">
  <span class="lbl">Meal</span><div class="seg" id="cmeal">${S.meta.meals.map(m => `<button data-m="${m}">${m}</button>`).join('')}</div>
  ${parts ? parts.html() : ''}
  <span class="lbl">${parts ? 'How much of it' : 'Amount'}</span><div class="qtyrow"><input id="qty" type="number" inputmode="decimal" step="any" min="0" value="${o.qty}"><select id="srv">${servings.map((x, i) => `<option value="${i}" ${i === idx ? 'selected' : ''}>${esc(x.label)}</option>`).join('')}</select></div>
  <div class="big" id="big"></div>
  <button class="btn" style="width:100%" id="go">${o.button}</button></div>`);
  const draw = () => {
    const g = (parseFloat($('#qty').value) || 0) * servings[$('#srv').value].grams, r = o.baseGrams ? g / o.baseGrams : 0;
    $('#big').innerHTML = [['kcal', 0], ['protein', 1], ['carbs', 1], ['fat', 1]].map(([k, d]) => `<div><b>${fmt((o.base[k] || 0) * r, d)}</b><small>${k}</small></div>`).join('');
    document.querySelectorAll('#cdays button').forEach(b => b.classList.toggle('on', b.dataset.d === $('#cday').value));
    document.querySelectorAll('#cmeal button').forEach(b => b.classList.toggle('on', b.dataset.m === meal));
  };
  $('#cdays').onclick = ev => { if (ev.target.dataset.d) { $('#cday').value = ev.target.dataset.d; draw(); } };
  $('#cmeal').onclick = ev => { if (ev.target.dataset.m) { meal = ev.target.dataset.m; draw(); } };
  $('#cday').onchange = draw; $('#qty').oninput = draw; $('#srv').onchange = draw; draw();
  if (parts) parts.bind(servings, () => { o.base = parts.per100(); o.baseGrams = 100; draw(); });
  $('#x').onclick = o.back;
  $('#go').onclick = async () => {
    const q = parseFloat($('#qty').value), day = $('#cday').value, sv = servings[$('#srv').value];
    if (!(q > 0)) return toast('Enter an amount');
    if (!day) return toast('Pick a day');
    if (parts && !parts.ok()) return toast('Enter at least one amount');
    $('#go').disabled = true;                       // a double tap must not add it twice
    try {
      const c = await o.save({ day, meal, qty: q, serving_label: sv.label, serving_grams: sv.grams, ...(parts ? parts.body() : {}) });
      const nm = (days.find(d => d[1] === day) || [fromIso(day).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })])[0];
      closeSheet(); loadDiary();
      toast(`${o.done} ${nm}, ${meal}`, async () => { await api('/diary/' + c.id, { method: 'DELETE' }); loadDiary(); });
    } catch (err) { if ($('#go')) $('#go').disabled = false; toast(err.message || 'Could not save'); }
  };
}

// Copy one diary entry to another day and/or meal. The amount can be changed on the way; the original stays as it is.
function copySheet(e, servings = e.servings, qty = e.qty, label = e.serving_label, parts) {
  servings = servings.slice();
  if (!servings.some(s => s.label === e.serving_label || (parts && isWhole([s])))) servings.unshift({ label: e.serving_label, grams: e.serving_grams });
  placeSheet({ title: 'Copy ' + e.name, base: e.nutrients, baseGrams: e.qty * e.serving_grams, servings, qty, label, parts, meal: e.meal, button: 'Copy', done: 'Copied to',
    back: () => openEdit(e), save: body => api(`/diary/${e.id}/copy`, { method: 'POST', body }) });
}

// ------------------------------------------------------------ meals tab
async function loadMeals() { S.meals = (await api('/recipe')).results; render(); }
const refresh = () => S.tab === 'meals' ? loadMeals() : loadDiary();

function renderMeals() {
  const all = S.meals || [];
  $('#view').innerHTML = `<button class="btn" style="width:100%;margin-bottom:12px" id="newmeal">+ New meal</button>
    ${all.length > 6 ? `<input id="mq" placeholder="Find a meal" value="${esc(S.mealq || '')}" style="margin-bottom:12px">` : ''}
    <div class="card meal" id="mlist"></div>`;
  const draw = () => {
    const q = all.length > 6 ? (S.mealq || '').trim().toLowerCase() : '', ms = all.filter(m => !q || [m.name, ...m.items].some(t => t.toLowerCase().includes(q)));
    $('#mlist').innerHTML = ms.map(m => `<div class="row" data-meal="${esc(m.id)}"><div class="m"><div class="nm">${esc(m.name)}</div><div class="sub">${fmt(m.grams)} g · P${fmt(m.nutrients.protein)} C${fmt(m.nutrients.carbs)} F${fmt(m.nutrients.fat)}</div><div class="sub">${esc(m.items.join(', '))}</div><div class="acts"><button data-ed="${esc(m.id)}" aria-label="Edit ${esc(m.name)}">Edit</button><button data-dup="${esc(m.id)}" aria-label="Duplicate ${esc(m.name)}">Duplicate</button></div></div>
      <div class="k">${fmt(m.nutrients.kcal)}</div><button class="plus" data-log="${esc(m.id)}" aria-label="Add ${esc(m.name)} to the diary">+</button></div>`).join('')
      || `<div class="empty">${all.length ? 'No meal matches.' : 'No meals yet. A meal is several foods saved together, which goes into your diary as one item.'}</div>`;
  };
  draw();
  if ($('#mq')) $('#mq').oninput = e => { S.mealq = e.target.value; draw(); };
  const back = () => { closeSheet(); loadMeals(); };
  $('#newmeal').onclick = () => mixForm(S.lastMeal, { name: '', items: [], back, saved: 'Meal saved' });
  $('#mlist').onclick = async e => {
    const id = e.target.dataset.log || e.target.closest('[data-meal]')?.dataset.meal; if (!id) return;
    if (e.target.dataset.log) return logMeal(all.find(m => m.id === id));
    const f = await api('/food/' + encodeURIComponent(id));
    const m = { id: f.id, name: f.name, items: f.recipe.items, total: f.recipe.total_grams };
    mixForm(S.lastMeal, { ...(e.target.dataset.dup ? asCopy(m) : m), back, saved: 'Meal saved' });
  };
}

// Put a whole meal, or part of it, in the diary as one item.
function logMeal(m) {
  const whole = isWhole(m.servings);
  placeSheet({ title: 'Add ' + m.name, base: m.nutrients, baseGrams: m.grams, servings: [whole, ...m.servings.filter(s => s !== whole)], qty: 1, label: whole.label, parts: mealParts(m.recipe), meal: S.lastMeal,
    button: 'Add to diary', done: 'Added to', back: closeSheet, save: body => api('/diary', { method: 'POST', body: { ...body, food_id: m.id } }) });
}
const copyBtn = onclick => {
  const b = document.createElement('button'); b.className = 'btn ghost'; b.id = 'cp'; b.style.cssText = 'width:100%;margin-top:10px'; b.textContent = 'Copy to another day or meal';
  b.onclick = onclick; return b;
};

function openEdit(e) {
  if (e.food_id) return pickFood(e.food_id, e.meal, e).then(f => {
    if (!$('#go')) return;
    const del = document.createElement('button'); del.className = 'btn danger'; del.style.cssText = 'width:100%;margin-top:10px'; del.textContent = 'Delete entry';
    del.onclick = async () => { await api('/diary/' + e.id, { method: 'DELETE' }); closeSheet(); loadDiary(); };
    $('#sheet .body').append(copyBtn(() => copySheet(e, f.servings, $('#qty').value, f.servings[$('#srv').value].label, f.parts)), del);
    $('#go').before(changeBtn(e));
    const mv = document.createElement('div'); mv.className = 'seg'; mv.innerHTML = '<span class="lbl" style="width:100%">Move to</span>' + S.meta.meals.map(m => `<button data-m="${m}" class="${m === e.meal ? 'on' : ''}">${m}</button>`).join('');
    mv.onclick = async ev => { const m = ev.target.dataset.m; if (m && m !== e.meal) { await api('/diary/' + e.id, { method: 'PATCH', body: { meal: m } }); closeSheet(); loadDiary(); } };
    $('#big').before(mv);
  });
  openSheet(`<div class="top"><button class="iconbtn" id="x">✕</button><b style="flex:1">${esc(e.name)}</b></div><div class="body"><div class="big"><div><b>${fmt(e.nutrients.kcal)}</b><small>kcal</small></div></div><button class="btn danger" style="width:100%" id="del">Delete entry</button></div>`);
  $('#x').onclick = closeSheet;
  $('#sheet .top').append(changeBtn(e)); $('#del').before(copyBtn(() => copySheet(e))); $('#del').style.marginTop = '10px';
  $('#del').onclick = async () => { await api('/diary/' + e.id, { method: 'DELETE' }); closeSheet(); loadDiary(); };
}

function quickForm(meal) {
  openSheet(`<div class="top"><button class="iconbtn" id="x">‹</button><b>Quick add</b></div><div class="body">
  <span class="lbl">Name</span><input id="n" placeholder="Quick add"><div class="grid2"><div><span class="lbl">Calories</span><input id="k" type="number" inputmode="decimal"></div><div><span class="lbl">Protein g</span><input id="p" type="number" inputmode="decimal"></div><div><span class="lbl">Carbs g</span><input id="c" type="number" inputmode="decimal"></div><div><span class="lbl">Fat g</span><input id="f" type="number" inputmode="decimal"></div></div>
  <button class="btn" style="width:100%;margin-top:14px" id="go">Add</button></div>`);
  $('#x').onclick = () => openAdd(meal);
  $('#go').onclick = async () => {
    await api('/diary/quick', { method: 'POST', body: { day: S.day, meal, name: $('#n').value || 'Quick add', kcal: +$('#k').value || 0, protein: +$('#p').value || 0, carbs: +$('#c').value || 0, fat: +$('#f').value || 0 } });
    closeSheet(); loadDiary();
  };
}

const CUSTOM_FIELDS = [['kcal', 'Calories'], ['protein', 'Protein g'], ['carbs', 'Carbs g'], ['fat', 'Fat g'], ['fiber', 'Fiber g'], ['sugar', 'Sugars g'], ['satfat', 'Sat fat g'], ['sodium', 'Sodium mg']];
function customForm(meal, name = '', barcode = '', pre = {}) {
  openSheet(`<div class="top"><button class="iconbtn" id="x">‹</button><b>Create food</b></div><div class="body">
  <span class="lbl">Name</span><input id="n" value="${esc(name)}"><span class="lbl">Brand (optional)</span><input id="b" value="${esc(pre.brand || '')}">
  <span class="lbl">Barcode (optional)</span><input id="bc" inputmode="numeric" value="${esc(barcode)}">
  <div class="grid2"><div><span class="lbl">One serving is called</span><input id="sl" value="${esc(pre.serving_label || '1 serving')}"></div><div><span class="lbl">Serving weight g (optional)</span><input id="sg" type="number" inputmode="decimal" value="${pre.serving_grams || ''}"></div></div>
  <h2 style="margin-top:14px">Nutrition per ONE serving</h2><div class="grid2">${CUSTOM_FIELDS.map(([k, l]) => `<div><span class="lbl">${l}</span><input data-k="${k}" type="number" inputmode="decimal" value="${(pre.nutrients || {})[k] ?? ''}"></div>`).join('')}</div>
  ${pre.nutrients ? '<div class="empty">Read from the photo. Check every number against the label before saving.</div>' : ''}
  <button class="btn" style="width:100%;margin-top:14px" id="go">Save & add</button></div>`);
  $('#x').onclick = () => openAdd(meal);
  $('#go').onclick = async () => {
    const nut = {}; document.querySelectorAll('[data-k]').forEach(i => { if (i.value !== '') nut[i.dataset.k] = +i.value; });
    if (!$('#n').value.trim()) return;
    const f = await api('/custom', { method: 'POST', body: { name: $('#n').value, brand: $('#b').value || null, barcode: $('#bc').value || null, serving_label: $('#sl').value, serving_grams: +$('#sg').value || null, nutrients: nut } });
    closeSheet(); await logFood(f.id, meal, 1, f.default.label, f.default.grams, f.name);
  };
}

// ------------------------------------------------------------ AI logging (optional)
async function readImage(file, max = 1280) {
  const bmp = await createImageBitmap(file);
  const k = Math.min(1, max / Math.max(bmp.width, bmp.height));
  const c = document.createElement('canvas'); c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
  c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
  return { mime: 'image/jpeg', data: c.toDataURL('image/jpeg', 0.8).split(',')[1] };
}
const aiErr = async e => {
  if (e.status === 503) return 'AI is not set up yet. Open Settings, then Preferences, and pick a provider under “AI logging”.';
  if (e.status === 402) return 'Monthly AI spending cap reached. Raise the cap or switch provider in Settings.';
  return `AI request failed (${e.status || e.message}). Try again, or switch provider in Settings.`;
};

async function aiStart(kind, getMeal) {
  const meal = getMeal();
  if (kind === 'chat') return aiChat(meal);
  const go = camera => pickImages(camera, 1, images => aiLabel(meal, images));
  if (!matchMedia('(pointer:coarse)').matches) return go(false);      // a computer: both choices would open the same file window
  openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Back">‹</button><b>Scan label</b></div><div class="body">
    <button class="btn" style="width:100%;margin-top:8px" id="shoot">📷 Take a photo</button><button class="btn ghost" style="width:100%;margin-top:10px" id="files">🖼 Choose from files</button></div>`);
  $('#x').onclick = () => openAdd(meal);
  $('#shoot').onclick = () => go(true); $('#files').onclick = () => go(false);
}

// Pictures for the AI, from the camera or from the files on this device. At most `room` of them.
function pickImages(camera, room, done) {
  const i = document.createElement('input'); i.type = 'file'; i.accept = 'image/*';
  if (camera) i.capture = 'environment';
  i.multiple = !camera && room > 1 && !window.FuelNative;      // the Android app hands over one file at a time
  i.onchange = async () => {
    const files = [...i.files], out = []; let bad = 0;
    for (const f of files.slice(0, room)) try { out.push(await readImage(f)); } catch (_) { bad++; }
    if (bad) toast(`Can’t open ${bad > 1 ? 'those files' : 'that file'} as a picture. Try a JPG or PNG.`);
    else if (files.length > room) toast(`Only ${room} more ${room > 1 ? 'pictures fit' : 'picture fits'} in this message`);
    if (out.length) done(out);
  };
  i.click();
}

async function aiLabel(meal, images) {
  openSheet(`<div class="top"><button class="iconbtn" id="x" aria-label="Back">‹</button><b>Reading label…</b></div><div class="body"><div class="empty" id="aimsg">One moment.</div></div>`);
  $('#x').onclick = () => openAdd(meal);
  const msg = $('#aimsg');
  try {
    const d = await api('/ai/label', { method: 'POST', body: { text: '', images } });
    if (!msg.isConnected) return;         // left meanwhile
    customForm(meal, d.name, '', d);
  } catch (e) {
    if (!msg.isConnected) return;
    msg.innerHTML = esc(await aiErr(e)) + '<div style="margin-top:12px"><button class="btn ghost" id="back">Back</button></div>';
    $('#back').onclick = () => openAdd(meal);
  }
}

// Voice: the phone's recognizer inside the Android app, the browser's own over HTTPS, else keyboard dictation.
function bindMic(mic, input, say) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  let on = false, base = '', rec = null;
  const done = () => { on = false; rec = null; mic.textContent = '🎤'; mic.classList.remove('on'); };
  const begin = () => { base = input.value ? input.value.trim() + ' ' : ''; on = true; mic.textContent = '⏹'; mic.classList.add('on'); };
  if (window.FuelNative) {
    window.onNativeSpeech = (text, kind) => {
      if (kind === 'partial' || kind === 'final') input.value = base + text;
      else { if (kind === 'error') say('Voice: ' + text); done(); }
    };
    mic.onclick = () => { if (on) return FuelNative.stop(); begin(); FuelNative.listen(); };
  } else if (SR && window.isSecureContext) {
    mic.onclick = () => {
      if (rec) return rec.stop();
      rec = new SR(); rec.lang = navigator.language || 'en-US'; rec.interimResults = true; rec.continuous = true;
      rec.onresult = e => { input.value = base + [...e.results].map(r => r[0].transcript).join(' '); };
      rec.onend = done; rec.onerror = e => say(e.error === 'not-allowed' ? 'Microphone permission denied.' : 'Voice: ' + e.error);
      begin(); rec.start();
    };
  } else mic.onclick = () => say('Use the microphone on your keyboard (browser voice needs HTTPS).');
}

// Conversation view: send text and/or photos, get a compact list back, refine with short follow-ups.
function aiChat(meal) {
  let rows = [], pending = [], busy = false;
  const kcalOf = r => r.food ? Math.round((r.food.per100.kcal || 0) * r.qty * r.serving_grams / 100) : 0;
  const spec = r => ({ query: r.food ? r.food.name : r.heard, amount: r.qty, unit: r.serving_label || r.unit, grams: Math.round((r.qty || 0) * (r.serving_grams || 0)) });
  openSheet(`<div class="top"><button class="iconbtn" id="x">‹</button><b>AI log</b>
    <select id="cmeal" style="margin-left:auto;width:auto">${S.meta.meals.map(m => `<option ${m === meal ? 'selected' : ''}>${m}</option>`).join('')}</select></div>
    <div class="body chat"><div id="msgs"><div class="msg bot">Say or show what you ate.</div></div><div id="cl"></div>
    <div class="chatbar"><div id="thumbs"></div><div class="crow"><button class="iconbtn" id="cam" aria-label="Take a photo">📷</button><button class="iconbtn" id="pic" aria-label="Choose pictures from files">🖼</button><button class="iconbtn" id="mic" aria-label="Voice">🎤</button>
    <input id="ct" placeholder="e.g. 2 eggs and toast" enterkeyhint="send"><button class="iconbtn" id="send" aria-label="Send">➤</button></div></div></div>`);
  const say = (t, who = 'bot') => { const d = document.createElement('div'); d.className = 'msg ' + who; d.textContent = t; $('#msgs').appendChild(d); d.scrollIntoView({ block: 'nearest' }); return d; };
  const thumbs = () => { $('#thumbs').innerHTML = pending.map((p, i) => `<span class="thumb"><img src="data:${p.mime};base64,${p.data}"><button data-i="${i}">×</button></span>`).join(''); };
  const draw = () => {
    $('#cl').innerHTML = rows.map((r, i) => !r.food
      ? `<div class="card"><div class="nm">No match: “${esc(r.heard)}”</div></div>`
      : `<div class="card ${r.on ? '' : 'off'}"><div style="display:flex;gap:8px;align-items:center"><input type="checkbox" data-i="${i}" data-k="on" ${r.on ? 'checked' : ''} style="width:22px;height:22px;flex:none">
        <div class="m" style="flex:1;min-width:0"><div class="nm" style="white-space:normal">${esc(r.food.name)}</div>${r.food.brand ? `<div class="sub" style="color:var(--mute)">${esc(r.food.brand)}</div>` : ''}</div><div class="k">${kcalOf(r)}</div></div>
        <div class="qtyrow" style="margin-top:8px"><input data-i="${i}" data-k="qty" type="number" inputmode="decimal" step="any" min="0" value="${r.qty}" style="width:84px">
        <select data-i="${i}" data-k="sv">${r.food.servings.map((x, j) => `<option value="${j}" ${x.label === r.serving_label ? 'selected' : ''}>${esc(x.label)}</option>`).join('')}</select></div>
        ${r.alternatives && r.alternatives.length ? `<select data-i="${i}" data-k="alt" style="margin-top:6px"><option value="">Other food…</option>${r.alternatives.map(a => `<option value="${esc(a.id)}">${esc(a.name)}${a.brand ? ' · ' + esc(a.brand) : ''}</option>`).join('')}</select>` : ''}</div>`).join('');
    const on = rows.filter(r => r.on && r.food && r.qty > 0), kc = on.reduce((a, r) => a + kcalOf(r), 0);
    if (rows.length) $('#cl').innerHTML += `<button class="btn" style="width:100%" id="addall" ${on.length ? '' : 'disabled'}>${on.length ? `Add ${on.length} · ${fmt(kc)} kcal to ${meal}` : 'Nothing selected'}</button>`;
  };
  $('#x').onclick = () => openAdd(meal);
  $('#cmeal').onchange = e => { meal = e.target.value; draw(); };
  bindMic($('#mic'), $('#ct'), t => say(t));
  const add = camera => {
    if (pending.length >= 3) return toast('Up to 3 pictures per message');
    pickImages(camera, 3 - pending.length, images => { if (!$('#thumbs')) return; pending = [...pending, ...images].slice(0, 3); thumbs(); });
  };
  $('#cam').onclick = () => add(true); $('#pic').onclick = () => add(false);
  $('#thumbs').onclick = e => { if (e.target.dataset.i != null) { pending.splice(e.target.dataset.i, 1); thumbs(); } };
  const send = async () => {
    const text = $('#ct').value.trim();
    if (busy || (!text && !pending.length)) return;
    busy = true; say((text || '') + (pending.length ? ` 📷×${pending.length}` : ''), 'me');
    const images = pending, current = rows.map(spec), prev = rows;
    pending = []; $('#ct').value = ''; thumbs();
    const wait = say('…');
    try {
      const r = await api('/ai/parse', { method: 'POST', body: { text, images, current } });
      rows = r.items.map(n => {
        const k = n.ref >= 0 ? prev[n.ref] : null;      // model kept the item as-is: keep your edits and food choice
        if (k && n.heard === current[n.ref].query && n.amount === current[n.ref].amount && n.unit === current[n.ref].unit) return k;
        return { ...n, on: !!n.food };
      });
      wait.textContent = r.note || (rows.length ? 'Updated.' : 'No food found.');
      if (!r.note && rows.length) wait.classList.add('quiet');
      draw();
    } catch (e) { wait.textContent = await aiErr(e); pending = images; thumbs(); $('#ct').value = text; }
    busy = false;
  };
  $('#send').onclick = send;
  $('#ct').onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); send(); } };
  $('#cl').onchange = async e => {
    const el = e.target, i = el.dataset.i; if (i == null) return; const r = rows[i];
    if (el.dataset.k === 'on') r.on = el.checked;
    else if (el.dataset.k === 'qty') r.qty = parseFloat(el.value) || 0;
    else if (el.dataset.k === 'sv') { const sv = r.food.servings[el.value]; r.serving_label = sv.label; r.serving_grams = sv.grams; }
    else if (el.dataset.k === 'alt' && el.value) { const f = await api('/food/' + encodeURIComponent(el.value)); r.food = f; r.serving_label = f.default.label; r.serving_grams = f.default.grams; r.qty = 1; r.alternatives = []; }
    draw();
  };
  $('#cl').onclick = async e => {
    if (e.target.id !== 'addall') return;
    const ids = [];
    for (const r of rows.filter(r => r.on && r.food && r.qty > 0)) {
      const en = await api('/diary', { method: 'POST', body: { day: S.day, meal, food_id: r.food.id, qty: r.qty, serving_label: r.serving_label, serving_grams: r.serving_grams } });
      ids.push(en.id);
    }
    closeSheet(); loadDiary();
    toast(`Added ${ids.length} item${ids.length > 1 ? 's' : ''}`, async () => { for (const id of ids) await api('/diary/' + id, { method: 'DELETE' }); loadDiary(); });
  };
  setTimeout(() => $('#ct').focus(), 50);
}

// ------------------------------------------------------------ barcode
let stream = null, scanning = false;
function stopScan() { scanning = false; if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; } }

// to: {back, pick} = hand the scanned food over instead of logging it.
function scanSheet(meal, to) {
  if (window.FuelNative && FuelNative.scanFor) {                     // Android app: its scanner returns the number here,
    const pick = to ? to.pick : id => pickFood(id, meal);            // so the food goes to the section and day on screen
    const sheet = $('#x');
    window.onNativeBarcode = async code => {
      if (!sheet.isConnected) return;                                // the search was closed meanwhile
      toast('Looking up ' + code + '…');
      try { const f = await api('/barcode/' + encodeURIComponent(code)); toast('Found ' + f.name); pick(f.id); }
      catch (e) {
        if (!to && e.status === 404) { customForm(meal, '', code); return toast(`No food found for ${code}. Create it here, or go back and search.`); }
        toast(e.status === 404 ? `No food found for ${code}. Try searching by name.` : 'Lookup failed. Try again.');
      }
    };
    FuelNative.scanFor(); return;
  }
  if (!to && window.FuelNative && FuelNative.scan) { FuelNative.scan(); return; }   // Android app: native scanner tab
  openSheet(`<div class="top"><button class="iconbtn" id="x">‹</button><b>Scan barcode</b></div><div class="body"><video id="vid" playsinline muted></video><div id="msg" class="empty"></div>
  <span class="lbl">Or type the number</span><div class="qtyrow"><input id="code" inputmode="numeric" style="width:auto;flex:1;text-align:left;font-size:16px;font-weight:400"><button class="btn" id="look">Look up</button></div></div>`);
  $('#x').onclick = () => { stopScan(); to ? to.back() : openAdd(meal); };
  const found = async code => {
    stopScan(); $('#msg').textContent = 'Looking up ' + code + '…';
    try { const f = await api('/barcode/' + encodeURIComponent(code)); to ? to.pick(f.id) : pickFood(f.id, meal); }
    catch (e) {
      if (to) { $('#msg').textContent = `No food found for ${code}. Go back and search by name.`; return; }
      $('#msg').innerHTML = `Not found: ${esc(code)}. <button class="btn ghost" id="mk">Create it</button>`;
      $('#mk').onclick = () => customForm(meal, '', code);
    }
  };
  $('#look').onclick = () => $('#code').value.trim() && found($('#code').value.trim());
  if (!('BarcodeDetector' in window) || !navigator.mediaDevices) { $('#msg').textContent = 'Camera scanning is not supported in this browser (try Chrome on Android, or the Fuel Android app). Type the number below.'; $('#vid').style.display = 'none'; return; }
  const det = new BarcodeDetector({ formats: ['ean_13', 'ean_8', 'upc_a', 'upc_e'] });
  navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } }).then(st => {
    stream = st; const v = $('#vid'); v.srcObject = st; v.play(); scanning = true;
    const tick = async () => {
      if (!scanning) return;
      try { const r = await det.detect(v); if (r.length) return found(r[0].rawValue); } catch (_) {}
      setTimeout(tick, 150);
    };
    tick();
  }).catch(() => { $('#msg').textContent = 'Camera unavailable (needs HTTPS and permission). Type the number below.'; $('#vid').style.display = 'none'; });
}

// ------------------------------------------------------------ nutrients / trends / settings
// Which of the day's foods a nutrient came from, biggest first. The same food logged twice is one line.
const openNuts = new Set();
function nutSources(key, unit) {
  const by = new Map(), none = new Set();
  for (const e of S.diary.entries) {
    const v = e.nutrients[key], id = e.food_id || e.name;
    if (v == null) { none.add(e.name); continue; }
    const r = by.get(id) || { name: e.name, brand: e.brand, v: 0, n: 0 };
    r.v += v; r.n++; by.set(id, r);
  }
  const all = [...by.values()], total = all.reduce((a, r) => a + r.v, 0), rows = all.filter(r => r.v > 0).sort((a, b) => b.v - a.v);
  const pct = v => { const p = v / total * 100; return p < 1 ? '<1' : Math.round(p); };
  return (rows.map(r => `<div class="src"><span class="nm">${esc(r.name)}${r.brand ? ` <small>${esc(r.brand)}</small>` : ''}${r.n > 1 ? ` <small>×${r.n}</small>` : ''}</span><span>${r.v < 0.1 ? '<0.1' : fmt(r.v, r.v < 10 ? 1 : 0)} ${unit}</span><span class="pc">${pct(r.v)}%</span></div>`).join('')
    || `<div class="none">${S.diary.entries.length ? 'None of the foods logged this day add any.' : 'Nothing logged this day.'}</div>`)
    + (none.size ? `<div class="none">No data for: ${[...none].map(esc).join(', ')}</div>` : '');
}

function renderNutrients() {
  const t = S.diary.totals, tg = S.meta.targets;
  let h = `<div class="datebar"><button id="prev">‹</button><div class="d">${dayLabel()}</div><button id="next">›</button></div>`;
  for (const g of ['general', 'carbs', 'fats', 'minerals', 'vitamins']) {
    h += `<div class="card"><h2>${g}</h2>`;
    for (const n of S.meta.nutrients.filter(n => n.group === g)) {
      const v = t[n.key] || 0, target = tg[n.key], u = n.unit === 'ug' ? 'µg' : n.unit;
      const open = openNuts.has(n.key);
      h += `<div class="nut" role="button" tabindex="0" aria-expanded="${open}" data-n="${n.key}" data-u="${u}"><span>${n.label}<i class="chev">›</i></span><span>${fmt(v, v < 10 ? 1 : 0)}${target ? ' / ' + fmt(target, target < 10 ? 1 : 0) : ''} ${u}</span>${target ? bar(v, target) : ''}</div><div class="srcs">${open ? nutSources(n.key, u) : ''}</div>`;
    }
    h += `</div>`;
  }
  h += `<div class="empty">Tap a nutrient to see which foods it came from. Branded foods often only list the nutrients on the label, so vitamins and minerals will undercount for them.</div>`;
  $('#view').innerHTML = h;
  $('#prev').onclick = () => shiftDay(-1); $('#next').onclick = () => shiftDay(1);
  document.querySelectorAll('.nut[data-n]').forEach(el => {
    el.onclick = () => {
      const k = el.dataset.n, open = !openNuts.has(k);
      open ? openNuts.add(k) : openNuts.delete(k);
      el.setAttribute('aria-expanded', open);
      el.nextElementSibling.innerHTML = open ? nutSources(k, el.dataset.u) : '';
    };
    el.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); el.click(); } };
  });
}

// Trends: one week or one month at a time. S.trend.day is any day inside the period shown.
const addDays = (s, n) => { const d = fromIso(s); return iso(new Date(d.getFullYear(), d.getMonth(), d.getDate() + n)); };
const shortDay = (s, o = { month: 'short', day: 'numeric' }) => fromIso(s).toLocaleDateString(undefined, o);
const WEEK_FIRST = (() => {                     // 0 = Sunday, from the phone's or browser's region
  try { const l = new Intl.Locale(navigator.language), w = l.getWeekInfo ? l.getWeekInfo() : l.weekInfo; return w.firstDay % 7; } catch { return 0; }
})();
function period(mode, day) {
  const d = fromIso(day);
  if (mode === 'month') return { start: iso(new Date(d.getFullYear(), d.getMonth(), 1)), end: iso(new Date(d.getFullYear(), d.getMonth() + 1, 0)) };
  const start = addDays(day, -((d.getDay() - WEEK_FIRST + 7) % 7));
  return { start, end: addDays(start, 6) };
}
const daysIn = p => { const out = []; for (let d = p.start; d <= p.end; d = addDays(d, 1)) out.push(d); return out; };
const mean = a => a.length ? a.reduce((x, y) => x + y, 0) / a.length : null;
const dec = v => Math.abs(v) < 10 ? 1 : 0;

function ticks(lo, hi) {                        // round axis steps that cover lo..hi
  const raw = (hi - lo || 1) / 3, p = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 2.5, 5, 10].find(m => m * p >= raw) * p;
  const out = []; for (let i = Math.floor(lo / step + 1e-9); ; i++) { out.push(+(i * step).toFixed(6)); if (i * step >= hi - 1e-9 * step) return out; }
}

// One value per day (null = nothing logged) as columns, or as a line for readings like weight. Tapping a day shows its value.
// o: el, days [{day, v}], unit, digits, target, warnOver, line, note, cols [[heading, day => text]] for the table
function plot(o) {
  const has = o.days.filter(d => d.v != null), vals = has.map(d => d.v), n = o.days.length, today = iso(new Date());
  const min = Math.min(...vals), max = Math.max(...vals), pad = Math.max(0, max * .015 - (max - min)) / 2;   // so tiny changes don't look like big swings
  const tk = o.line ? ticks(min - pad, max + pad) : ticks(0, Math.max(...vals, o.target || 0) || 1);
  const lo = tk[0], hi = tk[tk.length - 1], y = v => (v - lo) / (hi - lo) * 100, x = i => (i + .5) / n * 100;
  const val = v => `${fmt(v, o.digits)} ${esc(o.unit)}`, cols = o.cols || [[o.unit, d => fmt(d.v, o.digits)]];
  const step = tk[1] - tk[0], td = step % 1 ? (step * 10 % 1 ? 2 : 1) : 0;
  o.el.innerHTML = `<div class="read" aria-live="polite"></div>
  <div class="plot">${tk.map(t => `<div class="tick" style="bottom:${y(t)}%"><span>${fmt(t, td)}</span></div>`).join('')}<div class="cols">
    ${o.line ? `<svg viewBox="0 0 100 100" preserveAspectRatio="none"><polyline points="${o.days.map((d, i) => d.v == null ? '' : `${x(i)},${100 - y(d.v)}`).join(' ')}"/></svg>` : ''}
    ${o.days.map(d => `<button class="col${d.day === today ? ' now' : ''}" data-d="${d.day}" ${d.v == null ? 'disabled' : ''} aria-label="${esc(shortDay(d.day))}: ${d.v == null ? 'nothing logged' : val(d.v)}">${d.v == null ? '' : o.line ? `<b style="bottom:${y(d.v)}%"></b>` : `<i class="${o.warnOver && o.target && d.v > o.target * 1.05 ? 'over' : ''}" style="height:${y(d.v)}%"></i>`}</button>`).join('')}
    ${o.target ? `<div class="goal" style="bottom:${y(o.target)}%"></div>` : ''}</div></div>
  <div class="xl">${o.days.map((d, i) => `<span class="${d.day === today ? 'now' : ''}">${n <= 7 ? shortDay(d.day, { weekday: 'short' }) : i % 7 ? '' : i + 1}</span>`).join('')}</div>
  ${o.target ? `<div class="key"><i></i>Target ${fmt(o.target, dec(o.target))} ${esc(o.unit)}</div>` : ''}
  <details class="tbl"><summary>Show the numbers</summary><table><tr><th>Day</th>${cols.map(c => `<th>${esc(c[0])}</th>`).join('')}</tr>${has.map(d => `<tr><td>${esc(shortDay(d.day, { weekday: 'short', month: 'short', day: 'numeric' }))}</td>${cols.map(c => `<td>${esc(c[1](d))}</td>`).join('')}</tr>`).join('')}</table></details>`;
  const read = $('.read', o.el), btns = [...o.el.querySelectorAll('.col:not([disabled])')];
  read.innerHTML = o.note;
  const show = b => {
    const d = o.days.find(z => z.day === b.dataset.d);
    btns.forEach(z => z.classList.toggle('sel', z === b)); $('.cols', o.el).classList.add('picked');
    read.innerHTML = `<b>${val(d.v)}</b> ${esc(shortDay(d.day, { weekday: 'short', month: 'short', day: 'numeric' }))}<button class="link">Open day</button>`;
    $('.link', read).onclick = () => { S.day = d.day; setTab('diary'); };
  };
  btns.forEach(b => { b.onclick = b.onfocus = () => show(b); b.onpointerenter = e => { if (e.pointerType === 'mouse') show(b); }; });
}

// "Up 120 from the week before", or nothing when there is nothing to compare with
function versus(now, before, mode, digits, unit = '') {
  if (now == null || before == null) return '';
  const d = +(now - before).toFixed(digits);
  return d ? `${d > 0 ? 'Up' : 'Down'} ${fmt(Math.abs(d), digits)}${unit} from the ${mode} before` : `Same as the ${mode} before`;
}

async function trendMetric(p, days) {
  const defs = S.meta.trackers, nuts = S.meta.nutrients, sel = localStorage.getItem('trendKey') || 'water_in';
  $('#tm').innerHTML = `<h2>Metric by day</h2><select id="tk" aria-label="Metric">${defs.map(d => `<option value="${esc(d.key)}">${esc(d.label)}</option>`).join('')}<optgroup label="From food">${nuts.map(n => `<option value="n:${esc(n.key)}">${esc(n.label)}</option>`).join('')}</optgroup></select><div id="tchart"></div>`;
  const pick = $('#tk'), el = $('#tchart'); pick.value = [...pick.options].some(o => o.value === sel) ? sel : 'water_in';
  const draw = async () => {
    const k = pick.value; localStorage.setItem('trendKey', k);
    let o;
    if (k.startsWith('n:')) {
      const key = k.slice(2), n = nuts.find(x => x.key === key);
      o = { label: n.label, unit: unitLbl(n.unit), target: S.meta.targets[key], warnOver: true, days: days.map(d => ({ day: d.day, v: d.n ? d[key] : null })) };
    } else {
      const all = daysIn(p), r = await api(`/track/series?key=${encodeURIComponent(k)}&days=${all.length}&end=${p.end}`);
      if (!el.isConnected || pick.value !== k) return;          // another metric or period was picked meanwhile
      const by = new Map(r.days.map(d => [d.day, d.v])), line = r.def.agg === 'last' && r.def.group !== 'daily';
      o = { label: r.def.label, unit: unitLbl(r.def.unit), target: line ? null : r.def.target, line, days: all.map(day => ({ day, v: by.get(day) ?? null })) };
    }
    const vals = o.days.filter(d => d.v != null).map(d => d.v);
    if (!vals.length) { el.innerHTML = `<div class="empty">No ${esc(o.label)} logged in this ${S.trend.mode}.${k.startsWith('n:') ? '' : ' Pin it to the Diary in Settings → Metrics, then tap it to log.'}</div>`; return; }
    const avg = mean(vals);
    plot({ ...o, el, digits: vals.some(v => v % 1) && avg < 100 ? 1 : 0, note: `<b>${fmt(avg, dec(avg))} ${esc(o.unit)}</b> average over ${vals.length} logged ${vals.length === 1 ? 'day' : 'days'}` });
  };
  pick.onchange = draw; await draw();
}

let trendRun = 0;
async function renderTrends() {
  const run = ++trendRun, today = iso(new Date()), view = $('#view');
  const t = S.trend = S.trend || { mode: localStorage.getItem('trendMode') === 'month' ? 'month' : 'week', day: today };
  const mode = t.mode, p = period(mode, t.day), before = period(mode, addDays(p.start, -1)), cur = today >= p.start && today <= p.end;
  if ($('#trends')) $('#trends').style.opacity = .5; else view.innerHTML = '<div class="empty">Loading…</div>';
  const span = daysIn(before).length + daysIn(p).length;
  let sm, w;
  try {
    [sm, w] = await Promise.all([api(`/summary?days=${span}&end=${p.end}&keys=${S.meta.nutrients.map(n => n.key).join(',')}`), api(`/weight?days=${span}&end=${p.end}`)]);
  } catch (e) { if (run === trendRun && $('#trends')) $('#trends').style.opacity = 1; throw e; }
  if (run !== trendRun || S.tab !== 'trends') return;           // moved on while this was loading
  const days = sm.days.filter(d => d.day >= p.start), logged = days.filter(d => d.n), old = sm.days.filter(d => d.day < p.start && d.n);
  const avg = k => mean(logged.map(d => d[k])), was = k => mean(old.map(d => d[k])), tg = S.meta.targets;
  const last = period(mode, addDays(period(mode, today).start, -1)).start === p.start;
  const year = { month: 'short', day: 'numeric', year: 'numeric' };
  const name = cur ? `This ${mode}` : last ? `Last ${mode}` : mode === 'month' ? shortDay(p.start, { month: 'long' }) : 'Week';
  const range = mode === 'month' ? shortDay(p.start, { month: 'long', year: 'numeric' }) : `${shortDay(p.start, p.start.slice(0, 4) === p.end.slice(0, 4) ? undefined : year)} – ${shortDay(p.end, year)}`;
  const passed = days.filter(d => d.day <= today).length;
  const nut = n => {
    const v = avg(n.key), target = tg[n.key];
    return `<div class="nut"><span>${n.label}</span><span>${fmt(v, dec(v))}${target ? ' / ' + fmt(target, dec(target)) : ''} ${unitLbl(n.unit)}</span>${target ? bar(v, target) : ''}</div>`;
  };
  const mac = (k, label, color) => `<div class="mac"><div class="t"><span>${label}</span><span>${fmt(avg(k))} / ${fmt(tg[k])} g</span></div>${bar(avg(k), tg[k], color)}</div>`;
  const unit = S.meta.weight_unit, conv = kg => unit === 'lb' ? kg * 2.20462 : kg;
  const kg = new Map(w.weights.map(x => [x.day, conv(x.kg)])), wd = days.map(d => ({ day: d.day, v: kg.get(d.day) ?? null })), wv = wd.filter(d => d.v != null).map(d => d.v);
  const wOld = mean(w.weights.filter(x => x.day < p.start).map(x => conv(x.kg)));
  const open = $('#allnut') && $('#allnut').open;
  view.innerHTML = `<div id="trends"><div class="seg two"><button data-m="week" class="${mode === 'week' ? 'on' : ''}" aria-pressed="${mode === 'week'}">Week</button><button data-m="month" class="${mode === 'month' ? 'on' : ''}" aria-pressed="${mode === 'month'}">Month</button></div>
  <div class="datebar"><button id="prev" aria-label="Previous ${mode}">‹</button><div class="d" id="tnow">${esc(name)}<small>${esc(range)}</small></div><button id="next" aria-label="Next ${mode}" ${p.end >= today ? 'disabled' : ''}>›</button></div>
  <div class="card"><h2>Calories</h2>${logged.length ? '<div id="kc"></div>' : `<div class="empty">No food logged in this ${mode}.</div>`}</div>
  ${logged.length ? `<div class="card"><h2>Daily average</h2><div class="sub2">${logged.length} of ${passed} ${passed === 1 ? 'day' : 'days'} logged. Days without food are left out.</div>
    ${mac('protein', 'Protein', 'var(--p)')}${mac('carbs', 'Carbs', 'var(--c)')}${mac('fat', 'Fat', 'var(--f)')}
    <details class="tbl" id="allnut" ${open ? 'open' : ''}><summary>All nutrients</summary>${S.meta.nutrients.filter(n => !['kcal', 'protein', 'carbs', 'fat'].includes(n.key)).map(nut).join('')}</details></div>` : ''}
  <div class="card" id="tm"></div>
  <div class="card"><h2>Weight</h2>${wv.length ? '<div id="wc"></div>' : `<div class="empty">No weigh-ins in this ${mode}. Log your weight in the Diary.</div>`}</div></div>`;
  const sub = s => s ? `<div class="vs">${esc(s)}</div>` : '';
  if (logged.length) plot({
    el: $('#kc'), days: days.map(d => ({ ...d, v: d.n ? d.kcal : null })), unit: 'kcal', digits: 0, target: tg.kcal, warnOver: true,
    note: `<b>${fmt(avg('kcal'))} kcal</b> a day on average${sub(versus(avg('kcal'), was('kcal'), mode, 0))}`,
    cols: [['kcal', d => fmt(d.kcal)], ['Protein', d => fmt(d.protein) + ' g'], ['Carbs', d => fmt(d.carbs) + ' g'], ['Fat', d => fmt(d.fat) + ' g']],
  });
  if (wv.length) plot({ el: $('#wc'), days: wd, unit, digits: 1, line: true, note: `<b>${fmt(mean(wv), 1)} ${unit}</b> average${sub(versus(mean(wv), wOld, mode, 1, ' ' + unit))}` });
  view.querySelectorAll('[data-m]').forEach(b => b.onclick = () => { t.mode = b.dataset.m; localStorage.setItem('trendMode', t.mode); renderTrends(); });
  const go = day => { const q = period(t.mode, day); t.day = today >= q.start && today <= q.end ? today : q.start; renderTrends(); };
  $('#prev').onclick = () => go(addDays(period(t.mode, t.day).start, -1));
  $('#next').onclick = () => { const e = period(t.mode, t.day).end; if (e < today) go(addDays(e, 1)); };
  $('#tnow').onclick = () => go(today);
  trendMetric(p, days);
}

function renderMetricsPane() {
  const defs = S.meta.trackers;
  if (!renderMetricsPane.lay) renderMetricsPane.lay = JSON.parse(JSON.stringify(S.meta.layout || [{ title: 'Metrics', keys: S.meta.pins || [] }]));
  const lay = renderMetricsPane.lay;
  const nameOf = k => { const n = S.meta.nutrients.find(x => x.key === k), d = defs.find(x => x.key === k); return n ? n.label + ' (food)' : d ? d.label : k; };
  const used = () => new Set(lay.flatMap(s => s.keys));
  const nutGroups = ['general', 'carbs', 'fats', 'minerals', 'vitamins'];
  const opts = () => `<optgroup label="Trackers">${defs.filter(d => !used().has(d.key)).map(d => `<option value="${esc(d.key)}">${esc(d.label)}</option>`).join('')}</optgroup>` +
    nutGroups.map(g => `<optgroup label="From food: ${g}">${S.meta.nutrients.filter(n => n.group === g && !used().has(n.key)).map(n => `<option value="${esc(n.key)}">${esc(n.label)}</option>`).join('')}</optgroup>`).join('');
  const trk = defs.filter(d => d.group !== 'body'), body = defs.filter(d => d.group === 'body');
  const edit = d => `<div class="trow"><div class="tn">${esc(d.label)}</div><input data-tt="${esc(d.key)}" type="number" inputmode="decimal" placeholder="target" value="${d.target ?? ''}"><input data-tu="${esc(d.key)}" value="${esc(d.unit)}" placeholder="unit">${d.builtin ? '' : `<button class="btn ghost" data-cdel="${esc(d.key)}">✕</button>`}</div>`;
  const secs = lay.map((sec, si) => `<div class="msec"><div class="trow"><input data-st="${si}" value="${esc(sec.title)}" placeholder="Section name" style="flex:1;width:auto;font-weight:600">
      <button class="btn ghost" data-sm="${si}:-1" ${si === 0 ? 'disabled' : ''} aria-label="Move section up">↑</button><button class="btn ghost" data-sm="${si}:1" ${si === lay.length - 1 ? 'disabled' : ''} aria-label="Move section down">↓</button>
      ${lay.length > 1 ? `<button class="btn ghost" data-sx="${si}" aria-label="Remove section">✕</button>` : ''}</div>
    ${sec.keys.map((k, ki) => `<div class="trow mrow"><div class="tn">${esc(nameOf(k))}</div><button class="btn ghost" data-mm="${si}:${ki}:-1" aria-label="Move up">↑</button><button class="btn ghost" data-mm="${si}:${ki}:1" aria-label="Move down">↓</button><button class="btn ghost" data-mx="${si}:${ki}" aria-label="Unpin">✕</button></div>`).join('') || '<div class="empty" style="padding:6px 0">Empty</div>'}
    <div class="trow"><select data-sa="${si}" style="flex:1"><option value="">Add a metric…</option>${opts()}</select></div></div>`).join('');
  $('#mx').innerHTML = `<div class="card"><h2>Diary layout</h2><div class="sub" style="color:var(--mute);margin-bottom:6px">Sections are shown as separate cards under your calories, in this order. Use the arrows to reorder; an arrow at the edge of a section moves the metric into the next one.</div>
    ${secs}<button class="btn ghost" style="width:100%;margin-top:10px" id="sec-add">+ Add section</button></div>
    <div class="card"><h2>Daily trackers</h2><div class="sub" style="color:var(--mute)">Target and unit. Leave the target empty for none.</div>${trk.map(edit).join('')}
    <h2 style="margin-top:16px">Body measurements</h2>${body.map(edit).join('')}</div>
    <div class="card"><h2>Add your own</h2><div class="grid2"><div><span class="lbl">Name</span><input id="cm-n" placeholder="e.g. Protein shakes"></div><div><span class="lbl">Unit</span><input id="cm-u" placeholder="e.g. cups"></div>
    <div><span class="lbl">Daily target (optional)</span><input id="cm-t" type="number" inputmode="decimal"></div><div><span class="lbl">Type</span><select id="cm-a"><option value="sum">Adds up through the day</option><option value="last">One reading per day</option></select></div></div></div>
    <button class="btn" style="width:100%" id="mx-save">Save metrics</button>`;
  const keepTitles = () => document.querySelectorAll('[data-st]').forEach(i => lay[+i.dataset.st].title = i.value);
  const redraw = () => { keepTitles(); renderMetricsPane(); };
  const collect = () => {
    keepTitles();
    const over = {}, custom = [];
    document.querySelectorAll('[data-tt]').forEach(i => {
      const k = i.dataset.tt, u = document.querySelector(`[data-tu="${k}"]`).value, d = defs.find(x => x.key === k);
      if (d.builtin) over[k] = { target: i.value === '' ? null : parseFloat(i.value), unit: u };
      else custom.push({ ...d, target: i.value === '' ? null : parseFloat(i.value), unit: u });
    });
    const n = $('#cm-n').value.trim();
    if (n) custom.push({ label: n, unit: $('#cm-u').value.trim(), agg: $('#cm-a').value, target: $('#cm-t').value === '' ? null : parseFloat($('#cm-t').value), step: 1 });
    return { over, custom, layout: lay };
  };
  const done = m => { S.meta = m; renderMetricsPane.lay = null; };
  $('#mx-save').onclick = async () => {
    try { done(await api('/trackers', { method: 'PUT', body: collect() })); toast('Metrics saved'); renderMetricsPane(); } catch (e) { toast(e.message || 'Failed'); }
  };
  $('#sec-add').onclick = () => { keepTitles(); lay.push({ title: '', keys: [] }); renderMetricsPane(); };
  document.querySelectorAll('[data-sa]').forEach(sel => sel.onchange = () => { if (sel.value) { keepTitles(); lay[+sel.dataset.sa].keys.push(sel.value); renderMetricsPane(); } });
  $('#mx').onclick = async e => {
    const d = e.target.closest('button')?.dataset || {};
    if (d.sm) { const [i, dir] = d.sm.split(':').map(Number); keepTitles(); const j = i + dir; if (lay[j]) { [lay[i], lay[j]] = [lay[j], lay[i]]; } return renderMetricsPane(); }
    if (d.sx) { keepTitles(); const i = +d.sx; if (!lay[i].keys.length || confirm('Remove this section? Its metrics are unpinned.')) lay.splice(i, 1); return renderMetricsPane(); }
    if (d.mx) { keepTitles(); const [i, k] = d.mx.split(':').map(Number); lay[i].keys.splice(k, 1); return renderMetricsPane(); }
    if (d.mm) {
      keepTitles(); const [i, k, dir] = d.mm.split(':').map(Number), keys = lay[i].keys;
      if (dir < 0 && k === 0) { if (i > 0) lay[i - 1].keys.push(keys.shift()); }
      else if (dir > 0 && k === keys.length - 1) { if (i < lay.length - 1) lay[i + 1].keys.unshift(keys.pop()); }
      else [keys[k], keys[k + dir]] = [keys[k + dir], keys[k]];
      return renderMetricsPane();
    }
    const k = d.cdel; if (!k || !confirm('Remove this tracker? Logged values are kept but hidden.')) return;
    const b = collect(); b.custom = b.custom.filter(c => c.key !== k); lay.forEach(sec => sec.keys = sec.keys.filter(x => x !== k));
    done(await api('/trackers', { method: 'PUT', body: b })); renderMetricsPane();
  };
}

// Settings > Database: update button, progress and the weekly check.
async function renderUsda(st) {
  const box = $('#usda'); if (!box) return;
  $('#ucount').textContent = S.meta.usda_foods ? `${fmt(S.meta.usda_foods)} USDA foods · imported ${S.meta.usda_imported}` : 'USDA database not imported yet.';
  try { st = st || await api('/usda'); } catch (e) { box.innerHTML = '<div class="empty">Could not read the update status.</div>'; return; }
  if (!box.isConnected) return;
  const when = t => new Date(t).toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const names = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  box.innerHTML = `<div class="sub" id="ustat" style="margin-top:8px"></div>
    ${st.can_edit ? `<button class="btn ghost" style="width:100%;margin-top:10px" id="unow"></button>
    <span class="lbl">Check for updates every week</span><select id="uday"><option value="">Off</option>${names.map((n, i) => `<option value="${i}" ${st.day === i ? 'selected' : ''}>${n}</option>`).join('')}</select>` : ''}
    <div class="sub" style="color:var(--mute);margin-top:6px">${st.next ? 'Next check: ' + esc(when(st.next)) + '. ' : ''}USDA publishes new data a few times a year; nothing is downloaded when there is none. You can keep using Fuel during an update.</div>`;
  const show = st => {
    $('#ustat').textContent = st.running ? `Updating: ${st.step}` : st.checked ? `Last check ${when(st.checked)}: ${st.result}` : 'Not checked for updates yet.';
    $('#ustat').style.color = !st.running && st.ok === false ? 'var(--over)' : '';
    const b = $('#unow'); if (b) { b.disabled = st.running; b.textContent = st.running ? 'Updating…' : 'Update now'; }
  };
  const poll = () => setTimeout(async () => {
    if (!box.isConnected) return;
    let n; try { n = await api('/usda'); } catch (e) { return poll(); }
    if (!box.isConnected) return;
    if (n.running) { show(n); return poll(); }
    S.meta = await api('/meta'); renderUsda(n); toast(n.result || 'Finished');
  }, 1500);
  show(st); if (st.running) poll();
  if (!st.can_edit) return;
  $('#unow').onclick = async () => { try { renderUsda(await api('/usda/update', { method: 'POST' })); } catch (e) { toast(e.message || 'Could not start'); renderUsda(); } };
  $('#uday').onchange = async e => { try { renderUsda(await api('/usda/schedule', { method: 'PUT', body: { day: e.target.value === '' ? null : +e.target.value } })); toast('Saved'); } catch (x) { toast(x.message || 'Could not save'); renderUsda(); } };
}

async function renderAccount() {
  const m = await api('/me');
  const box = $('#acct');
  if (!m.name) { box.innerHTML = `<div class="card"><h2>Account</h2><div class="sub" style="color:var(--mute)">Sign-in is off, so anyone who can reach this page shares one diary. Create the first account (on the server: <code>docker compose exec fuel python -m app.users add NAME</code>) to turn it on.</div></div>`; return; }
  let list = '';
  if (m.admin) {
    const us = (await api('/users')).users;
    list = `<div class="card"><h2>Users</h2>${us.map(u => `<div style="display:flex;align-items:center;gap:8px;padding:6px 0"><div style="flex:1"><b>${esc(u.name)}</b> <span class="sub" style="color:var(--mute)">${u.admin ? 'admin' : 'user'}</span></div>
      <button class="btn ghost" data-pw="${esc(u.name)}">Reset password</button>${u.name.toLowerCase() === m.name.toLowerCase() ? '' : `<button class="btn ghost" data-del="${esc(u.name)}">Delete</button>`}</div>`).join('')}
      <h2 style="margin-top:14px">Add user</h2><div class="grid2"><div><span class="lbl">Username</span><input id="nu-n" autocapitalize="none"></div><div><span class="lbl">Password (8+)</span><input id="nu-p" type="password"></div></div>
      <label style="display:flex;gap:8px;margin-top:8px;align-items:center"><input type="checkbox" id="nu-a" style="width:20px;height:20px"> Admin</label>
      <button class="btn" style="width:100%;margin-top:10px" id="nu-go">Add user</button>
      <div class="empty">Each user has their own diary, targets and AI settings. Deleting a user removes the login but keeps their data file.</div></div>`;
  }
  box.innerHTML = `<div class="card"><h2>Signed in as ${esc(m.name)}</h2><span class="lbl">New password (8+)</span><input id="me-p" type="password" autocomplete="new-password">
    <button class="btn" style="width:100%;margin-top:10px" id="me-go">Change password</button>
    <div class="empty">You stay signed in here; other devices will need the new password. Update the Android app too.</div>
    <button class="btn ghost" style="width:100%;margin-top:10px" id="me-out">Sign out</button></div>` + list;
  const fail = e => toast(e.message || 'Failed');
  $('#me-out').onclick = async () => { await fetch('/api/logout', { method: 'POST' }); localStorage.removeItem('snap'); location.href = '/login'; };
  $('#me-go').onclick = () => api('/me/password', { method: 'PUT', body: { password: $('#me-p').value } }).then(() => toast('Password changed')).catch(fail);
  if (m.admin) {
    $('#nu-go').onclick = () => api('/users', { method: 'POST', body: { name: $('#nu-n').value.trim(), password: $('#nu-p').value, admin: $('#nu-a').checked } }).then(() => { toast('User added'); renderAccount(); }).catch(fail);
    box.onclick = async e => {
      const d = e.target.dataset;
      if (d.del && confirm(`Delete ${d.del}? Their data file is kept.`)) api('/users/' + encodeURIComponent(d.del), { method: 'DELETE' }).then(() => renderAccount()).catch(fail);
      if (d.pw) { const pw = prompt(`New password for ${d.pw} (8+ characters)`); if (pw) api(`/users/${encodeURIComponent(d.pw)}/password`, { method: 'PUT', body: { password: pw } }).then(() => toast('Password reset')).catch(fail); }
    };
  }
}

const SETTINGS = [['prefs', 'Preferences', 'Color, AI logging and Android app'], ['account', 'Account', 'Password and users'], ['targets', 'Targets', 'Calories, nutrients and weight unit'],
  ['metrics', 'Metrics', 'What the Diary shows and tracks'], ['db', 'Database', 'USDA food updates']];
const flame = ([back, fill]) => `<svg viewBox="96 72 320 320" aria-hidden="true"><rect x="96" y="72" width="320" height="320" fill="${back}"/><path d="M256 96c-40 56-96 96-96 168a96 96 0 0 0 192 0c0-72-56-112-96-168z" fill="${fill}"/><path d="M256 200c-16 24-40 44-40 76a40 40 0 0 0 80 0c0-32-24-52-40-76z" fill="${back}"/></svg>`;
// The server already colors the page it sends; this follows a change (also one made on another device) without reloading.
function applyColor() {
  const c = S.meta.colors.find(x => x.key === S.meta.color);
  $('#color').textContent = c.css; $('meta[name=theme-color]').content = c.bar;
  document.querySelectorAll('link[rel=icon],link[rel=apple-touch-icon]').forEach(l => l.href = '/icon.svg?c=' + c.key);
  $('link[rel=manifest]').href = '/manifest.json?c=' + c.key;
  if (window.FuelNative && FuelNative.color) FuelNative.color(JSON.stringify({ key: c.key, light: c.light, dark: c.dark }));
}
// The Android app is downloaded from GitHub. Up to 0.4.2 it opens links inside itself, so those versions get the address as text.
const APP_RELEASES = 'github.com/latentsorceress/fuel-android/releases';
function appCard() {
  const inApp = window.FuelNative, mine = inApp && FuelNative.version ? FuelNative.version() : '';
  const [a, b, c] = mine.split('.').map(Number), linkOk = !inApp || a > 0 || b > 4 || (b === 4 && c > 2);
  const note = !inApp ? 'Barcode scanner companion. Download the APK on your phone and allow installs from your browser when asked.'
    : linkOk ? 'New versions are on GitHub.' : `New versions are on GitHub. Open this address in your phone’s browser: <b style="overflow-wrap:anywhere;user-select:all">${APP_RELEASES}</b>`;
  return `<div class="card"><h2>Android app</h2>${inApp ? `<div class="src appv"><span>On this phone</span><b>${esc(mine || 'Older than 0.3.0')}</b></div>` : ''}
    <div class="sub" style="color:var(--mute);margin-top:4px">${note}</div>
    ${linkOk ? `<a class="btn" style="display:block;text-align:center;margin-top:10px;text-decoration:none" href="https://${APP_RELEASES}" target="_blank" rel="noopener noreferrer">${inApp ? 'See new versions' : 'Download from GitHub'}</a>` : ''}</div>`;
}
async function renderSettings(typed) {            // typed: what was in the Targets form, kept when the unit changes
  const tg = { ...S.meta.targets, ...(typed || {}).targets }, pr = (typed || {}).profile || S.meta.profile || {}, lb = S.meta.weight_unit === 'lb';
  let lastKg = null;
  try { const w = (await api('/weight?days=60')).weights; if (w.length) lastKg = w[w.length - 1].kg; } catch (_) {}
  const kg = pr.weight_kg || lastKg, cm = pr.height_cm;
  const wv = kg ? (lb ? kg * 2.20462 : kg).toFixed(1) : '';
  const ft = cm ? Math.floor(cm / 2.54 / 12) : '', inch = cm ? Math.round(cm / 2.54 - Math.floor(cm / 2.54 / 12) * 12) : '';
  const act = S.meta.activity || {};
  const tab = localStorage.getItem('settingsTab') || 'targets';
  $('#view').innerHTML = `<div class="setw"><button id="sbar" aria-haspopup="dialog"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg><span id="sname"></span></button>
  <dialog id="snav" aria-label="Settings sections"><nav><h2>Settings</h2>${SETTINGS.map(([k, name, about]) => `<button data-p="${k}">${name}<small>${about}</small></button>`).join('')}</nav></dialog><div class="panes">
  <div class="pane" id="p-targets"><div class="card"><h2>Weight unit</h2><div class="seg" id="wu"><button data-u="lb" class="${S.meta.weight_unit === 'lb' ? 'on' : ''}">lb</button><button data-u="kg" class="${S.meta.weight_unit === 'kg' ? 'on' : ''}">kg</button></div>
    <div class="sub" style="color:var(--mute)">Changes how weight, height and loss or gain rate are entered and shown. Saved right away.</div></div>
  <div class="card"><h2>Calculate my targets</h2>
  <div class="grid2"><div><span class="lbl">Sex</span><select id="c-sex"><option value="male">Male</option><option value="female">Female</option></select></div>
  <div><span class="lbl">Age</span><input id="c-age" type="number" inputmode="numeric" value="${pr.age ?? ''}"></div>
  ${lb ? `<div><span class="lbl">Height ft</span><input id="c-ft" type="number" inputmode="numeric" value="${ft}"></div><div><span class="lbl">in</span><input id="c-in" type="number" inputmode="decimal" value="${inch}"></div>`
       : `<div style="grid-column:1/3"><span class="lbl">Height cm</span><input id="c-cm" type="number" inputmode="decimal" value="${cm ? Math.round(cm) : ''}"></div>`}
  <div><span class="lbl">Weight (${S.meta.weight_unit})</span><input id="c-wt" type="number" inputmode="decimal" step="0.1" value="${wv}"></div>
  <div><span class="lbl">Body fat % (optional)</span><input id="c-bf" type="number" inputmode="decimal" value="${pr.body_fat ?? ''}"></div></div>
  <span class="lbl">Activity</span><select id="c-act">${Object.entries(act).map(([k, d]) => `<option value="${k}" ${k === (pr.activity || 'light') ? 'selected' : ''}>${esc(d)}</option>`).join('')}</select>
  <span class="lbl">Diet style</span><select id="c-diet">${Object.entries(S.meta.diets || {}).map(([k, d]) => `<option value="${k}" ${k === (pr.diet || 'balanced') ? 'selected' : ''}>${esc(d.label)}</option>`).join('')}</select>
  <div class="sub" id="c-diet-desc" style="color:var(--mute);margin:4px 0 8px"></div>
  <span class="lbl">Goal</span><div class="seg" id="c-goal"><button data-g="lose">Lose</button><button data-g="maintain">Maintain</button><button data-g="gain">Gain</button></div>
  <div id="c-rate-wrap"><span class="lbl">Rate (${lb ? 'lb' : 'kg'} per week)</span><input id="c-rate" type="number" inputmode="decimal" step="0.05" value="${pr.rate_kg_week != null ? (lb ? pr.rate_kg_week * 2.20462 : pr.rate_kg_week).toFixed(2) : ''}" placeholder="${lb ? '1.0' : '0.5'}"></div>
  <button class="btn" style="width:100%;margin-top:12px" id="c-go">Calculate</button><div id="c-out"></div></div>
  <div class="card"><h2>Update targets with my weight</h2><div class="seg" id="autot"><button data-a="1" class="${S.meta.auto_targets ? 'on' : ''}">On</button><button data-a="0" class="${S.meta.auto_targets ? '' : 'on'}">Off</button></div>
    <div class="sub" style="color:var(--mute)">Logging today's weight in the Diary recalculates calories and macros with the details above. If you typed in your own calorie or macro targets, those are kept. Saved right away.</div></div>
  <div class="card"><h2>Daily targets</h2><div class="grid2">${S.meta.nutrients.filter(n => tg[n.key] != null || ['kcal', 'protein', 'carbs', 'fat'].includes(n.key)).map(n => `<div><span class="lbl">${n.label} (${n.unit === 'ug' ? 'µg' : n.unit})</span><input data-t="${n.key}" type="number" inputmode="decimal" value="${tg[n.key] ?? ''}"></div>`).join('')}</div></div>
  <button class="btn" style="width:100%" id="save">Save targets</button></div>
  <div class="pane" id="p-metrics"><div id="mx"></div></div>
  <div class="pane" id="p-prefs"><div class="card"><h2>Color</h2><div class="swatches" id="colors">${S.meta.colors.map(c => `<button data-c="${c.key}" class="${c.key === S.meta.color ? 'on' : ''}" aria-pressed="${c.key === S.meta.color}">${flame(c.icon)}${esc(c.label)}</button>`).join('')}</div>
    <div class="sub" style="color:var(--mute);margin-top:8px">Changes Fuel and its icon on all your devices. ${!window.FuelNative ? 'A shortcut already on your home screen may keep its old icon until you add it again.' : FuelNative.color ? 'The app icon changes when you leave the app. If it disappears from your home screen, add it again from the app list.' : 'To change the app icon too, install the newest Android app below.'}</div></div>
    <div class="card" id="aicard"><h2>AI logging</h2><div class="empty">Loading…</div></div>
    ${window.FuelNative && FuelNative.server ? `<div class="card"><h2>Server connection</h2><div class="sub" style="color:var(--mute)">Address and login this app connects to.</div><button class="btn ghost" style="width:100%;margin-top:10px" id="srv">Server address &amp; login</button></div>` : ''}
    ${window.FuelNative && FuelNative.steps ? `<div class="card"><h2>Steps from this phone</h2><div class="sub" style="color:var(--mute)">Reads the phone's step counter, so Steps fills in by itself. Needs the Physical activity permission. Pin Steps under Metrics to show it on the Diary.</div><button class="btn ghost" style="width:100%;margin-top:10px" id="stp">Allow &amp; sync steps</button><div id="stpcfg"></div></div>` : ''}
    ${appCard()}</div>
  <div class="pane" id="p-account"><div id="acct"><div class="card"><div class="empty">Loading…</div></div></div></div>
  <div class="pane" id="p-db"><div class="card"><h2>Food database</h2><div class="sub" style="color:var(--mute)" id="ucount"></div><div id="usda"></div>
    <div class="empty">Source: USDA FoodData Central (Foundation, SR Legacy, Survey/FNDDS and Branded foods).</div></div></div></div></div>`;
  renderUsda();
  const nav = $('#snav');               // slides in on phones, always visible on wide screens (style.css)
  const showPane = p => {
    localStorage.setItem('settingsTab', p); $('#sname').textContent = SETTINGS.find(x => x[0] === p)[1];
    document.querySelectorAll('.pane').forEach(e => e.classList.toggle('on', e.id === 'p-' + p));
    nav.querySelectorAll('button').forEach(b => { const on = b.dataset.p === p; b.classList.toggle('on', on); on ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current'); });
  };
  const sp = $('#stp'); if (sp) sp.onclick = () => syncSteps(true);
  if (window.FuelNative && FuelNative.stepsCfg) FuelNative.stepsCfg();
  const sv = $('#srv'); if (sv) sv.onclick = () => FuelNative.server();
  $('#colors').onclick = async e => {
    const b = e.target.closest('[data-c]'); if (!b || b.dataset.c === S.meta.color) return;
    S.meta = await api('/settings', { method: 'PUT', body: { color: b.dataset.c } }); applyColor();
    $('#colors').querySelectorAll('button').forEach(x => { const on = x.dataset.c === S.meta.color; x.classList.toggle('on', on); x.setAttribute('aria-pressed', on); });
  };
  $('#sbar').onclick = () => nav.showModal();
  nav.onclick = e => {
    const b = e.target.closest('[data-p]');
    if (b) { showPane(b.dataset.p); scrollTo(0, 0); }
    if (nav.open && (b || e.target === nav)) nav.close();        // a tap beside the panel lands on the dialog itself
  };
  showPane(SETTINGS.some(x => x[0] === tab) ? tab : tab === 'ai' ? 'prefs' : 'targets');      // 'ai' was a section of its own
  renderMetricsPane.lay = null; renderMetricsPane();

  $('#c-sex').value = pr.sex || 'male';
  let goal = pr.goal || 'maintain';
  const setGoal = g => { goal = g; document.querySelectorAll('#c-goal button').forEach(b => b.classList.toggle('on', b.dataset.g === g)); $('#c-rate-wrap').style.display = g === 'maintain' ? 'none' : ''; };
  setGoal(goal);
  const dietDesc = () => { $('#c-diet-desc').textContent = ((S.meta.diets || {})[$('#c-diet').value] || {}).desc || ''; };
  $('#c-diet').onchange = dietDesc; dietDesc();
  $('#c-goal').onclick = e => e.target.dataset.g && setGoal(e.target.dataset.g);

  const profile = () => {
    const w = parseFloat($('#c-wt').value);
    const h = lb ? ((parseFloat($('#c-ft').value) || 0) * 12 + (parseFloat($('#c-in').value) || 0)) * 2.54 : parseFloat($('#c-cm').value);
    const r = parseFloat($('#c-rate').value);
    return { sex: $('#c-sex').value, age: parseFloat($('#c-age').value), height_cm: h, weight_kg: lb ? w / 2.20462 : w,
      activity: $('#c-act').value, diet: $('#c-diet').value, goal, rate_kg_week: r > 0 ? (lb ? r / 2.20462 : r) : null, body_fat: parseFloat($('#c-bf').value) || null };
  };
  let calc = null;
  $('#c-go').onclick = async () => {
    const out = $('#c-out');
    try { calc = await api('/targets/calc', { method: 'POST', body: profile() }); }
    catch (e) { out.innerHTML = '<div class="empty" style="color:var(--over)">Fill in sex, age, height and weight (age 14 to 100).</div>'; return; }
    const t = calc.targets, ms = calc.macro_split, adj = calc.adjustment;
    out.innerHTML = `<div class="card" style="margin:12px 0 0;background:var(--bg)">
      <div class="sub" style="color:var(--mute)">Resting burn (${calc.formula}) <b style="color:var(--ink)">${fmt(calc.bmr)}</b> × activity ${calc.activity_factor} = maintenance <b style="color:var(--ink)">${fmt(calc.tdee)}</b> kcal${adj ? `, ${adj > 0 ? '+' : ''}${fmt(adj)} for your goal` : ''}</div>
      <div class="big"><div><b>${fmt(t.kcal)}</b><small>kcal</small></div><div><b>${t.protein}</b><small>protein g (${ms.protein_pct}%)</small></div><div><b>${t.carbs}</b><small>carbs g (${ms.carbs_pct}%)</small></div><div><b>${t.fat}</b><small>fat g (${ms.fat_pct}%)</small></div></div>
      ${calc.notes.map(n => `<div class="empty" style="color:var(--warn)">${esc(n)}</div>`).join('')}
      <div class="empty">Also sets fiber, saturated fat, added sugar, sodium and vitamin and mineral targets for your age and sex.</div>
      <button class="btn" style="width:100%" id="c-apply">Use these targets</button></div>`;
    $('#c-apply').onclick = () => {
      document.querySelectorAll('[data-t]').forEach(i => { if (t[i.dataset.t] != null) i.value = t[i.dataset.t]; });
      toast('Filled in below. Press Save to keep them.');
      $('#save').scrollIntoView({ behavior: 'smooth' });
    };
  };
  renderAccount();
  api('/ai/status').then(st => {
    const names = { '': 'Off', anthropic: 'Claude API', ollama: 'Local model', claude_cli: 'Claude subscription (CLI)' };
    const hints = { anthropic: 'API key set on the server', ollama: 'Local model reachable', claude_cli: 'Bridge reachable' };
    const m = st.month;
    const opt = (v, cur, label) => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''}>${esc(label || v)}</option>`;
    const pick = (slot, list, cur) => `<span class="lbl">${slot === 'ollama_vision' ? 'Model for photos' : 'Model'}</span><select data-slot="${slot}">${list.map(m => opt(m.id || m, cur, m.label ? `${m.label}${m.in != null ? ` ($${m.in} / $${m.out} per M tokens)` : ''}` : m)).join('')}</select>`;
    let models = '';
    if (st.provider === 'anthropic') models = pick('anthropic', st.choices.anthropic, st.selected.anthropic);
    else if (st.provider === 'claude_cli') models = pick('claude_cli', st.choices.claude_cli, st.selected.claude_cli);
    else if (st.provider === 'ollama') models = st.choices.ollama.length ? pick('ollama', st.choices.ollama, st.selected.ollama) + pick('ollama_vision', st.choices.ollama, st.selected.ollama_vision) : '<div class="sub" style="color:var(--mute);margin-top:6px">No models installed yet. See the README.</div>';
    $('#aicard').innerHTML = `<h2>AI logging</h2><div class="sub" style="color:var(--mute);margin-bottom:6px">Chat or photograph a meal, or scan a nutrition label. Food data always comes from the database.</div>
      <select id="aiprov">${Object.keys(names).map(k => `<option value="${k}" ${st.provider === k ? 'selected' : ''}>${names[k]}${k && !st.available[k] ? ' (not set up)' : ''}</option>`).join('')}</select>${models}
      <div class="sub" style="color:var(--mute);margin-top:8px">${st.provider && st.available[st.provider] ? '✓ ' + hints[st.provider] + '. ' : ''}This month: ${m.calls} request${m.calls === 1 ? '' : 's'}${st.provider === 'anthropic' || m.cost ? ` · about $${m.cost.toFixed(3)} of $${m.cap.toFixed(2)} cap` : ''}</div>`;
    $('#aicard').querySelectorAll('select[data-slot]').forEach(el => el.onchange = async () => { await api('/ai/model', { method: 'PUT', body: { slot: el.dataset.slot, model: el.value } }); toast('Model saved'); });
    $('#aiprov').onchange = async e => { await api('/ai/provider', { method: 'PUT', body: { provider: e.target.value } }); toast('Saved'); renderSettings(); };
  }).catch(() => {});
  $('#wu').onclick = async e => { const u = e.target.dataset.u; if (u && u !== S.meta.weight_unit) { S.meta = await api('/settings', { method: 'PUT', body: { weight_unit: u } });
    renderSettings({ profile: profile(), targets: Object.fromEntries([...document.querySelectorAll('[data-t]')].map(i => [i.dataset.t, i.value])) }); } };
  $('#autot').onclick = async e => {
    const a = e.target.dataset.a; if (a == null || (a === '1') === S.meta.auto_targets) return;
    const before = JSON.stringify([S.meta.targets, S.meta.profile]);
    S.meta = await api('/settings', { method: 'PUT', body: { auto_targets: a === '1' } });
    toast(a === '1' ? 'Targets follow your weight' : 'Targets stay as they are');
    if (JSON.stringify([S.meta.targets, S.meta.profile]) !== before) return renderSettings();
    document.querySelectorAll('#autot button').forEach(b => b.classList.toggle('on', b.dataset.a === a));   // keep unsaved edits in the form
  };
  $('#save').onclick = async () => {
    const targets = {}; document.querySelectorAll('[data-t]').forEach(i => { if (i.value !== '') targets[i.dataset.t] = +i.value; });
    const p = profile(); const body = { targets };
    if (p.age && p.height_cm && p.weight_kg) body.profile = p;
    S.meta = await api('/settings', { method: 'PUT', body });
    toast('Targets saved');
  };
}

// ------------------------------------------------------------ router
function render() {
  if (S.tab === 'diary') renderDiary();
  else if (S.tab === 'meals') renderMeals();
  else if (S.tab === 'nutrients') renderNutrients();
  else if (S.tab === 'trends') renderTrends();
  else renderSettings();
}
async function setTab(t) {
  S.tab = t; syncBack(); document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === t));
  if (t === 'settings') { S.meta = await api('/meta'); applyColor(); }
  if (t === 'diary' || t === 'nutrients') await loadDiary(); else if (t === 'meals') await loadMeals(); else render();
}
$('#tabs').onclick = e => { const t = e.target.dataset.tab; if (t) setTab(t); };
// Today's diary is kept in this browser, so opening Fuel shows it at once; the server's answer replaces it a moment later.
const keepSnap = () => { try { if (S.diary.day === iso(new Date())) localStorage.setItem('snap', JSON.stringify({ meta: S.meta, diary: S.diary })); } catch (_) {} };
const readSnap = () => { try { const s = JSON.parse(localStorage.getItem('snap')); return s && s.diary.day === S.day && s.meta ? s : null; } catch (_) { return null; } };
(async () => {
  let snap = readSnap();
  if (snap) try { S.meta = snap.meta; S.diary = snap.diary; applyColor(); render(); } catch (_) { snap = null; }      // written by another version
  try {
    const day = S.day, before = writes, [m, d] = await Promise.all([api('/meta'), api('/diary?day=' + day)]);
    const same = snap && JSON.stringify([m, d]) === JSON.stringify([S.meta, S.diary]);
    S.meta = m; if (S.day === day) S.diary = d;
    if (writes !== before) { applyColor(); if (S.tab === 'diary') await loadDiary(); }      // something was logged meanwhile: d may lack it
    else if (!same) { applyColor(); if (S.tab === 'diary' || S.tab === 'nutrients') render(); }
    if ((m.layout || []).some(sec => sec.keys.includes('steps'))) syncSteps();
  } catch (e) {
    if (snap) toast('Can’t reach the server. This is the copy saved on this device.');
    else { $('#view').innerHTML = '<div class="empty">Can’t reach the server.</div><button class="btn" style="width:100%" id="again">Try again</button>'; $('#again').onclick = () => location.reload(); }
  }
  if ('serviceWorker' in navigator) {
    const had = !!navigator.serviceWorker.controller;
    navigator.serviceWorker.addEventListener('controllerchange', () => { if (had && !window._swr) { window._swr = 1; location.reload(); } });
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }
})();
