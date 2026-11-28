/* WT Tarayıcı – web uygulaması (v5: trend filtresi, piyasa durumu, bilanço, sektör, stop, performans)
 * Aşama 1 (WT alpha listeleri) sunucuda (GitHub Actions) hesaplanır.
 * Aşama 2 (kırılım), puanlama ve izleme listesi burada, seçtiğin göstergelerle hesaplanır.
 */
(() => {
"use strict";

// ------------------------------------------------------------ ayarlar
const DEFAULTS = {
  st:   { on: true,  atr: 10, mult: 3 },
  ema:  { on: true,  fast: 5, slow: 12 },
  macd: { on: false, fast: 12, slow: 26, sig: 9 },
  wtx:  { on: true,  lookback: 3 },
  combine: "any",              // any = herhangi biri, all = hepsi
  rsi: { role: "confirm", len: 14, mode: "cross" },   // confirm | require | off
  lookback: 2, rsiLookback: 3,
  obBull: false, osBear: false,
  // risk filtreleri: label = sadece etiket, penalize = puan düşür, hide = gizle
  // v2: geçmiş test (US günlük) trend ve piyasa cezasının sonucu iyileştirmediğini gösterdi → varsayılan sadece etiket
  risk: { v: 2, trend: "label", regime: false, earnDays: 7, earn: "penalize", atrMult: 2 },
};
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};
const clone = o => JSON.parse(JSON.stringify(o));
function mergeDeep(base, over) {
  const out = clone(base);
  for (const k in over || {}) {
    if (over[k] && typeof over[k] === "object" && !Array.isArray(over[k]) && out[k]) Object.assign(out[k], over[k]);
    else if (k in out) out[k] = over[k];
  }
  return out;
}
const RAW_CFG = store.get("wt_cfg", {});
let CFG = mergeDeep(DEFAULTS, RAW_CFG);
if (RAW_CFG.risk && (RAW_CFG.risk.v || 1) < 2) {   // eski varsayılanlardan bir kereliğine geçiş
  CFG.risk = { ...CFG.risk, v: 2, trend: "label", regime: false };
  store.set("wt_cfg", CFG);
}
const UI = Object.assign({
  market: "us", tab: "signals",
  sigTf: "daily", sigDir: "BULL", fNew: false, fStrong: false, fTrend: false,   // sinyaller
  perfTf: "daily", perfDir: "BULL", perfH: "20", perfStrat: "wt", // performans
  strat: "wt",                                                    // sinyaller: hangi strateji
  mxWin: "52", mxGrp: "all", mxPair: 0, mxOpen: "", calOpen: "", indOpen: "",  // piyasalar
  listTf: "daily", listSide: "oversold", listStatus: "all", wtxOnly: false, deep: false,   // listeler
  watchTf: "daily",                                         // izleme
  bySec: true,                                              // sinyalleri sektör başlıklarıyla grupla
  rgView: "sig", rgState: "1",                              // rejim sekmesi
}, store.get("wt_ui4", {}));
if (UI.sigTf === "all") UI.sigTf = "daily";
if (!UI.simSeen) { UI.perfH = "sim"; UI.simSeen = 1; }   // yeni işlem testi bir kez varsayılan açılır
if (!UI.sigDir) UI.sigDir = "BULL";
const saveUI = () => store.set("wt_ui4", UI);

const { analyze } = window.WTI;
const TF_ORDER = ["4h", "daily", "weekly"];
const TF_LABEL = { "4h": "4S", daily: "Günlük", weekly: "Haftalık" };
const TF_SHORT = { "4h": "4S", daily: "G", weekly: "H" };
const dirsFor = side => side === "oversold" ? (CFG.osBear ? ["BULL", "BEAR"] : ["BULL"])
                                            : (CFG.obBull ? ["BEAR", "BULL"] : ["BEAR"]);

// ------------------------------------------------------------ veri
const cache = {};
let META = null;
async function getJSON(path) {
  if (window.DEMO) { if (window.DEMO[path]) return window.DEMO[path]; throw new Error("demo: " + path); }
  if (cache[path]) return cache[path];
  const v = META && META.updated ? encodeURIComponent(META.updated) : Date.now();
  const r = await fetch(path + "?v=" + v, { cache: "no-cache" });
  if (!r.ok) throw new Error(r.status + " " + path);
  return (cache[path] = await r.json());
}
const safe = s => s.replace(/[^A-Za-z0-9_-]/g, "_");
const tfsOf = m => TF_ORDER.filter(tf => META && META.markets && META.markets[m] && META.markets[m][tf]);
const DS = {};          // "us_daily" → veri seti
async function loadDS(m, tf) {
  const k = `${m}_${tf}`;
  if (DS[k]) return DS[k];
  try { DS[k] = await getJSON(`data/${k}.json`); } catch { DS[k] = null; }
  return DS[k];
}

// ------------------------------------------------------------ sinyal + puan
/** Sinyal bu bardan kaç bar önce başladı (0 = son bar, yani YENİ) */
function ageOf(R, dir, i = R.L - 1) {
  let a = 0;
  while (a < 30 && i - a - 1 >= 0 && R.signalAt(i - a - 1, dir)) a++;
  return a;
}
/** 0–100 puan: RSI teyidi, tetikleyici sayısı, WT kesişimi, bölge derinliği, tazelik, bölgede olma */
function scoreOf(sg, row, age) {
  const t = sg.trig.filter(x => x !== "RSI");
  let s = sg.strength === "WEAK" ? 20 : 45;
  s += Math.min(2, Math.max(0, t.length - 1)) * 8;
  if (t.includes("WTX")) s += 10;
  if (row && /2$/.test(row.zl || "")) s += 10;
  s += age === 0 ? 15 : age === 1 ? 10 : age === 2 ? 5 : 0;
  if (row && row.st) s += row.st === "active" ? 4 : -Math.min(4, row.bse || 0);
  return Math.max(0, Math.min(100, Math.round(s)));
}
// ------------------------------------------------------------ bağlam: trend, bilanço, sektör, stop, piyasa
const SECTOR_TR = {
  "Technology": "Teknoloji", "Healthcare": "Sağlık", "Financial Services": "Finans", "Consumer Cyclical": "Döngüsel tüketim",
  "Consumer Defensive": "Temel tüketim", "Industrials": "Sanayi", "Energy": "Enerji", "Utilities": "Kamu hizmetleri",
  "Real Estate": "Gayrimenkul", "Basic Materials": "Hammadde", "Communication Services": "İletişim",
};
const secName = s => s ? (SECTOR_TR[s] || s) : null;
const trendName = (tf, ds) => { const ll = ((ds && ds.trend_len) || [50, 200])[1]; return `${ll}${tf === "weekly" ? "H" : tf === "4h" ? " bar" : "G"}`; };
const shortName = (tf, ds) => { const ls = ((ds && ds.trend_len) || [50, 200])[0]; return `${ls}${tf === "weekly" ? "H" : tf === "4h" ? " bar" : "G"}`; };
const ctxOf = (ds, s) => (ds && ds.ctx && ds.ctx[s]) || {};
const todayUTC = () => { const d = new Date(); return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()); };
const daysTo = iso => iso ? Math.round((Date.parse(iso + "T00:00:00Z") - todayUTC()) / 864e5) : null;
const fmtDay = iso => new Date(iso + "T00:00:00Z").toLocaleDateString("tr-TR", { timeZone: "UTC", day: "numeric", month: "short" });
const pct = (v, d = 1) => { if (v == null || isNaN(v)) return "–"; const a = Math.abs(v).toFixed(d), z = +a === 0;
  return `${z ? "" : v > 0 ? "+" : "−"}%${a.replace(".", ",")}`; };
const regimeOf = m => (META && META.markets && META.markets[m] && META.markets[m].regime) || null;
/** Sinyal kartının ihtiyaç duyduğu risk bilgileri */
function riskOf(ds, row, dir, m) {
  const cx = ctxOf(ds, row.s), t = cx.t || [];
  const above = t[0];
  const trend = above == null ? null : (above === 1) === (dir === "BULL") ? "with" : "against";
  const ed = m === "crypto" ? null : daysTo(cx.er);
  const earnSoon = ed != null && ed >= 0 && +CFG.risk.earnDays > 0 && ed <= +CFG.risk.earnDays;
  const rg = regimeOf(m), st = rg && rg.state;
  const mktAgainst = !!st && (dir === "BULL" ? (st === "risk_off" || st === "weak") : st === "risk_on");
  let stop = null;
  if (cx.a && row.c) {
    const px = dir === "BULL" ? row.c - CFG.risk.atrMult * cx.a : row.c + CFG.risk.atrMult * cx.a;
    if (px > 0) stop = { px, pct: (px / row.c - 1) * 100 };
  }
  return { cx, trend, dist: t[1], cross: t[4], crossAgo: t[5], ed, earnSoon, mktAgainst, stop, sec: secName(cx.sec), hi: cx.hi };
}
const SIG = {};         // "us_daily" → sinyal listesi
let cfgVersion = 0;
function signalsFor(m, tf) {
  const k = `${m}_${tf}`, ds = DS[k];
  if (!ds) return [];
  if (SIG[k] && SIG[k].v === cfgVersion) return SIG[k].list;
  const list = [];
  const RK = CFG.risk;
  for (const side of ["oversold", "overbought"]) {
    for (const row of ds.lists[side]) {
      const b = ds.bars[row.s]; if (!b || b.c.length < 30) continue;
      const R = analyze(b, CFG, ds.wt);
      row._wtx = R.wtxAgo(side === "oversold" ? "BULL" : "BEAR");
      for (const dir of dirsFor(side)) {
        const sg = R.signalAt(R.L - 1, dir);
        if (!sg) continue;
        const age = ageOf(R, dir);
        const rk = riskOf(ds, row, dir, m);
        if (RK.trend === "hide" && rk.trend === "against") continue;
        if (RK.earn === "hide" && rk.earnSoon) continue;
        let score = scoreOf(sg, row, age);
        const why = [];
        if (RK.trend === "penalize" && rk.trend === "against") { score -= 15; why.push("trend tersine −15"); }
        if (RK.earn === "penalize" && rk.earnSoon) { score -= 10; why.push("bilanço yakın −10"); }
        if (RK.regime && rk.mktAgainst) { score -= 10; why.push("piyasa ters −10"); }
        score = Math.max(0, Math.min(100, score));
        list.push({ m, tf, row, side, dir, ...sg, age, score, why, rk, rsi: R.rsi[R.L - 1], live: !!ds.live });
      }
    }
  }
  list.sort((a, b) => b.score - a.score || a.age - b.age);
  SIG[k] = { v: cfgVersion, list };
  return list;
}
function invalidate() { cfgVersion++; }

// ------------------------------------------------------------ yardımcılar
const $ = s => document.querySelector(s);
const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmtPx = v => v == null || isNaN(v) ? "–" : v >= 1000 ? v.toLocaleString("en-US", { maximumFractionDigits: 0 }) :
  v >= 1 ? v.toFixed(2) : v.toPrecision(3);
const exOf = tv => (tv || "").split(":")[0];
const symOf = s => s.replace("/", "·");
const agoTxt = (n, tf) => n === 0 ? "bu bar" : `${n} bar önce`;
const trigTxt = t => t.filter(x => x !== "RSI").join(" + ");
let shown = 120;
function toast(t) { const e = $("#toast"); e.textContent = t; e.classList.add("on"); clearTimeout(toast.h); toast.h = setTimeout(() => e.classList.remove("on"), 2200); }
const chip = (on, attrs, label) => `<button class="chip ${on ? "on" : ""}" ${attrs}>${label}</button>`;
function scoreHTML(sc) {
  const cls = sc >= 70 ? "hi" : sc >= 50 ? "mid" : "";
  return `<span class="score ${cls}" title="Puan"><span class="bar"><i style="width:${sc}%"></i></span><b>${sc}</b></span>`;
}
function fmtWhen(iso) {
  return new Date(iso).toLocaleString("tr-TR", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

// ------------------------------------------------------------ üst bilgi
function updateHeader() {
  const mm = META && META.markets && META.markets[UI.market];
  if (window.DEMO) { $("#upd").textContent = "Demo verisi · gerçek tarama değil"; return; }
  if (!mm || !tfsOf(UI.market).length) { $("#upd").textContent = "Bu piyasa henüz taranmadı"; return; }
  const last = TF_ORDER.filter(tf => mm[tf]).map(tf => mm[tf].generated).sort().pop();
  const live = mm["4h"] && mm["4h"].live ? " · 4S son bar canlı" : "";
  const n = (mm.daily || mm["4h"] || {}).universe_size;
  $("#upd").textContent = `Son tarama ${fmtWhen(last)}${n ? ` · ${n} sembol` : ""}${live}`;
}

// ------------------------------------------------------------ piyasa durumu bandı
const REGIME_TXT = {
  risk_on: ["Yükseliş", "on", "Endeksler uzun ortalamanın üstünde ve hisselerin çoğu yükseliş trendinde."],
  mixed: ["Karışık", "mid", "Endeksler ve hisseler farklı yönleri gösteriyor. Sinyallerde seçici ol."],
  weak: ["Zayıf", "weak", "Endeksler uzun ortalamanın altında."],
  risk_off: ["Riskten kaçış", "off", "Endeksler uzun ortalamanın altında ve hisselerin çoğu düşüş trendinde."],
};
function regimeHTML(m, dir, strat = "wt") {
  const rg = regimeOf(m);
  if (!rg || !rg.state || rg.state === "unknown") return "";
  const [lbl, cls, txt] = REGIME_TXT[rg.state] || ["?", "", ""];
  const [ls, ll] = rg.lens || [50, 200];
  const b = (rg.bench || []).map(x => `<b>${esc(x.name)}</b> ${ll}G ${x.above ? "üstünde" : "altında"} (${pct(x.dist)}, ${x.days} gündür)`);
  const who = m === "crypto" ? "pariteler" : "hisseler";
  let br = "";
  if (rg.p50 != null) {
    const h = rg.hist || [], old = h.length > 5 ? h[h.length - 6] : null;
    br = `${ls}G ortalamanın üstündeki ${who}: <b>%${Math.round(rg.p50)}</b>${old && old.p50 != null ? ` (5 gün önce %${Math.round(old.p50)})` : ""} · ${ll}G üstündeki: <b>%${Math.round(rg.p200 ?? 0)}</b>`;
  }
  const pen = CFG.risk.regime && dir && ((dir === "BULL" && (rg.state === "risk_off" || rg.state === "weak")) || (dir === "BEAR" && rg.state === "risk_on"))
    ? ` ${dir === "BULL" ? "Yükseliş" : "Düşüş"} sinyallerinin puanı 10 düşürüldü.` : "";
  // geçmiş testte bu piyasa durumunda sinyaller ne yaptı (ilk endekse göre, günlük, 20 bar)
  let hist = "";
  const P = PERF[m], T = P && P.tf && P.tf.daily, b0 = (rg.bench || [])[0];
  const SG = strat !== "wt" ? (T && T.strats && T.strats[strat]) : (T && T[dir]);
  if (T && b0 && dir && SG) {
    const G = SG.groups, up = !!b0.above, s = G[up ? "mkt_up" : "mkt_dn"], r = G[up ? "rnd_up" : "rnd_dn"];
    const ss = s && s.h["20"], rr = r && r.h["20"];
    if (ss && ss.n >= 30) {
      hist = `<div class="rg4">Geçmiş testte ${esc(b0.name)} ${ll}G ${up ? "üstündeyken" : "altındayken"} ${strat !== "wt" ? `“${esc(STRAT_META[strat].name)}”` : dir === "BULL" ? "yükseliş" : "düşüş"} sinyalleri 20 bar sonra <b>%${Math.round(ss.win)}</b> isabet, ortalama <b>${pct(ss.avg)}</b> verdi${rr ? `; aynı dönemde rastgele alım %${Math.round(rr.win)}, ortalama ${pct(rr.avg)}` : ""}. <span class="mut">(${ss.n} sinyal)</span></div>`;
    }
  }
  return `<div class="regime ${cls}"><div class="rg1"><span>Piyasa durumu</span><b>${lbl}</b>${rg.date ? `<span class="rgd">${esc(fmtDay(rg.date))}</span>` : ""}</div>
    <div class="rg2">${[...b, br].filter(Boolean).join(" · ")}</div><div class="rg3">${txt}${pen}</div>${hist}</div>`;
}
/** Sektör dağılımı: [[sektör, adet], ...] ve en büyük payın uyarısı */
function sectorMix(syms, ds) {
  const cnt = {}; let known = 0;
  for (const s of syms) { const sc = secName(ctxOf(ds, s).sec); if (!sc) continue; known++; cnt[sc] = (cnt[sc] || 0) + 1; }
  const arr = Object.entries(cnt).sort((a, b) => b[1] - a[1]);
  return { arr, known, top: arr[0] ? { name: arr[0][0], n: arr[0][1], share: arr[0][1] / known } : null };
}

// ------------------------------------------------------------ sektöre göre gruplama
const SEC_CHIP = () => chip(UI.bySec, 'data-t="bySec"', "Sektöre göre");
function secLabel(m, ds, s) {
  const cx = ctxOf(ds, s), al = ds && ds.all && ds.all[s];
  if (m === "crypto") return (cx.sl && cx.sl.sec) || (al && al[1]) || "Diğer kriptolar";
  return secName(cx.sec || (al && al[1])) || "Sektörü bilinmeyen";
}
/** ITEMS'ı sektör gruplarına göre sıralar (kalabalık sektör önce, grup içinde mevcut sıra korunur) */
function secSort(items, ds, m) {
  if (!UI.bySec) return items;
  const cnt = {};
  items.forEach((x, i) => { x._sec = secLabel(m, ds, x.row.s); x._ord = i; cnt[x._sec] = (cnt[x._sec] || 0) + 1; });
  const unk = k => /bilinmeyen|Diğer/.test(k) ? 1 : 0;
  items.forEach(x => { x._secN = cnt[x._sec]; });
  return items.slice().sort((a, b) => unk(a._sec) - unk(b._sec) || b._secN - a._secN || a._sec.localeCompare(b._sec, "tr") || a._ord - b._ord);
}
function cardsHTML(cardFn) {
  let h = "", cur = null;
  ITEMS.slice(0, shown).forEach((x, i) => {
    if (UI.bySec && x._sec !== cur) { cur = x._sec; h += `<div class="sechead"><span>${esc(cur)}</span><b>${x._secN}</b></div>`; }
    h += cardFn(x, i);
  });
  return h;
}

// ------------------------------------------------------------ stratejiler
const STRAT_META = {
  wt: { short: "WT dip dönüşü", name: "WT dipten dönüş" },
  regime: { short: "Rejim", name: "Rejime göre (ADX + EMA)", own: true,
    desc: "Her hisse ADX(14) ve EMA 20/50'ye göre sınıflanır; bütün kararlar günlük kapanışa göre ve sinyal mumunda hacim son 20 gün ortalamasının en az %20 üstünde olmalı. Yükselen (ADX > 25, fiyat > EMA50, EMA20 > EMA50): EMA20'ye geri çekilip RSI 40–65'ten yukarı dönen, hacimli yeşil mumda alım; stop 2 ATR altı, hedef 3,5 ATR ya da EMA20 altında art arda 2 kapanışta çıkış. Düşen (ADX > 25, fiyat < EMA50, EMA20 < EMA50): alım yok; EMA20 direncinden hacimli kırmızı mumla reddedilip RSI 35–60'tan aşağı dönünce açığa satış; stop 2 ATR üstü, hedef 3 ATR ya da EMA20 üstünde kapanışta çıkış. Yatay (ADX ≤ 25): alt Bollinger'e (20, 2) değip RSI 35 altından yukarı dönen hacimli mumda alım, risk/ödül en az 1,5 ise; stop 1,5 ATR altı, üst Bollinger'de ya da RSI 68 üstünde çıkış." },
  trend_wt: { short: "Trend WT", name: "Trendde WT dönüşü",
    desc: "Hisse yükseliş trendinde: fiyat 200G ortalamanın, 50G ortalama da 200G'nin üstünde. Kısa bir geri çekilmede WT1 sıfırın altındayken (−20 altı) WT2'yi yukarı kesti." },
  breakout: { short: "Zirve kırılımı", name: "52 haftalık zirve kırılımı",
    desc: "Kapanış son 52 haftanın en yükseğinde, önceki 20 günde yeni zirve yoktu (ilk kırılım) ve hacim 50 günlük ortalamanın en az 1,5 katı." },
  rs: { short: "Göreli güç", name: "Göreli güç (6 ay)",
    desc: "200G ortalamanın üstündeki hisseler arasında son 6 ayda (son ay hariç) en çok yükselen %10'luk dilim. Geçmiş testte her ayın ilk işlem günü alındığı varsayılır; liste ay içinde değişebilir." },
};
const SHARED = () => Object.keys(STRAT_META).filter(k => !STRAT_META[k].own);   // Rejim kendi sekmesinde
const stratChips = (key, cur, counts = {}) => `<div class="chips">${Object.entries(STRAT_META).filter(([, v]) => !v.own).map(([k, v]) =>
  chip(cur === k, `data-k="${key}" data-v="${k}"`, `${v.short}${counts[k] != null ? ` · ${counts[k]}` : ""}`)).join("")}</div>`;
const COPY_BTN = `<button class="iconbtn sm" id="btnCopy" aria-label="TradingView listesini kopyala" title="TradingView listesini kopyala"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/></svg></button>`;

// ------------------------------------------------------------ alt başlık (sekmeye göre)
function renderSub() {
  const tfs = tfsOf(UI.market);
  let h = "";
  if (STRAT_META[UI.strat] && STRAT_META[UI.strat].own) UI.strat = "wt";
  if (UI.tab === "regime") {
    if (!["1", "-1", "0", "9"].includes(String(UI.rgState))) UI.rgState = "1";
    const T = PERF[UI.market] && PERF[UI.market].tf && PERF[UI.market].tf.daily, now = (T && T.rgnow) || {};
    const ds = DS[`${UI.market}_daily`], nsig = ds && ds.strats && ds.strats.regime ? ds.strats.regime.length : null;
    const cnt = v => Object.values(now).filter(x => x[0] === v).length;
    h += `<div class="seg">${[["sig", `Bugünkü sinyaller${nsig != null ? `<span class="n">${nsig}</span>` : ""}`], ["list", "Hisse durumları"], ["test", "Geçmiş test"]].map(([k, l]) =>
      `<button data-k="rgView" data-v="${k}" class="${UI.rgView === k ? "on" : ""}">${l}</button>`).join("")}</div>`;
    if (UI.rgView === "list") h += `<div class="chips">${[[1, "Yükselen"], [-1, "Düşen"], [0, "Yatay"], [9, "Geçiş"]].map(([v, l]) => chip(+UI.rgState === v, `data-k="rgState" data-v="${v}"`, `${l} · ${cnt(v)}`)).join("")}</div>`;
    if (UI.rgView !== "test") h += `<div class="subrow"><input class="search" id="search" type="search" placeholder="${UI.rgView === "list" ? "Sembol ara (bütün durumlarda)" : "Sembol ara"}" autocomplete="off" autocapitalize="characters">${UI.rgView === "sig" ? COPY_BTN : ""}</div><div class="chips">${SEC_CHIP()}</div>`;
  } else if (UI.tab === "signals" && UI.strat !== "wt" && STRAT_META[UI.strat]) {
    const dsd = DS[`${UI.market}_daily`], counts = {};
    if (dsd && dsd.strats) for (const k in dsd.strats) counts[k] = dsd.strats[k].length;
    h += stratChips("strat", UI.strat, counts) + `<div class="subrow"><input class="search" id="search" type="search" placeholder="Sembol ara" autocomplete="off" autocapitalize="characters">${COPY_BTN}</div><div class="chips">${SEC_CHIP()}</div>`;
  } else if (UI.tab === "signals") {
    UI.strat = "wt";
    h += stratChips("strat", "wt");
    if (!tfs.includes(UI.sigTf)) UI.sigTf = tfs.includes("daily") ? "daily" : tfs[0];
    const cnt = SIGCOUNT[`${UI.market}_${UI.sigTf}`] || {};
    const n = d => cnt[d] != null ? `<span class="n">${cnt[d]}</span>` : "";
    h += `<div class="seg">${tfs.map(tf => `<button data-k="sigTf" data-v="${tf}" class="${UI.sigTf === tf ? "on" : ""}">${TF_LABEL[tf]}</button>`).join("")}</div>
         <div class="seg"><button data-k="sigDir" data-v="BULL" class="${UI.sigDir === "BULL" ? "on" : ""}">▲ Yükseliş${n("BULL")}</button><button data-k="sigDir" data-v="BEAR" class="${UI.sigDir === "BEAR" ? "on" : ""}">▼ Düşüş${n("BEAR")}</button></div>
         <div class="subrow"><input class="search" id="search" type="search" placeholder="Sembol ara" autocomplete="off" autocapitalize="characters">
           <button class="iconbtn sm" id="btnCopy" aria-label="TradingView listesini kopyala" title="TradingView listesini kopyala"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/></svg></button></div>
         <div class="chips">${chip(UI.fNew, 'data-t="fNew"', `Sadece yeni${cnt.NEW ? ` · ${cnt.NEW}` : ""}`)}${chip(UI.fStrong, 'data-t="fStrong"', "Sadece güçlü")}${chip(UI.fTrend, 'data-t="fTrend"', `Trend yönünde (${trendName(UI.sigTf, DS[`${UI.market}_${UI.sigTf}`])})`)}${SEC_CHIP()}</div>`;
  } else if (UI.tab === "lists") {
    if (!tfs.includes(UI.listTf)) UI.listTf = tfs.includes("daily") ? "daily" : tfs[0];
    const dsk = `${UI.market}_${UI.listTf}`, ds = DS[dsk];
    const n = s => ds ? `<span class="n">${ds.lists[s].length}</span>` : "";
    const wtp = (ds && ds.wt) || (META && META.wt) || {};
    h += `<div class="row2">
        <div class="seg">${tfs.map(tf => `<button data-k="listTf" data-v="${tf}" class="${UI.listTf === tf ? "on" : ""}">${TF_LABEL[tf]}</button>`).join("")}</div>
        <div class="seg"><button data-k="listSide" data-v="oversold" class="${UI.listSide === "oversold" ? "on" : ""}">OS${n("oversold")}</button><button data-k="listSide" data-v="overbought" class="${UI.listSide === "overbought" ? "on" : ""}">OB${n("overbought")}</button></div></div>
      <div class="subrow"><input class="search" id="search" type="search" placeholder="Sembol ara" autocomplete="off" autocapitalize="characters">
        <button class="iconbtn sm" id="btnCopy" aria-label="TradingView listesini kopyala"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/></svg></button></div>
      <div class="chips">
        ${chip(UI.wtxOnly, 'data-t="wtxOnly"', `WT kesişimi · son ${CFG.wtx.lookback} bar`)}
        ${chip(UI.listStatus === "active", 'data-k="listStatus" data-v="active" data-toggle="1"', "Bölgede")}
        ${chip(UI.listStatus === "exited", 'data-k="listStatus" data-v="exited" data-toggle="1"', "Çıkmış")}
        ${chip(UI.deep, 'data-t="deep"', UI.listSide === "oversold" ? `${wtp.os_level2 ?? -53} altı` : `${wtp.ob_level2 ?? 53} üstü`)}
        ${SEC_CHIP()}</div>`;
  } else if (UI.tab === "macro") {
    const W = { "26": "6 ay", "52": "1 yıl", "104": "2 yıl", "260": "5 yıl" };
    h += `<div class="chips"><span class="chiplbl">Korelasyon</span>${Object.entries(W).map(([k, v]) => chip(UI.mxWin === k, `data-k="mxWin" data-v="${k}"`, v)).join("")}</div>
      <div class="chips">${Object.entries({ all: "Tümü", ...GRP_TR }).map(([k, v]) => chip(UI.mxGrp === k, `data-k="mxGrp" data-v="${k}"`, v)).join("")}</div>`;
  } else if (UI.tab === "perf") {
    if (!STRAT_META[UI.perfStrat] || STRAT_META[UI.perfStrat].own) UI.perfStrat = "wt";
    const isS = UI.perfStrat !== "wt";
    const ptfs = TF_ORDER.filter(tf => perfTfs(UI.market).includes(tf) && (!isS || tf === "daily"));
    if (ptfs.length && !ptfs.includes(UI.perfTf)) UI.perfTf = ptfs[0];
    const simOn = UI.perfH === "sim";
    if (isS || simOn) UI.perfDir = "BULL";
    if (simOn && ptfs.includes("daily")) UI.perfTf = "daily";
    h += stratChips("perfStrat", UI.perfStrat);
    const hChips = `<div class="chips">${chip(simOn, 'data-k="perfH" data-v="sim"', "İşlem testi")}<span class="chiplbl">${simOn ? "· ya da sinyalden sonra:" : "Sinyalden sonra"}</span>${["5", "20", "60"].map(x => chip(UI.perfH === x, `data-k="perfH" data-v="${x}"`, `${x} bar`)).join("")}</div>`;
    if (ptfs.length && (isS || simOn)) h += hChips;
    else if (ptfs.length) h += `<div class="row2"><div class="seg">${ptfs.map(tf => `<button data-k="perfTf" data-v="${tf}" class="${UI.perfTf === tf ? "on" : ""}">${TF_LABEL[tf]}</button>`).join("")}</div>
      <div class="seg"><button data-k="perfDir" data-v="BULL" class="${UI.perfDir === "BULL" ? "on" : ""}">▲ Yükseliş</button><button data-k="perfDir" data-v="BEAR" class="${UI.perfDir === "BEAR" ? "on" : ""}">▼ Düşüş</button></div></div>
      ${hChips}`;
  } else {
    if (!tfs.includes(UI.watchTf)) UI.watchTf = tfs.includes("daily") ? "daily" : tfs[0];
    h += `<div class="seg">${tfs.map(tf => `<button data-k="watchTf" data-v="${tf}" class="${UI.watchTf === tf ? "on" : ""}">${TF_LABEL[tf]}</button>`).join("")}</div>`;
  }
  const keep = document.activeElement && document.activeElement.id === "search" ? $("#search").value : (renderSub.q || "");
  $("#sub").innerHTML = h;
  const s = $("#search"); if (s) s.value = keep;
}
const query = () => { const s = $("#search"); return (renderSub.q = s ? s.value.trim().toUpperCase() : ""); };

// ------------------------------------------------------------ SİNYALLER
let ITEMS = [];
const SIGCOUNT = {};
async function renderSignals() {
  if (UI.strat !== "wt" && STRAT_META[UI.strat]) return renderStrat();
  const tfs = tfsOf(UI.market), tf = UI.sigTf;
  if (!tfs.length) { $("#main").innerHTML = `<div class="empty">Bu piyasa için henüz veri yok. İlk tarama bitince burada görünecek.</div>`; ITEMS = []; return; }
  await loadDS(UI.market, tf);
  const all = signalsFor(UI.market, tf);
  const k = `${UI.market}_${tf}`, before = JSON.stringify(SIGCOUNT[k] || {});
  SIGCOUNT[k] = { BULL: all.filter(x => x.dir === "BULL").length, BEAR: all.filter(x => x.dir === "BEAR").length,
                  NEW: all.filter(x => x.dir === UI.sigDir && x.age === 0).length };
  if (JSON.stringify(SIGCOUNT[k]) !== before && render.sub !== false) renderSub();
  $("#tbNew").textContent = all.filter(x => x.age === 0 && x.strength !== "WEAK").length || "";
  const q = query();
  ITEMS = all.filter(x => x.dir === UI.sigDir && (!q || x.row.s.toUpperCase().includes(q)) &&
    (!UI.fNew || x.age === 0) && (!UI.fStrong || x.strength !== "WEAK") && (!UI.fTrend || x.rk.trend === "with"));
  const nNew = ITEMS.filter(x => x.age === 0).length, nStrong = ITEMS.filter(x => x.strength !== "WEAK").length;
  const nAgainst = ITEMS.filter(x => x.rk.trend === "against").length;
  const ds = DS[k];
  await loadPerf(UI.market); await loadCal();
  let h = calBanner(UI.market) + regimeHTML(UI.market, UI.sigDir);
  h += `<div class="note">${TF_LABEL[tf]} · ${UI.sigDir === "BULL" ? "Oversold listesinden yükseliş" : "Overbought listesinden düşüş"} kırılımları · <b>${ITEMS.length}</b> sinyal, <b>${nNew}</b> yeni, <b>${nStrong}</b> güçlü${nAgainst ? `, <b>${nAgainst}</b> trend tersine` : ""}${ds && ds.bar_date ? ` · son bar ${esc(ds.bar_date)}${ds.live && tf === "4h" ? " (canlı)" : ""}` : ""}</div>`;
  const mix = sectorMix(ITEMS.map(x => x.row.s), ds);
  if (mix.top && mix.known >= 5 && mix.top.share >= 0.4)
    h += `<div class="warnbox">⚠ Bu sinyallerin <b>%${Math.round(mix.top.share * 100)}</b> kadarı (${mix.top.n}/${mix.known}) <b>${esc(mix.top.name)}</b> sektöründe. Aynı sektördeki hisseler genelde birlikte hareket eder; hepsine birden girmek riski bölmez.</div>`;
  if (!ITEMS.length) h += `<div class="empty">Bu listede sinyal yok.${UI.fTrend ? " “Trend yönünde” filtresini kapatmayı dene." : ""}</div>`;
  ITEMS = secSort(ITEMS, ds, UI.market);
  h += cardsHTML(sigCard);
  if (ITEMS.length > shown) h += `<button class="more" id="btnMore">${ITEMS.length - shown} sinyal daha göster</button>`;
  const tn = trendName(tf, ds);
  h += `<div class="note">${describeRule()} Puan (0–100): RSI teyidi, tetikleyici sayısı, WT kesişimi, ${(META && META.wt && META.wt.os_level2) || -53}/${(META && META.wt && META.wt.ob_level2) || 53} derinliği ve sinyalin tazeliğinden hesaplanır.${riskRuleTxt(tn)}</div>`;
  $("#main").innerHTML = h;
}
function riskRuleTxt(tn) {
  const RK = CFG.risk, t = [];
  if (RK.trend === "penalize") t.push(`fiyat ${tn} ortalamanın ters tarafındaysa −15`);
  if (RK.earn === "penalize" && +RK.earnDays > 0) t.push(`${RK.earnDays} gün içinde bilanço varsa −10`);
  if (RK.regime) t.push("piyasa durumu sinyalin tersineyse −10");
  const hid = [RK.trend === "hide" ? "trend tersine olanlar" : "", RK.earn === "hide" && +RK.earnDays > 0 ? "bilançosu yakın olanlar" : ""].filter(Boolean);
  return (t.length ? ` Risk düzeltmesi: ${t.join(", ")}.` : "") + (hid.length ? ` Gizlenen: ${hid.join(", ")}.` : "") +
    ` Stop = kapanış ${"∓"} ${String(RK.atrMult).replace(".", ",")}×ATR.`;
}
function riskTags(rk, dir, tf, ds) {
  const tags = [], tn = trendName(tf, ds);
  if (rk.trend === "against") tags.push(`<span class="tag warn" title="Fiyat ${tn} ortalamanın ${dir === "BULL" ? "altında" : "üstünde"}">${tn} ${dir === "BULL" ? "altında" : "üstünde"} ${pct(rk.dist, 0)}</span>`);
  else if (rk.trend === "with") tags.push(`<span class="tag ok" title="Fiyat ${tn} ortalamanın ${dir === "BULL" ? "üstünde" : "altında"}">${tn} ${dir === "BULL" ? "üstünde" : "altında"}</span>`);
  if (rk.earnSoon) tags.push(`<span class="tag warn">Bilanço ${rk.ed === 0 ? "bugün" : rk.ed === 1 ? "yarın" : `${rk.ed} gün`}</span>`);
  if (rk.sec) tags.push(`<span class="tag sector">${esc(rk.sec)}</span>`);
  return tags;
}
function riskLine(rk) {
  const p = [];
  const sl = rk && rk.cx && rk.cx.sl;
  if (rk.stop) p.push(`Stop <b>${fmtPx(rk.stop.px)}</b> (${pct(rk.stop.pct)})`);
  if (rk.hi != null && rk.hi < -0.5) p.push(`52h zirveden <b>${pct(rk.hi, 0)}</b>`);
  if (sl && sl.ref && sl.ref[3] != null) p.push(`3A sektörüne göre <b class="${mvCls(sl.ref[3])}">${pct(sl.ref[3])}</b>`);
  return p.length ? `<div class="meta">${p.join(" · ")}</div>` : "";
}
function sigCard(x, i) {
  const r = x.row, d = x.dir === "BULL";
  const tags = [];
  if (x.age === 0) tags.push(`<span class="tag new">YENİ</span>`);
  tags.push(`<span class="tag ${d ? "bull" : "bear"}">${d ? "▲" : "▼"} ${x.strength === "WEAK" ? "Zayıf" : "Güçlü"}</span>`);
  if (x.live && x.tf === "4h") tags.push(`<span class="tag live" title="Son 4 saatlik bar henüz kapanmadı">canlı</span>`);
  const rsiOk = x.trig.includes("RSI") ? " · RSI ✓" : "";
  const ds = DS[`${x.m}_${x.tf}`], rt = riskTags(x.rk, x.dir, x.tf, ds);
  const nt = newsTag(x.m, r.s);
  if (nt) rt.unshift(nt);
  return `<button class="card ${d ? "bull" : "bear"}" data-i="${i}">
    <div class="l1"><div class="ttl"><span class="sym">${esc(symOf(r.s))}</span><span class="ex">${esc(exOf(r.tv))}</span></div><div class="px">${fmtPx(r.c)}</div></div>
    <div class="l2">${tags.join("")}${scoreHTML(x.score)}</div>
    ${rt.length ? `<div class="l2">${rt.join("")}</div>` : ""}
    <div class="meta"><b>${esc(trigTxt(x.trig))}</b>${rsiOk} · ${r.zl} · ${agoTxt(x.age)} · WT1 ${r.w1.toFixed(1)}${x.why.length ? ` · <span class="pen">${esc(x.why.join(", "))}</span>` : ""}</div>
    ${riskLine(x.rk)}
  </button>`;
}

// ------------------------------------------------------------ WT LİSTELERİ
// ------------------------------------------------------------ STRATEJİ SİNYALLERİ (sunucuda hesaplanır, günlük)
function cons(G, pre, H) {
  const a = G[`${pre}_h1`] && G[`${pre}_h1`].h[H], b = G[`${pre}_h2`] && G[`${pre}_h2`].h[H];
  if (!a || !b || a.n < 20 || b.n < 20 || a.exc == null || b.exc == null) return { ok: null, a, b };
  return { ok: a.exc > 0 && b.exc > 0, bad: a.exc < 0 && b.exc < 0, a, b };
}
function stratSummary(m, k) {
  const P = PERF[m], T = P && P.tf && P.tf.daily, S = T && T.strats && T.strats[k];
  if (!S) return "";
  const G = S.groups, line = (g, lbl, pre) => {
    const x = G[g] && G[g].h["20"]; if (!x || x.n < 30) return "";
    const c = cons(G, pre, "20");
    return `<li>${lbl}: <b>%${Math.round(x.win)}</b> isabet, rastgele alıma göre fark <b>${pct(x.exc)}</b>${c.ok === true ? " · iki yarıda da pozitif ✓" : c.ok === false ? " · iki yarıda tutarlı değil ✗" : ""} <span class="mut">(${x.n})</span></li>`;
  };
  const li = [line("mkt_up", "Endeks 200G üstündeyken", "up"), line("mkt_dn", "Endeks 200G altındayken", "dn")].filter(Boolean);
  return li.length ? `<div class="sec"><h2>Geçmiş test · 20 bar sonra</h2><ul class="ins">${li.join("")}</ul></div>` : "";
}
async function renderStrat() {
  const m = UI.market, k = UI.strat;
  if (!tfsOf(m).includes("daily")) { $("#main").innerHTML = `<div class="empty">Bu piyasa için günlük veri yok.</div>`; ITEMS = []; return; }
  await loadDS(m, "daily"); await loadPerf(m);
  const ds = DS[`${m}_daily`], rows = ds && ds.strats && ds.strats[k];
  if (render.sub !== false) renderSub();
  if (!rows) { ITEMS = []; $("#main").innerHTML = `<div class="empty">Bu strateji için henüz veri yok. Yeni sürümle bir tam tarama çalışınca görünecek.</div>`; return; }
  const q = query();
  ITEMS = rows.filter(r => !q || r.s.toUpperCase().includes(q)).map(r => {
    const row = { s: r.s, tv: r.tv, c: r.c };
    return { m, tf: "daily", row, dir: "BULL", strat: k, age: r.age, det: r.det || {}, rk: riskOf(ds, row, "BULL", m), why: [] };
  });
  const M = STRAT_META[k];
  await loadCal();
  let h = calBanner(m) + regimeHTML(m, "BULL", k);
  h += `<div class="note"><b>${esc(M.name)}</b> · ${esc(M.desc)} · <b>${ITEMS.length}</b> sembol${ds.bar_date ? ` · son bar ${esc(ds.bar_date)}` : ""}</div>`;
  h += stratSummary(m, k);
  const mix = sectorMix(ITEMS.map(x => x.row.s), ds);
  if (mix.top && mix.known >= 5 && mix.top.share >= 0.4)
    h += `<div class="warnbox">⚠ Bu listenin <b>%${Math.round(mix.top.share * 100)}</b> kadarı (${mix.top.n}/${mix.known}) <b>${esc(mix.top.name)}</b> sektöründe. Aynı sektördeki hisseler genelde birlikte hareket eder.</div>`;
  if (!ITEMS.length) h += `<div class="empty">Bugün bu stratejiye uyan sembol yok.</div>`;
  ITEMS = secSort(ITEMS, ds, m);
  h += cardsHTML(stratCard);
  h += `<div class="note">Bu liste sunucudaki varsayılan kurallarla (config.yaml) her akşam taramasında hesaplanır; cihazdaki kırılım ayarları etkilemez. Geçmiş sonuçlar Performans sekmesinde. Yatırım tavsiyesi değildir.</div>`;
  $("#main").innerHTML = h;
}
function stratCard(x, i) {
  const r = x.row, d = x.det, ds = DS[`${x.m}_daily`];
  const tags = [];
  if (x.strat !== "rs" && x.age === 0) tags.push(`<span class="tag new">YENİ</span>`);
  if (x.strat === "breakout" && d.vr != null) tags.push(`<span class="tag bull">Hacim ${String(d.vr.toFixed(1)).replace(".", ",")}x</span>`);
  if (x.strat === "trend_wt") {
    if (d.w1 != null) tags.push(`<span class="tag bull">WT1 ${Math.round(d.w1)}</span>`);
    if (d.d50 != null) tags.push(`<span class="tag sector">50G'ye ${pct(d.d50)}</span>`);
  }
  if (x.strat === "regime") {
    const T3 = { 1: ["Yükselen · EMA20 desteğinden alım", "bull"], 2: ["Düşen · açığa satış (short)", "bear"], 3: ["Yatay · alt Bollinger'den alım", "sector"] }[d.tip] || ["–", "sector"];
    tags.push(`<span class="tag ${T3[1]}">${T3[0]}</span>`);
    if (d.rsi != null) tags.push(`<span class="tag sector">RSI ${Math.round(d.rsi)}</span>`);
    if (d.adx != null) tags.push(`<span class="tag sector">ADX ${Math.round(d.adx)}</span>`);
    if (d.stp != null && d.tgt != null) tags.push(`<span class="tag sector">stop ~${fmtPx(d.stp)} · hedef ~${fmtPx(d.tgt)}</span>`);
  }
  if (x.strat === "rs") {
    if (d.m != null) tags.push(`<span class="tag bull">6 ay ${pct(d.m, 0)}</span>`);
    if (d.rk != null) tags.push(`<span class="tag sector">en güçlü %${Math.max(1, Math.round(100 - d.rk))}</span>`);
  }
  const rt = riskTags(x.rk, "BULL", "daily", ds), nt = newsTag(x.m, r.s);
  if (nt) rt.unshift(nt);
  return `<button class="card bull" data-i="${i}">
    <div class="l1"><div class="ttl"><span class="sym">${esc(symOf(r.s))}</span><span class="ex">${esc(exOf(r.tv))}</span></div><div class="px">${fmtPx(r.c)}</div></div>
    <div class="l2">${tags.join("")}</div>
    ${rt.length ? `<div class="l2">${rt.join("")}</div>` : ""}
    <div class="meta">${x.strat === "rs" ? "Şu an en güçlü dilimde" : `Sinyal ${agoTxt(x.age)}`}</div>
    ${riskLine(x.rk)}
  </button>`;
}

async function renderLists() {
  const ds = await loadDS(UI.market, UI.listTf);
  if (render.sub !== false) renderSub();   // sayılar için
  if (!ds) { $("#main").innerHTML = `<div class="empty">Bu zaman dilimi için henüz veri yok.</div>`; ITEMS = []; return; }
  signalsFor(UI.market, UI.listTf);   // _wtx değerleri
  const q = query(), deepLvl = UI.listSide === "oversold" ? "OS2" : "OB2";
  ITEMS = ds.lists[UI.listSide].filter(r => (!q || r.s.toUpperCase().includes(q)) &&
      (UI.listStatus === "all" || r.st === UI.listStatus) && (!UI.deep || r.zl === deepLvl) &&
      (!UI.wtxOnly || (r._wtx != null && r._wtx < +CFG.wtx.lookback)))
    .slice().sort((a, b) => (a._wtx ?? 99) - (b._wtx ?? 99) || (a.st === b.st ? 0 : a.st === "active" ? -1 : 1) || Math.abs(b.w1) - Math.abs(a.w1))
    .map(r => ({ m: UI.market, tf: UI.listTf, row: r, side: UI.listSide }));
  ITEMS = secSort(ITEMS, ds, UI.market);
  let h = ITEMS.length ? "" : `<div class="empty">Listede sembol yok.</div>`;
  h += cardsHTML(listCard);
  if (ITEMS.length > shown) h += `<button class="more" id="btnMore">${ITEMS.length - shown} sembol daha göster</button>`;
  $("#main").innerHTML = h;
}
function listCard(x, i) {
  const r = x.row, os = x.side === "oversold";
  const tags = [`<span class="tag ${/2$/.test(r.zl) ? "deep" : ""}">${r.zl}</span>`,
    `<span class="tag">${r.st === "active" ? `bölgede · ${r.biz} bar` : `çıktı · ${r.bse} bar önce`}</span>`];
  if (r._wtx != null && r._wtx <= 10) tags.push(`<span class="tag ${r._wtx < +CFG.wtx.lookback ? "wtx" : ""}">WT✕ ${agoTxt(r._wtx)}</span>`);
  return `<button class="card ${os ? "bull" : "bear"}" data-i="${i}">
    <div class="l1"><div class="ttl"><span class="sym">${esc(symOf(r.s))}</span><span class="ex">${esc(exOf(r.tv))}</span></div><div class="px">${fmtPx(r.c)}</div></div>
    <div class="l2">${tags.join("")}</div>
    <div class="meta">WT1 <b>${r.w1.toFixed(1)}</b> · en uç <b>${r.pk.toFixed(1)}</b> · bölgeye giriş ${esc(r.fs)}</div>
  </button>`;
}

// ------------------------------------------------------------ İZLEME
const WATCH = { saved: null, edit: null };
function watchList() {
  const m = UI.market;
  if (!WATCH.saved) WATCH.saved = clone((META && META.watch) || {});
  if (!WATCH.edit) WATCH.edit = Object.assign(clone(WATCH.saved), store.get("wt_watch_edit", {}));
  return WATCH.edit[m] || [];
}
const watchDirty = () => JSON.stringify((WATCH.edit || {})[UI.market] || []) !== JSON.stringify((WATCH.saved || {})[UI.market] || []);
async function renderWatch() {
  const syms = watchList();
  const ds = await loadDS(UI.market, UI.watchTf);
  const wt = (ds && ds.wt) || (META && META.wt) || {};
  const rows = ds ? ds.lists.watch || [] : [];
  const missing = new Set(ds ? ds.watch_missing || [] : []);
  ITEMS = [];
  const cards = [];
  for (const s of syms) {
    const key = s.replace(".", "-");
    const row = rows.find(r => r.s === key || r.s === s || r.s.split("/")[0] === s);
    if (!row) {
      cards.push(`<div class="card"><div class="l1"><div class="ttl"><span class="sym">${esc(s)}</span></div></div>
        <div class="meta">${missing.has(s) ? "Veri bulunamadı. Sembolü kontrol et (US: AAPL, BIST: THYAO, kripto: BTC)." : "Veri bekleniyor. Listeyi kaydedip taramayı başlat."}</div></div>`);
      continue;
    }
    const b = ds.bars[row.s];
    const R = analyze(b, CFG, wt), L = R.L, w1 = R.wt.wt1[L - 1];
    // bölge durumu
    let zone = "Nötr bölgede", zc = "";
    const run = (cond) => { let n = 0; while (n < L && cond(R.wt.wt1[L - 1 - n])) n++; return n; };
    if (w1 <= wt.os_level1) { zone = `Oversold bölgesinde · ${run(v => v <= wt.os_level1)} bar${w1 <= wt.os_level2 ? " · derin" : ""}`; zc = "bull"; }
    else if (w1 >= wt.ob_level1) { zone = `Overbought bölgesinde · ${run(v => v >= wt.ob_level1)} bar${w1 >= wt.ob_level2 ? " · derin" : ""}`; zc = "bear"; }
    else {
      let j = L - 1; while (j >= 0 && R.wt.wt1[j] > wt.os_level1 && R.wt.wt1[j] < wt.ob_level1) j--;
      if (j >= 0 && L - 1 - j <= 10) zone = `${R.wt.wt1[j] <= wt.os_level1 ? "Oversold" : "Overbought"}'dan çıktı · ${L - 1 - j} bar önce`;
    }
    // son 10 bardaki en yakın sinyal (bölge şartı olmadan)
    let last = null;
    for (let i = L - 1; i >= Math.max(30, L - 10) && !last; i--)
      for (const dir of ["BULL", "BEAR"]) { const sg = R.signalAt(i, dir); if (sg && !(R.signalAt(i - 1, dir))) { last = { ...sg, dir, ago: L - 1 - i }; break; } }
    const wx = Math.min(R.wtxAgo("BULL") ?? 99, R.wtxAgo("BEAR") ?? 99);
    const pos = Math.max(0, Math.min(100, (w1 + 100) / 2));
    const idx = ITEMS.push({ m: UI.market, tf: UI.watchTf, row: Object.assign({ zl: "", st: "", w1 }, row), side: w1 < 0 ? "oversold" : "overbought" }) - 1;
    const sigLine = last ? `<span class="tag ${last.dir === "BULL" ? "bull" : "bear"}">${last.dir === "BULL" ? "▲" : "▼"} ${last.strength === "WEAK" ? "Zayıf" : "Güçlü"}</span>
        <span class="meta"><b>${esc(trigTxt(last.trig))}</b>${last.trig.includes("RSI") ? " · RSI ✓" : ""} · ${agoTxt(last.ago)}</span>`
      : `<span class="meta">Son 10 barda kırılım yok</span>`;
    const wt_tags = watchTags(ds, row, UI.watchTf);
    cards.push(`<button class="card ${zc}" data-i="${idx}">
      <div class="l1"><div class="ttl"><span class="sym">${esc(symOf(row.s))}</span><span class="ex">${esc(exOf(row.tv))}</span></div><div class="px">${fmtPx(row.c)}</div></div>
      ${wt_tags.tags.length ? `<div class="l2">${wt_tags.tags.join("")}</div>` : ""}${wt_tags.line}
      <div class="gauge" title="WT1 ${w1.toFixed(1)}" style="background:linear-gradient(90deg, rgba(38,176,122,.45) 0 ${(wt.os_level1 + 100) / 2}%, var(--raise) ${(wt.os_level1 + 100) / 2}% ${(wt.ob_level1 + 100) / 2}%, rgba(236,91,86,.45) ${(wt.ob_level1 + 100) / 2}% 100%)"><i style="left:${pos}%"></i></div>
      <div class="meta">WT1 <b>${w1.toFixed(1)}</b> · ${zone}${wx <= 10 ? ` · WT✕ ${agoTxt(wx)}` : ""}</div>
      <div class="l2">${sigLine}</div></button>`);
  }
  const dirty = watchDirty();
  const editor = `<div class="wedit">
    <div class="add"><input id="wAdd" placeholder="${UI.market === "us" ? "AAPL" : UI.market === "bist" ? "THYAO" : "BTC"}" autocomplete="off" autocapitalize="characters" enterkeyhint="done">
      <button class="btn sm" id="btnWAdd">Ekle</button></div>
    <div class="wchips">${syms.map(s => `<span class="wchip ${(WATCH.saved[UI.market] || []).includes(s) ? "" : "pending"}">${esc(s)}<button data-del="${esc(s)}" aria-label="${esc(s)} sil">×</button></span>`).join("") || `<span class="meta">Liste boş. Takip etmek istediğin sembolleri ekle.</span>`}</div>
    ${dirty ? `<button class="btn primary" id="btnWSave" ${window.DEMO ? "disabled" : ""}>Kaydet ve ${UI.market.toUpperCase()} taramasını başlat</button><div class="status" id="wStatus">Kaydedince sunucu bu sembolleri her taramada indirir (10–20 dk).</div>` : ""}
  </div>`;
  const mix = sectorMix(rows.filter(r => syms.some(s => r.s === s.replace(".", "-") || r.s === s || r.s.split("/")[0] === s)).map(r => r.s), ds);
  let mixH = "";
  if (mix.known >= 2 && UI.market !== "crypto") {
    const col = ["#e8b04a", "#6aa6f8", "#26b07a", "#c79bf2", "#ec5b56", "#8793a3"];
    mixH = `<div class="mix"><div class="mixhd">Sektör dağılımı · ${mix.known} hisse</div>
      <div class="mixbar">${mix.arr.map(([n, c], i) => `<i style="flex:${c};background:${col[Math.min(i, col.length - 1)]}" title="${esc(n)} ${c}"></i>`).join("")}</div>
      <div class="mixlg">${mix.arr.map(([n, c], i) => `<span><i class="sw" style="background:${col[Math.min(i, col.length - 1)]}"></i>${esc(n)} <b>${c}</b></span>`).join("")}</div>
      ${mix.top.share >= 0.4 && mix.known >= 4 ? `<div class="warnbox">⚠ Listenin <b>%${Math.round(mix.top.share * 100)}</b> kadarı <b>${esc(mix.top.name)}</b> sektöründe. Bu hisseler aynı haberlerle birlikte yükselip düşer; çok sayıda hisse tutmak bu durumda riski bölmez.</div>` : ""}
    </div>`;
  }
  const trendSum = (() => {
    const t = rows.filter(r => syms.some(s => r.s === s.replace(".", "-") || r.s === s || r.s.split("/")[0] === s)).map(r => (ctxOf(ds, r.s).t || [])[0]).filter(v => v != null);
    if (t.length < 2) return "";
    const below = t.filter(v => v === 0).length;
    return `<div class="note">Listendeki ${t.length} sembolden <b>${below}</b> tanesi ${trendName(UI.watchTf, ds)} ortalamanın altında.</div>`;
  })();
  $("#main").innerHTML = editor + newsSection(UI.market) + divHTML(ds, rows.filter(r => syms.some(s => r.s === s.replace(".", "-") || r.s === s || r.s.split("/")[0] === s)).map(r => r.s)) + mixH + trendSum + cards.join("") +
    `<div class="note">İzleme listesindeki semboller WT bölgesinde olmasa da taranır. Kırılımlar seçtiğin göstergelere göre, bölge şartı olmadan gösterilir.</div>`;
}

// ------------------------------------------------------------ PERFORMANS (geçmiş test, sunucuda hesaplanır)
const PERF = {};
const perfTfs = m => (META && META.markets && META.markets[m] && META.markets[m].perf && META.markets[m].perf.tfs) || [];
async function loadPerf(m) {
  if (m in PERF) return PERF[m];
  try { PERF[m] = await getJSON(`data/perf_${m}.json`); } catch { PERF[m] = null; }
  return PERF[m];
}
function compareTable(T, H) {
  // bütün stratejiler (günlük, yükseliş): endeks 200G üstünde / altında fark + iki yarı tutarlılığı
  const rows = [["wt", T.BULL]].concat(SHARED().filter(k => k !== "wt" && T.strats && T.strats[k]).map(k => [k, T.strats[k]]));
  if (rows.length < 2) return "";
  const cellOf = (G, g, pre) => {
    const x = G[g] && G[g].h[H];
    if (!x || x.n < 30 || x.exc == null) return `<td class="num mut">${x ? `az (${x.n})` : "–"}</td>`;
    const c = cons(G, pre, H);
    const mk = c.ok === true ? `<span class="pos">✓</span>` : c.ok === false ? `<span class="neg">✗</span>` : `<span class="mut">?</span>`;
    return `<td class="num"><b class="${x.exc > 0 ? "pos" : x.exc < 0 ? "neg" : ""}">${pct(x.exc)}</b> ${mk}<br><span class="mut">%${Math.round(x.win)} · ${x.n}</span></td>`;
  };
  return `<div class="sec"><h2>Strateji karşılaştırması · ${H} bar</h2>
    <div class="pwrap"><div class="ptable"><table class="cmp"><thead><tr><th>Endeks →</th><th>200G üstü</th><th>200G altı</th></tr></thead><tbody>
    ${rows.map(([k, D]) => `<tr data-strat="${k}" class="${UI.perfStrat === k ? "tot" : ""}"><th>${esc(STRAT_META[k].short)}</th>${cellOf(D.groups, "mkt_up", "up")}${cellOf(D.groups, "mkt_dn", "dn")}</tr>`).join("")}
    </tbody></table></div></div>
    <div class="nt">Hücre: rastgele alıma göre ortalama <b>fark</b>, altında isabet ve sinyal sayısı. <span class="pos">✓</span> = o piyasa durumunda dönemin iki yarısında da fark pozitif; <span class="neg">✗</span> = en az bir yarıda değil; ? = yarılarda yeterli örnek yok. Satıra dokununca ayrıntısı açılır.</div></div>`;
}
// ------------------------------------------------------------ REJİM SEKMESİ (regime.py)
const RG_TXT = { "1": ["Yükselen", "bull", "ADX > 25, fiyat > EMA50, EMA20 > EMA50"], "-1": ["Düşen", "bear", "ADX > 25, fiyat < EMA50, EMA20 < EMA50"],
  "0": ["Yatay", "sector", "ADX ≤ 25"], "9": ["Geçiş", "mut", "ADX > 25 ama fiyat ve EMA'lar aynı yönü göstermiyor; işlem yok"] };
function rgBreakdown(now, m) {
  const n = Object.keys(now).length; if (!n) return "";
  const cnt = v => Object.values(now).filter(x => x[0] === v).length;
  const parts = [1, -1, 0, 9].map(v => [v, cnt(v)]);
  const col = { "1": "var(--bull)", "0": "#9aa4b2", "-1": "var(--bear)", "9": "#55606e" };
  const who = m === "crypto" ? "kripto" : "hisse";
  return `<div class="sec"><h2>Bugün ${n} ${who} nerede</h2><div class="rgbar">${parts.map(([v, c]) => c ? `<i style="width:${(c / n * 100).toFixed(1)}%;background:${col[v]}"></i>` : "").join("")}</div>
    <div class="rglg">${parts.map(([v, c]) => `<button data-k="rgState" data-v="${v}" data-rgl="1"><i style="background:${col[v]}"></i>${RG_TXT[v][0]} <b>%${Math.round(c / n * 100)}</b> <span class="mut">${c}</span></button>`).join("")}</div>
    <div class="nt">Her ${who} kendi günlük grafiğine göre (ADX 14, EMA 20/50) sınıflanır. Yükselen: ${RG_TXT["1"][2]}. Düşen: ${RG_TXT["-1"][2]}. Yatay: ${RG_TXT["0"][2]}. Geçiş: ${RG_TXT["9"][2]}.</div></div>`;
}
function rgRow(x, i) {
  const [st, days, dl, since, ad] = x.rg, [lbl, cls] = RG_TXT[String(st)] || ["–", "mut"];
  return `<button class="card rgcard" data-i="${i}"><div class="prow"><b>${esc(symOf(x.row.s))}</b><span class="tag ${cls}">${lbl}</span><span class="mut" title="Kaç işlem günüdür bu durumda">${days} gündür</span><span class="res num"><span title="Bu durum başladığından beri fiyat değişimi" class="${mvCls(since)}">o günden beri ${pct(since, 0)}</span><span class="mut" title="EMA50'ye uzaklık">EMA50 ${pct(dl, 0)}</span><span class="mut">ADX ${ad == null ? "–" : Math.round(ad)}</span></span></div></button>`;
}
function rgTest(m, T) {
  const S = T && T.sim, X = S && S.strats && S.strats.regime;
  let h = "";
  if (X) {
    const td = p => p ? `<td class="num"><b class="${mvCls(p.cagr)}">${pct(p.cagr)}</b></td><td class="num ${p.dd < 0 ? "neg" : ""}">${pct(p.dd, 0)}</td><td class="num">%${Math.round(p.exp ?? 100)}</td>` : `<td class="num mut" colspan="3">–</td>`;
    const bn = esc(S.bench), yrs = String(yrsOf(S).toFixed(1)).replace(".", ",");
    h += `<div class="note"><b>İşlem testi</b> · ${esc(fmtDay(S.start))} ${S.start.slice(0, 4)} – ${esc(fmtDay(S.end))} ${S.end.slice(0, 4)} (${yrs} yıl) · ${T.symbols} sembol</div>`;
    h += `<div class="sec"><h2>Portföy · en fazla ${S.rules.slots} hisse</h2><div class="pwrap"><div class="ptable"><table class="cmp sim"><thead><tr><th></th><th>Yıllık</th><th>Düşüş</th><th>Piyasada</th></tr></thead><tbody>
      ${S.base.bh ? `<tr class="rnd"><th>${bn} al-tut</th>${td(S.base.bh)}</tr>` : ""}${S.base.ma ? `<tr class="rnd"><th>${bn} · 200G kuralı</th>${td(S.base.ma)}</tr>` : ""}
      <tr class="tot"><th>Rejim (alım + açığa satış)</th>${td(X.pf.all)}</tr>${X.pf.long ? `<tr class="vrow"><th>↳ sadece alımlar (short yok)</th>${td(X.pf.long)}</tr>` : ""}${X.pf.up ? `<tr class="vrow"><th>↳ yalnız endeks 200G üstündeyken</th>${td(X.pf.up)}</tr>` : ""}</tbody></table></div></div>
      <div class="nt"><b>Yıllık</b>: yıllık bileşik getiri. <b>Düşüş</b>: zirveden en büyük düşüş. <b>Piyasada</b>: paranın ortalama ne kadarı hissedeydi.</div></div>`;
    h += `<div class="sec"><h2>100 birim nereye gitti</h2><div class="mxchart" id="simChart"></div>
      <div class="slegend"><span><i style="background:${SIM_COL.str}"></i>Rejim</span>${X.pf.long ? `<span><i style="background:${SIM_COL.up}"></i>sadece alımlar</span>` : ""}<span><i style="background:${SIM_COL.bh}"></i>${bn} al-tut</span>${S.base.ma ? `<span><i style="background:${SIM_COL.ma}"></i>${bn} 200G kuralı</span>` : ""}</div>
      ${simInsights(S, "regime")}</div>`;
    const G = X.groups, TT = [["t1", "Yükselen · EMA20 alımı"], ["t3", "Yatay · Bollinger alımı"], ["t2", "Düşen · açığa satış"]].filter(([g]) => G[g] && G[g].n);
    if (TT.length) h += `<div class="sec"><h2>Kural bazında işlemler</h2><div class="pwrap"><div class="ptable"><table class="cmp sim"><thead><tr><th></th><th>İşlem</th><th>Kazanan</th><th>Ortalama</th></tr></thead><tbody>${TT.map(([g, l]) => {
      const x = G[g]; return `<tr><th>${l}</th><td class="num">${x.n}</td><td class="num">%${Math.round(x.win)}</td><td class="num"><b class="${mvCls(x.avg)}">${pct(x.avg)}</b></td></tr>`; }).join("")}</tbody></table></div></div>
      <div class="nt">Ortalama: işlem başına net getiri (maliyet düşülmüş). Açığa satışta fiyat düştükçe kazanılır.</div></div>`;
    h += simYears(S, "regime");
    const rec = X.recent || [];
    if (rec.length) h += `<div class="sec"><h2>Son işlemler</h2>${rec.map(t =>
      `<div class="prow"><span class="num mut">${esc(fmtDay(t.ed))}${t.why === "o" ? "" : ` → ${esc(fmtDay(t.xd))}`}</span><b>${esc(symOf(t.s))}</b>${t.sd === -1 ? `<span class="tag bear">short</span>` : ""}<span class="tag ${t.why === "o" ? "new" : t.why === "s" ? "warn" : "sector"}">${SIM_WHY[t.why]}</span><span class="res num"><span class="mut">${t.hb}g</span><span class="${t.r > 0 ? "pos" : "neg"}">${pct(t.r)}</span></span></div>`).join("")}</div>`;
  } else h += `<div class="empty">İşlem testi için yeni sürümle bir tam tarama gerekiyor.</div>`;
  h += stratSummary(m, "regime");
  return h;
}
async function renderRegime() {
  const m = UI.market;
  if (!tfsOf(m).includes("daily")) { ITEMS = []; $("#main").innerHTML = `<div class="empty">Bu piyasa için günlük veri yok.</div>`; return; }
  await loadDS(m, "daily"); const P = await loadPerf(m); await loadCal();
  if (render.sub !== false) renderSub();
  const ds = DS[`${m}_daily`], T = P && P.tf && P.tf.daily, now = T && T.rgnow;
  if (!now) { ITEMS = []; $("#main").innerHTML = `<div class="empty">Rejim verisi için yeni sürümle bir tam tarama gerekiyor.</div>`; return; }
  const M = STRAT_META.regime, q = query();
  let h = calBanner(m) + regimeHTML(m, "BULL", "regime") + rgBreakdown(now, m);
  if (UI.rgView === "test") {
    ITEMS = [];
    $("#main").innerHTML = h + rgTest(m, T) + `<div class="note"><b>Kurallar:</b> ${esc(M.desc)} Yatırım tavsiyesi değildir.</div>`;
    drawSim("regime");
    return;
  }
  if (UI.rgView === "list") {
    const st = +UI.rgState, al = (ds && ds.all) || {};
    // arama varsa durumdan bağımsız: bütün semboller içinde (sembol adı ya da TradingView adı)
    const hit = s => { const tv = (al[s] && al[s][0]) || ""; return symOf(s).toUpperCase().includes(q) || tv.toUpperCase().includes(q); };
    const order = { "1": 0, "0": 1, "9": 2, "-1": 3 };
    ITEMS = Object.entries(now).filter(([s, v]) => q ? hit(s) : v[0] === st)
      .sort((a, b) => q ? (symOf(a[0]).toUpperCase().startsWith(q) ? 0 : 1) - (symOf(b[0]).toUpperCase().startsWith(q) ? 0 : 1) || order[a[1][0]] - order[b[1][0]] || a[0].localeCompare(b[0]) : a[1][1] - b[1][1])
      .map(([s, v]) => ({ m, tf: "daily", row: { s, tv: (al[s] && al[s][0]) || s }, rg: v, rgChart: true }));
    if (!q) ITEMS = secSort(ITEMS, ds, m);
    else ITEMS.forEach(x => { delete x._sec; });
    if (q) {
      const by = v => ITEMS.filter(x => x.rg[0] === v).length;
      h += `<div class="note"><b>Arama: “${esc(q)}”</b> · ${ITEMS.length} sonuç, bütün durumlarda${ITEMS.length ? ` · yükselen ${by(1)}, düşen ${by(-1)}, yatay ${by(0)}, geçiş ${by(9)}` : ""}. Satıra dokununca grafik açılır.</div>`;
      if (!ITEMS.length) h += `<div class="empty">“${esc(q)}” ile eşleşen sembol yok.</div>`;
    } else {
      h += `<div class="note"><b>${RG_TXT[String(st)][0]}</b> · ${ITEMS.length} sembol · bu duruma en yeni girenler önce · satıra dokununca grafik açılır</div>`;
      if (!ITEMS.length) h += `<div class="empty">Bu durumda sembol yok.</div>`;
    }
    const keep = UI.bySec; if (q) UI.bySec = false;
    const body = cardsHTML(rgRow); UI.bySec = keep;
    h += `<div class="sec rgl">${body}</div>`;
    if (ITEMS.length > shown) h += `<button class="more" id="btnMore">${ITEMS.length - shown} sembol daha göster</button>`;
    $("#main").innerHTML = h;
    return;
  }
  const rows = (ds && ds.strats && ds.strats.regime) || [];
  ITEMS = rows.filter(r => !q || r.s.toUpperCase().includes(q)).map(r => {
    const row = { s: r.s, tv: r.tv, c: r.c };
    const dir = r.det && r.det.tip === 2 ? "BEAR" : "BULL";
    return { m, tf: "daily", row, dir, strat: "regime", age: r.age, det: r.det || {}, rk: riskOf(ds, row, dir, m), why: [], rgChart: true };
  });
  ITEMS = secSort(ITEMS, ds, m);
  const nt = v => ITEMS.filter(x => x.det.tip === v).length;
  h += `<div class="note"><b>Bugünkü sinyaller</b> · son 3 işlem günü · ${ITEMS.length} sembol: ${nt(1)} yükselende EMA20 alımı, ${nt(3)} yatayda Bollinger alımı, ${nt(2)} düşende açığa satış${ds.bar_date ? ` · son bar ${esc(ds.bar_date)}` : ""}</div>`;
  h += stratSummary(m, "regime");
  if (!ITEMS.length) h += `<div class="empty">Bugün kurala uyan sembol yok.</div>`;
  h += cardsHTML(stratCard);
  if (ITEMS.length > shown) h += `<button class="more" id="btnMore">${ITEMS.length - shown} sinyal daha göster</button>`;
  h += `<div class="note"><b>Kurallar:</b> ${esc(M.desc)} Yatırım tavsiyesi değildir.</div>`;
  $("#main").innerHTML = h;
}

// ------------------------------------------------------------ İŞLEM TESTİ (sim.py)
let simChart = null;
const SIM_WHY = { s: "stop", t: "iz süren stop", g: "hedef", z: "süre doldu", k: "kural", o: "açık" };
const SIM_COL = { str: "#e3b341", up: "#26b07a", bh: "#9aa4b2", ma: "#5b8def" };
const yrsOf = S => ((Date.parse(S.end) - Date.parse(S.start)) / 3.15576e10);
function simCons(G, pre) {
  const a = G[`${pre}_h1`], b = G[`${pre}_h2`];
  if (!a || !b || a.n < 20 || b.n < 20 || a.xb == null || b.xb == null) return { ok: null, a, b };
  return { ok: a.xb > 0 && b.xb > 0, bad: a.xb < 0 && b.xb < 0, a, b };
}
function simPfTable(S, k) {
  const bn = esc(S.bench), td = p => p ? `<td class="num"><b class="${mvCls(p.cagr)}">${pct(p.cagr)}</b></td><td class="num ${p.dd < 0 ? "neg" : ""}">${pct(p.dd, 0)}</td><td class="num">%${Math.round(p.exp ?? 100)}</td>` : `<td class="num mut" colspan="3">–</td>`;
  let rows = "";
  if (S.base.bh) rows += `<tr class="rnd"><th>${bn} al-tut</th>${td(S.base.bh)}</tr>`;
  if (S.base.ma) rows += `<tr class="rnd"><th>${bn} · 200G kuralı</th>${td(S.base.ma)}</tr>`;
  for (const key of SHARED()) {
    const X = S.strats[key]; if (!X) continue;
    const on = key === k ? "tot" : "";
    rows += `<tr data-strat="${key}" class="${on}"><th>${esc(STRAT_META[key].short)}</th>${td(X.pf.all)}</tr>`;
    if (X.pf.up) rows += `<tr data-strat="${key}" class="${on} vrow"><th>↳ yalnız 200G üstünde giriş</th>${td(X.pf.up)}</tr>`;
  }
  return `<div class="pwrap"><div class="ptable"><table class="cmp sim"><thead><tr><th></th><th>Yıllık</th><th title="Zirveden en büyük düşüş">Düşüş</th><th title="Paranın ortalama ne kadarı hissedeydi">Piyasada</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
}
function simTradeTable(S) {
  // işlem başına, aynı süredeki endeks getirisine göre fark · endeks 200G üstü / altı
  const cell = (G, g, pre) => {
    const x = G[g];
    if (!x || x.n < 30 || x.xb == null) return `<td class="num mut">${x ? `az (${x.n})` : "–"}</td>`;
    const c = simCons(G, pre);
    const mk = c.ok === true ? `<span class="pos">✓</span>` : c.ok === false ? `<span class="neg">✗</span>` : `<span class="mut">?</span>`;
    return `<td class="num"><b class="${mvCls(x.xb)}">${pct(x.xb)}</b> ${mk}<br><span class="mut">%${Math.round(x.win)} · ${x.n}</span></td>`;
  };
  const rows = SHARED().filter(k => S.strats[k]).map(k => {
    const G = S.strats[k].groups;
    return `<tr data-strat="${k}" class="${UI.perfStrat === k ? "tot" : ""}"><th>${esc(STRAT_META[k].short)}</th>${cell(G, "up", "up")}${cell(G, "dn", "dn")}</tr>`;
  }).join("");
  return `<div class="sec"><h2>İşlem başına · endekse göre</h2><div class="pwrap"><div class="ptable"><table class="cmp"><thead><tr><th>Endeks →</th><th>200G üstü</th><th>200G altı</th></tr></thead><tbody>${rows}</tbody></table></div></div>
    <div class="nt">Hücre: her işlemin net getirisi eksi aynı günlerde ${esc(S.bench)}'nin getirisi (ortalama). Altında kazanan işlem oranı ve işlem sayısı. <span class="pos">✓</span> = dönemin iki yarısında da pozitif.</div></div>`;
}
function simYears(S, k) {
  const Y = S.yr; if (!Y || !Y.t || !Y[k]) return "";
  const last = Y.t.length - 1, up = Y[k + "_up"];
  const rows = Y.t.map((y, i) => {
    const star = i === 0 && !S.start.endsWith("-01-01") && !/^\d{4}-01-0[2-5]$/.test(S.start) ? "*" : i === last ? "*" : "";
    return `<tr><th>${y}${star}</th><td class="num ${mvCls(Y.bh && Y.bh[i])}">${Y.bh ? pct(Y.bh[i], 0) : "–"}</td><td class="num"><b class="${mvCls(Y[k][i])}">${pct(Y[k][i], 0)}</b></td>${up ? `<td class="num ${mvCls(up[i])}">${pct(up[i], 0)}</td>` : ""}</tr>`;
  }).join("");
  return `<div class="sec"><h2>Yıllara göre</h2><div class="pwrap"><div class="ptable"><table class="yr"><thead><tr><th>Yıl</th><th>${esc(S.bench)}</th><th>${esc(STRAT_META[k].short)}</th>${up ? "<th>200G üstü</th>" : ""}</tr></thead><tbody>${rows}</tbody></table></div></div>
    <div class="nt">* yılın tamamı değil (test ${esc(fmtDay(S.start))} ${S.start.slice(0, 4)}'te başlıyor, son yıl bugüne kadar).</div></div>`;
}
function simInsights(S, k) {
  const X = S.strats[k], G = X.groups, A = G.all, bh = S.base.bh, ma = S.base.ma, p = X.pf.all, pu = X.pf.up;
  const li = [], nm = esc(STRAT_META[k].short), bn = esc(S.bench);
  if (bh && p) {
    const better = (p.cagr ?? -1e9) > (bh.cagr ?? -1e9);
    li.push(`<b>Portföy:</b> ${nm} kurallarıyla, aynı anda en fazla ${S.rules.slots} hisse tutarak yıllık <b>${pct(p.cagr)}</b>, en kötü düşüş <b>${pct(p.dd, 0)}</b>. Aynı dönemde ${bn} al-tut yıllık ${pct(bh.cagr)}, en kötü düşüş ${pct(bh.dd, 0)}. ${better ? "Strateji endeksi geçti" : "Strateji endeksin gerisinde kaldı"}${Math.abs(p.dd) < Math.abs(bh.dd) - 3 ? " ve düşüşleri daha hafifti" : Math.abs(p.dd) > Math.abs(bh.dd) + 3 ? " ama düşüşleri daha sertti" : ""}. Paranın ortalama %${Math.round(p.exp)} kadarı hissedeydi.`);
  }
  if (pu && p) li.push(`Sadece endeks 200G üstündeyken giriş yapılsaydı: yıllık ${pct(pu.cagr)}, en kötü düşüş ${pct(pu.dd, 0)}, piyasada %${Math.round(pu.exp)}.`);
  if (ma && bh) li.push(`Karşılaştırma için en basit kural: ${bn} 200G üstündeyken endeksi tut, altındayken nakitte bekle → yıllık ${pct(ma.cagr)}, en kötü düşüş ${pct(ma.dd, 0)} (${ma.n} alım-satım).`);
  if (A) {
    li.push(`<b>İşlemler:</b> ${A.n} kapanmış işlem (${A.days} farklı gün, ${A.mon} farklı ay). Kazananların oranı %${Math.round(A.win)}; kazananlar ortalama ${pct(A.aw)}, kaybedenler ${pct(A.al)}${A.pf != null ? `, kâr faktörü ${String(A.pf.toFixed(2)).replace(".", ",")} (1'in üstü kârlı)` : ""}. Ortalama ${String(Math.round(A.hb))} gün tutuldu. Çıkış: stop %${A.why.s}${A.why.t ? `, iz süren stop %${A.why.t}` : ""}${A.why.g ? `, hedef %${A.why.g}` : ""}${A.why.k ? `, strateji kuralı %${A.why.k}` : ""}, süre doldu %${A.why.z}.${X.open ? ` Şu an ${X.open} işlem açık.` : ""}`);
    if (A.xb != null) li.push(`Her işlem aynı günlerdeki ${bn} getirisiyle karşılaştırıldığında ortalama fark <b>${pct(A.xb)}</b>; işlemlerin %${Math.round(A.xbw)} kadarı endeksi geçti.`);
  }
  for (const [g, lbl, pre] of [["up", "Endeks 200G üstündeyken", "up"], ["dn", "Endeks 200G altındayken", "dn"]]) {
    const x = G[g]; if (!x || x.n < 30) continue;
    const c = simCons(G, pre);
    const ct = c.ok == null ? "" : c.ok ? ` İki yarıda da pozitif (${pct(c.a.xb)} ve ${pct(c.b.xb)}).` : ` İki yarı: ${pct(c.a.xb)} ve ${pct(c.b.xb)}${c.bad ? ", ikisinde de negatif" : ", tutarlı değil"}.`;
    li.push(`${lbl}: ${x.n} işlem, kazanan %${Math.round(x.win)}, ortalama ${pct(x.avg)}, endekse göre ${pct(x.xb)}.${ct}`);
  }
  // sayılar satır sonunda bölünmesin (−%40,5)
  return `<ul class="ins">${li.map(t => `<li>${t.replace(/([+−]?%[\d,]+)/g, '<span class="nw">$1</span>')}</li>`).join("")}</ul>`;
}
function simHTML(T) {
  const S = T && T.sim;
  if (!S || !S.strats) return `<div class="empty">İşlem testi için yeni sürümle bir tam tarama gerekiyor.</div>`;
  const k = S.strats[UI.perfStrat] ? UI.perfStrat : Object.keys(S.strats)[0];
  const R = S.rules, X = S.strats[k], yrs = yrsOf(S);
  let h = `<div class="note"><b>İşlem testi</b> · ${esc(fmtDay(S.start))} ${S.start.slice(0, 4)} – ${esc(fmtDay(S.end))} ${S.end.slice(0, 4)} (${String(yrs.toFixed(1)).replace(".", ",")} yıl) · ${T.symbols} sembol · sinyali gerçekten uygulasaydın: ertesi gün al, stop ya da iz süren stopla sat</div>`;
  h += `<div class="sec"><h2>Portföy · en fazla ${R.slots} hisse</h2>${simPfTable(S, k)}
    <div class="nt"><b>Yıllık</b>: yıllık ortalama bileşik getiri. <b>Düşüş</b>: portföyün zirveden gördüğü en büyük düşüş. <b>Piyasada</b>: paranın ortalama ne kadarı hissedeydi, kalanı nakit. Satıra dokununca o stratejinin ayrıntısı açılır.</div></div>`;
  h += `<div class="sec"><h2>${esc(STRAT_META[k].short)} · 100 birim nereye gitti</h2><div class="mxchart" id="simChart"></div>
    <div class="slegend"><span><i style="background:${SIM_COL.str}"></i>${esc(STRAT_META[k].short)}</span>${X.pf.up ? `<span><i style="background:${SIM_COL.up}"></i>yalnız 200G üstü</span>` : ""}<span><i style="background:${SIM_COL.bh}"></i>${esc(S.bench)} al-tut</span>${S.base.ma ? `<span><i style="background:${SIM_COL.ma}"></i>${esc(S.bench)} 200G kuralı</span>` : ""}</div>
    ${simInsights(S, k)}</div>`;
  h += simYears(S, k);
  h += simTradeTable(S);
  const rec = X.recent || [];
  if (rec.length) h += `<div class="sec"><h2>Son işlemler · ${esc(STRAT_META[k].short)}</h2>${rec.map(t =>
    `<div class="prow"><span class="num mut">${esc(fmtDay(t.ed))}${t.why === "o" ? "" : ` → ${esc(fmtDay(t.xd))}`}</span><b>${esc(symOf(t.s))}</b><span class="tag ${t.why === "o" ? "new" : t.why === "s" ? "warn" : "sector"}">${SIM_WHY[t.why]}</span><span class="res num"><span class="mut">${t.hb}g</span><span class="${t.r > 0 ? "pos" : "neg"}">${pct(t.r)}</span></span></div>`).join("")}</div>`;
  const cost = String(R.cost).replace(".", ",");
  h += `<div class="note"><b>Kurallar:</b> sinyalden sonraki gün açılışta alım. İlk stop giriş fiyatının ${String(R.stop_atr).replace(".", ",")}×ATR altı. Fiyat yükseldikçe stop yukarı çekilir: girişten beri en yüksek kapanışın ${String(R.trail_atr).replace(".", ",")}×ATR altı (sadece yukarı gider). En fazla ${R.max_hold} gün tutulur. Fiyat stopun altında açılırsa satış açılıştan. Alım+satım maliyeti %${cost}. Aynı hissede açık işlem varken gelen yeni sinyal atlanır. Portföyde aynı anda en fazla ${R.slots} hisse, her biri paranın 1/${R.slots}'u; aynı gün fazla sinyal varsa işlem hacmi yüksek olanlar önce. Boşta kalan para faiz getirmez; temettüler (endeks dahil) hesaba katılmaz. Bugün işlem gören hisselerle hesaplandığı için batan şirketler yok; gerçek sonuç bundan biraz kötü olabilir. Geçmiş sonuç gelecek için garanti değildir.</div>`;
  return h;
}
function drawSim(key) {
  if (simChart) { simChart.remove(); simChart = null; }
  const box = $("#simChart"), P = PERF[UI.market], S = P && P.tf && P.tf.daily && P.tf.daily.sim;
  if (!box || !S || !S.curve) return;
  const want = key || UI.perfStrat, k = S.strats[want] ? want : Object.keys(S.strats)[0], cv = S.curve;
  const css = getComputedStyle(document.documentElement), C = x => css.getPropertyValue(x).trim(), LW = window.LightweightCharts;
  simChart = LW.createChart(box, {
    autoSize: true, handleScroll: false, handleScale: false,
    layout: { background: { color: "transparent" }, textColor: C("--muted"), fontFamily: C("--font-num"), fontSize: 10 },
    grid: { vertLines: { visible: false }, horzLines: { color: "rgba(38,48,60,.45)" } },
    rightPriceScale: { borderColor: C("--line"), mode: 1 }, timeScale: { borderColor: C("--line") },
    crosshair: { mode: 0 }, localization: { locale: "tr-TR", priceFormatter: v => Math.round(v).toString() },
  });
  const add = (key, color, w, style) => {
    if (!cv[key]) return;
    const s = simChart.addSeries(LW.LineSeries, { color, lineWidth: w, lineStyle: style || 0, priceLineVisible: false, lastValueVisible: true });
    s.setData(cv.t.map((t, i) => ({ time: t, value: cv[key][i] })).filter(p => p.value != null));
  };
  add("bh", SIM_COL.bh, 1);
  add("ma", SIM_COL.ma, 1, 2);
  if (key === "regime" && cv[k + "_long"]) add(k + "_long", SIM_COL.up, 2); else add(k + "_up", SIM_COL.up, 2);
  add(k, SIM_COL.str, 2);
  simChart.timeScale().fitContent();
}
async function renderPerf() {
  ITEMS = [];
  const P = await loadPerf(UI.market);
  if (render.sub !== false) renderSub();
  if (UI.perfH === "sim") {
    $("#main").innerHTML = simHTML(P && P.tf && P.tf.daily);
    drawSim();
    return;
  }
  const T = P && P.tf && P.tf[UI.perfTf];
  if (!T) { $("#main").innerHTML = `<div class="empty">Performans verisi henüz yok. Bir sonraki tam taramadan sonra burada görünecek.</div>`; return; }
  const isS = UI.perfStrat !== "wt";
  const D = isS ? (T.strats && T.strats[UI.perfStrat]) : T[UI.perfDir];
  if (!D) { $("#main").innerHTML = `<div class="empty">Bu strateji için geçmiş test henüz yok. Yeni sürümle bir tam tarama çalışınca görünecek.</div>`; return; }
  const H = UI.perfH, G = D.groups;
  const u = UI.perfTf === "weekly" ? "H" : "G", tn = `${T.trend_len}${u}`, bl = "200G";
  const bull = UI.perfDir === "BULL";
  const sp = D.split ? `${fmtDay(D.split)} ${D.split.slice(0, 4)}` : "";
  const half = [["h1", `İlk yarı (${sp ? `${sp} öncesi` : "eski"})`], ["h2", `İkinci yarı (${sp ? `${sp} sonrası` : "yeni"})`],
    ["up_h1", `Endeks ${bl} üstü · ilk yarı`], ["up_h2", `Endeks ${bl} üstü · ikinci yarı`],
    ["dn_h1", `Endeks ${bl} altı · ilk yarı`], ["dn_h2", `Endeks ${bl} altı · ikinci yarı`]];
  const rows = isS
    ? [["all", "Tüm sinyaller"], ["mkt_up", `Endeks ${bl} üstündeyken`], ["mkt_dn", `Endeks ${bl} altındayken`]]
    : [["all", "Tüm sinyaller"], ["strong", "Güçlü (RSI teyitli)"], ["weak", "Zayıf"],
       ["with", `Trend yönünde (${tn} ${bull ? "üstü" : "altı"})`], ["against", `Trend tersine (${tn} ${bull ? "altı" : "üstü"})`],
       ["mkt_up", `Endeks ${bl} üstündeyken`], ["mkt_dn", `Endeks ${bl} altındayken`], ["best", "Güçlü + trend yönünde"]];
  const cell = v => v == null ? `<td class="num mut">–</td>` : `<td class="num ${v > 0 ? "pos" : v < 0 ? "neg" : ""}">${pct(v)}</td>`;
  const tr = ([k, lbl]) => {
    const g = G[k], s = g && g.h[H], rnd = k.startsWith("rnd");
    if (!s) return `<tr><th>${lbl}</th><td class="num mut" colspan="6">sonuç yok</td></tr>`;
    const few = s.n < 30 ? ` <span class="mut" title="Az örnek, sonuç güvenilir değil">az</span>` : "";
    const n = s.n >= 100000 ? `${Math.round(s.n / 1000)}b` : s.n;
    return `<tr class="${k === "all" ? "tot" : rnd ? "rnd" : ""}"><th>${lbl}</th><td class="num">${n}${few}</td><td class="num"><b>%${Math.round(s.win)}</b></td>${cell(s.avg)}${rnd ? `<td class="num mut">–</td>` : cell(s.exc)}${cell(s.med)}<td class="num">${g.stop ? `%${Math.round(g.stop.pct)}` : "–"}</td></tr>`;
  };
  const rrows = G.rnd ? [["rnd", "Rastgele alım (her gün, her hisse)"], ["rnd_up", `Rastgele · endeks ${bl} üstünde`], ["rnd_dn", `Rastgele · endeks ${bl} altında`]] : [];
  const S = k => G[k] && G[k].h[H];
  const ins = [];
  const all = S("all"), thr = { "5": 0.3, "20": 0.5, "60": 1 }[H] || 0.5;
  if (all && all.exc != null) {
    const good = all.exc >= thr, bad = all.exc <= -thr;
    ins.push(`<li><b>Sinyalin katkısı:</b> Sinyaller, aynı günlerde rastgele bir hisse almaya göre ortalama <b>${pct(all.exc)}</b> ${all.exc >= 0 ? "daha iyi" : "daha kötü"} sonuç verdi. Sinyallerin %${Math.round(all.beat)} kadarı aynı günkü rastgele alımı geçti. ${good ? (all.n < 100 ? "Fark büyük ama örnek az, tesadüf olabilir." : "Bu, sinyalin belirgin bir avantaj sağladığını gösteriyor.") : bad ? "Yani bu vadede sinyal, rastgele seçimden kötü." : "Bu fark küçük; sinyal bu vadede belirgin bir avantaj sağlamıyor."}</li>`);
  }
  for (const [sk, rk, lbl, pre] of [["mkt_up", "rnd_up", `Endeks ${bl} üstündeyken`, "up"], ["mkt_dn", "rnd_dn", `Endeks ${bl} altındayken`, "dn"]]) {
    const x = S(sk), y = S(rk);
    if (!x || !y || x.n < 30) continue;
    const c = cons(G, pre, H);
    const ct = c.ok == null ? "" : c.ok ? ` İki yarıda da pozitif (${pct(c.a.exc)} ve ${pct(c.b.exc)}): tutarlı.` : ` İki yarı: ${pct(c.a.exc)} ve ${pct(c.b.exc)}${c.bad ? ", ikisinde de negatif" : ": tutarlı değil, tesadüf olabilir"}.`;
    ins.push(`<li>${lbl}: sinyaller <b>%${Math.round(x.win)}</b> isabet, ortalama <b>${pct(x.avg)}</b>. Aynı dönemde rastgele alım: %${Math.round(y.win)}, ortalama ${pct(y.avg)}${x.exc != null ? `. Fark <b>${pct(x.exc)}</b>.` : "."}${ct}</li>`);
  }
  if (!isS) {
    const cmp = (a, b, la, lb) => {
      const x = S(a), y = S(b);
      if (!x || !y || x.n < 30 || y.n < 30) return;
      ins.push(`<li>${la}: %${Math.round(x.win)} isabet, fark ${pct(x.exc)}. ${lb}: %${Math.round(y.win)} isabet, fark ${pct(y.exc)}.</li>`);
    };
    cmp("with", "against", "Trend yönündeki sinyaller", "Trend tersindekiler");
    cmp("strong", "weak", "Güçlü sinyaller", "Zayıflar");
  }
  let h = "";
  if (UI.perfTf === "daily" && (isS || bull)) h += compareTable(T, H);
  h += `<div class="note"><b>${esc(isS ? STRAT_META[UI.perfStrat].name : STRAT_META.wt.name)}</b> · ${TF_LABEL[UI.perfTf]} · ${isS ? "alım" : bull ? "yükseliş" : "düşüş"} sinyalleri · ${D.first ? `${esc(fmtDay(D.first))} ${D.first.slice(0, 4)} – ${esc(fmtDay(D.last))} ${D.last.slice(0, 4)}` : ""} · ${T.symbols} sembol${isS ? `<br>${esc(STRAT_META[UI.perfStrat].desc)}` : ""}</div>`;
  if (ins.length) h += `<div class="sec"><h2>${H} bar sonra</h2><ul class="ins">${ins.join("")}</ul></div>`;
  h += `<div class="pwrap"><div class="ptable"><table><thead><tr><th></th><th>Sinyal</th><th>İsabet</th><th>Ort.</th><th title="Aynı gün rastgele alıma göre fark">Fark</th><th>Medyan</th><th title="${String(T.atr_mult).replace(".", ",")}×ATR stopuna ${T.stop_bars} bar içinde değdi">Stop</th></tr></thead>
    <tbody>${rows.map(tr).join("")}<tr class="grp"><th colspan="7">Zaman tutarlılığı</th></tr>${half.map(tr).join("")}${rrows.length ? `<tr class="grp"><th colspan="7">Karşılaştırma</th></tr>${rrows.map(tr).join("")}` : ""}</tbody></table></div></div>
    <div class="note"><b>İsabet</b>: ${H} bar sonra fiyatın sinyal yönünde olduğu sinyallerin oranı. <b>Ort./Medyan</b>: sinyal barının kapanışından ${H} bar sonraki kapanışa getiri${bull ? "" : " (düşüş sinyalinde fiyat düştüyse pozitif)"}. <b>Fark</b>: sinyalin getirisi eksi aynı gün bütün hisselerin ortalama getirisi; piyasanın genel yükselişini ya da düşüşünü ayıklar. <b>Zaman tutarlılığı</b>: sinyaller tarihe göre iki eşit yarıya bölünür; bir sonuç iki yarıda da görülüyorsa tesadüf olma ihtimali azalır. <b>Rastgele alım</b>: taranan her hisseyi her gün alıp ${H} bar tutsaydın. <b>Stop</b>: ${String(T.atr_mult).replace(".", ",")}×ATR stopuna ${T.stop_bars} bar içinde değen sinyallerin oranı.</div>`;
  const rec = D.recent || [];
  if (rec.length) {
    h += `<div class="sec"><h2>Son sinyaller ve sonuçları</h2>${rec.map(r => {
      const res = [5, 20].map(x => r[`r${x}`] == null ? `<span class="mut">${x}b bekliyor</span>` : `<span class="${r[`r${x}`] > 0 ? "pos" : "neg"}">${x}b ${pct(r[`r${x}`])}</span>`).join(" ");
      return `<div class="prow"><span class="num mut">${esc(fmtDay(r.d))}</span><b>${esc(symOf(r.s))}</b>${r.st ? `<span class="tag ${r.st === "S" ? "strong" : "weak"}">${r.st === "S" ? "Güçlü" : "Zayıf"}</span>` : ""}${r.tr === 0 ? `<span class="tag warn">trend tersine</span>` : ""}${r.stop === 1 ? `<span class="tag warn">stop</span>` : ""}<span class="res num">${res}</span></div>`;
    }).join("")}</div>`;
  }
  h += `<div class="note">Bu tablo sunucudaki varsayılan kurala (config.yaml) göre hesaplanır, bu cihazdaki kırılım ayarlarına göre değil. Bugün işlem gören semboller üzerinden hesaplandığı için borsadan çıkmış ya da batmış şirketler yok; gerçek sonuçlar bundan biraz daha kötü olabilir. İşlem maliyeti dahil değil. Birden fazla strateji denenip en iyisi seçildiğinde, seçilen stratejinin geçmiş sonucu gerçekte olacağından iyi görünür; zaman tutarlılığına bu yüzden bak. Geçmiş sonuçlar gelecek için garanti değildir.</div>`;
  $("#main").innerHTML = h;
}

// ------------------------------------------------------------ PİYASALAR ARASI (macro.json)
let MACRO, mxChart = null;
const GRP_TR = { hisse: "Hisse", sektor: "ABD sektörleri", faiz: "Faiz ve tahvil", doviz: "Döviz", emtia: "Emtia", kripto: "Kripto", risk: "Risk" };
const FX_NAME = { "SPY": "S&P 500", "^TNX": "10Y faiz", "DX-Y.NYB": "Dolar", "CL=F": "Petrol", "GC=F": "Altın", "BTC-USD": "Bitcoin", "^VIX": "VIX" };
async function loadMacro() {
  if (MACRO !== undefined) return MACRO;
  try { MACRO = await getJSON("data/macro.json"); } catch { MACRO = null; }
  return MACRO;
}
const fmtCorr = c => c == null ? "–" : `${c > 0 ? "+" : c < 0 ? "−" : ""}${Math.abs(c).toFixed(2).replace(".", ",")}`;
const corrCls = c => c == null ? "mut" : c >= 0.3 ? "pos" : c <= -0.3 ? "neg" : "mut";
const fmtMv = (v, kind) => v == null ? "–" : kind === "yield" ? `${v >= 0 ? "+" : "−"}${Math.abs(Math.round(v))} bp` : pct(v);
const mvCls = v => v == null ? "mut" : v > 0 ? "pos" : v < 0 ? "neg" : "";
const SAME = { "XU100.IS": ["XU100USD"], "XU100USD": ["XU100.IS"], "^TNX": ["TLT"], "TLT": ["^TNX"], "DX-Y.NYB": ["EURUSD=X"], "EURUSD=X": ["DX-Y.NYB"] };
const grpOf = id => (MACRO.assets.find(x => x.id === id) || {}).grp;
function mxRow(id) {
  const i = MACRO.ids.indexOf(id), M = MACRO.mats[UI.mxWin] || MACRO.mats["52"];
  return MACRO.ids.map((o, j) => [o, M[i][j]]).filter(([o, c]) => o !== id && c != null && grpOf(o) !== "sektor");
}
function sens(a, f) {
  // beta'yı okunur cümleye çevir
  const fa = MACRO.assets.find(x => x.id === f.f) || {}, ak = a.kind, fk = fa.kind;
  if (f.b52 == null) return "";
  const step = fk === "yield" ? 10 : 1, eff = f.b52 * step;
  const lhs = fk === "yield" ? "faiz 10 bp artınca" : `${esc(fa.short || f.f)} %1 yükselince`;
  const rhs = ak === "yield" ? `${eff >= 0 ? "+" : "−"}${Math.abs(eff).toFixed(1).replace(".", ",")} bp` : pct(eff, 2);
  return `${lhs} ≈ ${rhs}`;
}
function mxCard(a) {
  const open = UI.mxOpen === a.id, row = mxRow(a.id).filter(([o]) => !(SAME[a.id] || []).includes(o));
  const top = row.slice().sort((x, y) => y[1] - x[1]).slice(0, 2).concat(row.slice().sort((x, y) => x[1] - y[1]).slice(0, 1).filter(([, c]) => c < -0.2));
  const short = id => (MACRO.assets.find(x => x.id === id) || {}).short || id;
  const last = a.kind === "yield" ? `%${a.last.toFixed(2).replace(".", ",")}` : fmtPx(a.last);
  const chg = [["1H", a.c1w], ["1A", a.c1m], ["3A", a.c3m], ["YB", a.ytd]].map(([l, v]) => `<span class="mv"><i>${l}</i> <b class="${mvCls(v)}">${fmtMv(v, a.kind)}</b></span>`).join("");
  const trend = a.above == null ? "" : `<span class="tag ${a.above ? "ok" : "warn"}">200G ${a.above ? "üstünde" : "altında"}</span>`;
  let h = `<button class="card mx" data-mx="${esc(a.id)}">
    <div class="l1"><div class="ttl"><span class="sym">${esc(a.name)}</span><span class="ex">${esc(a.short)}</span></div><div class="px">${last}</div></div>
    <div class="mvs">${chg}</div>
    <div class="l2">${trend}${a.rng != null ? `<span class="tag sector">52h aralığın %${a.rng} noktası</span>` : ""}</div>
    <div class="meta">${top.map(([o, c]) => `${esc(short(o))} <b class="${corrCls(c)}">${fmtCorr(c)}</b>`).join(" · ")} <span class="mut">(${MACRO.wins[UI.mxWin]} korelasyon)</span></div>`;
  if (a.winds && a.winds.length) h += `<div class="winds">${a.winds.map(w => `<div class="${w.imp > 0 ? "pos" : "neg"}">${w.imp > 0 ? "▲" : "▼"} <span>${esc(w.txt)}</span></div>`).join("")}</div>`;
  if (open) {
    h += `<div class="mxopen">`;
    if (a.notes && a.notes.length) h += `<ul class="ins">${a.notes.map(t => `<li>${esc(t)}</li>`).join("")}</ul>`;
    if (a.factors && a.factors.length) h += `<div class="mxh">Ana etkenlerle ilişki</div><table class="ftab"><thead><tr><th></th><th>1 yıl</th><th>5 yıl</th><th>Duyarlılık (1 yıl)</th></tr></thead><tbody>${a.factors.map(f =>
      `<tr><th>${esc(FX_NAME[f.f] || f.f)}</th><td class="num ${corrCls(f.c52)}">${fmtCorr(f.c52)}</td><td class="num ${corrCls(f.c260)}">${fmtCorr(f.c260)}</td><td class="sens">${Math.abs(f.c52 || 0) >= 0.2 ? sens(a, f) : `<span class="mut">zayıf ilişki</span>`}</td></tr>`).join("")}</tbody></table>`;
    const all = row.slice().sort((x, y) => y[1] - x[1]);
    h += `<div class="mxh">Bütün varlıklarla korelasyon · ${MACRO.wins[UI.mxWin]}</div><div class="cbars">${all.map(([o, c]) =>
      `<div class="cb"><span>${esc(short(o))}</span><div class="cbt"><i style="${c >= 0 ? `left:50%;width:${c * 50}%` : `right:50%;width:${-c * 50}%`}" class="${c >= 0 ? "p" : "n"}"></i></div><b class="${corrCls(c)}">${fmtCorr(c)}</b></div>`).join("")}</div>`;
    h += `</div>`;
  }
  return h + `<div class="mxtoggle">${open ? "Kapat ▲" : "Ayrıntı ▼"}</div></button>`;
}
function matrixHTML() {
  const ids = MACRO.ids.filter(i => grpOf(i) !== "sektor"), M0 = MACRO.mats[UI.mxWin] || MACRO.mats["52"];
  const ix = ids.map(i => MACRO.ids.indexOf(i)), M = ix.map(a => ix.map(b => M0[a][b])), sh = id => (MACRO.assets.find(x => x.id === id) || {}).short || id;
  const bg = c => c == null ? "transparent" : c >= 0 ? `rgba(38,176,122,${Math.min(1, Math.abs(c)) * 0.75})` : `rgba(236,91,86,${Math.min(1, Math.abs(c)) * 0.75})`;
  return `<div class="sec"><h2>Korelasyon matrisi · ${MACRO.wins[UI.mxWin]}</h2><div class="pwrap"><div class="mtx"><table><thead><tr><th></th>${ids.map(i => `<th><span>${esc(sh(i))}</span></th>`).join("")}</tr></thead><tbody>${ids.map((a, i) =>
    `<tr><th>${esc(sh(a))}</th>${ids.map((b, j) => i === j ? `<td class="self"></td>` : `<td style="background:${bg(M[i][j])}" title="${esc(sh(a))} / ${esc(sh(b))}: ${fmtCorr(M[i][j])}">${M[i][j] == null ? "" : Math.round(M[i][j] * 10)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></div>
    <div class="nt">Hücredeki sayı korelasyonun 10 katı: 8 = +0,8 (çok güçlü birlikte), −5 = −0,5 (belirgin ters). Yeşil birlikte, kırmızı ters hareket. Haftalık getirilerle hesaplanır.</div></div>`;
}
function pairText(p) {
  const v = p.v, last = v[v.length - 1], posPct = Math.round(100 * v.filter(x => x > 0).length / v.length);
  const iMax = v.indexOf(Math.max(...v)), iMin = v.indexOf(Math.min(...v));
  const d = i => new Date(p.t[i] * 1000).toLocaleDateString("tr-TR", { month: "short", year: "numeric" });
  return `Şu an <b class="${corrCls(last)}">${fmtCorr(last)}</b>. Bu dönemde haftaların %${posPct} kadarında pozitif, %${100 - posPct} kadarında negatifti. En yüksek ${fmtCorr(v[iMax])} (${d(iMax)}), en düşük ${fmtCorr(v[iMin])} (${d(iMin)}).`;
}
function drawPair() {
  const box = $("#mxChart"), p = MACRO && MACRO.pairs[UI.mxPair];
  if (mxChart) { mxChart.remove(); mxChart = null; }
  if (!box || !p) return;
  const css = getComputedStyle(document.documentElement), C = k => css.getPropertyValue(k).trim(), LW = window.LightweightCharts;
  mxChart = LW.createChart(box, {
    autoSize: true, handleScroll: false, handleScale: false,
    layout: { background: { color: "transparent" }, textColor: C("--muted"), fontFamily: C("--font-num"), fontSize: 10 },
    grid: { vertLines: { visible: false }, horzLines: { color: "rgba(38,48,60,.45)" } },
    rightPriceScale: { borderColor: C("--line") }, timeScale: { borderColor: C("--line") },
    crosshair: { mode: 0 }, localization: { locale: "tr-TR", priceFormatter: v => fmtCorr(v) },
  });
  const s = chart_line(mxChart, LW, C("--accent"));
  s.setData(p.t.map((t, i) => ({ time: t, value: p.v[i] })));
  s.createPriceLine({ price: 0, color: C("--muted"), lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
  mxChart.timeScale().fitContent();
}
function chart_line(ch, LW, color) {
  return ch.addSeries(LW.BaselineSeries, { baseValue: { type: "price", price: 0 }, lineWidth: 2,
    topLineColor: getComputedStyle(document.documentElement).getPropertyValue("--bull").trim(), bottomLineColor: getComputedStyle(document.documentElement).getPropertyValue("--bear").trim(),
    topFillColor1: "rgba(38,176,122,.25)", topFillColor2: "rgba(38,176,122,0)", bottomFillColor1: "rgba(236,91,86,0)", bottomFillColor2: "rgba(236,91,86,.25)",
    priceLineVisible: false, lastValueVisible: true, autoscaleInfoProvider: () => ({ priceRange: { minValue: -1, maxValue: 1 } }) });
}
function sectorTable(secs) {
  // sektörlerin faiz, dolar, petrol duyarlılığı ve son performansı yan yana
  const fc = (a, f) => { const x = (a.factors || []).find(y => y.f === f); return x ? x.c52 : null; };
  const td = c => `<td class="num ${corrCls(c)}">${fmtCorr(c)}</td>`;
  const rows = secs.slice().sort((a, b) => (b.c3m ?? -1e9) - (a.c3m ?? -1e9));
  return `<div class="pwrap"><div class="ptable"><table class="stab"><thead><tr><th>Sektör</th><th>3A</th><th>S&P</th><th>10Y</th><th>Dolar</th><th>Petrol</th></tr></thead><tbody>${rows.map(a =>
    `<tr data-mx="${esc(a.id)}"><th>${esc(a.name)} <span class="mut">${esc(a.short)}</span></th><td class="num ${mvCls(a.c3m)}">${pct(a.c3m)}</td>${td(fc(a, "SPY"))}${td(fc(a, "^TNX"))}${td(fc(a, "DX-Y.NYB"))}${td(fc(a, "CL=F"))}</tr>`).join("")}</tbody></table></div></div>
    <div class="nt">3 aylık performansa göre sıralı. Sağdaki sütunlar 1 yıllık haftalık korelasyon: 10Y sütunu pozitifse sektör faiz yükselirken güçlenme, negatifse zayıflama eğiliminde.</div>`;
}
async function renderMacro() {
  ITEMS = [];
  await loadMacro();
  if (render.sub !== false) renderSub();
  if (!MACRO) { await loadCal(); $("#main").innerHTML = calendarHTML(UI.market) + indHTML() + `<div class="empty">Piyasa verisi henüz yok. Yeni sürümle bir tarama çalışınca görünecek.</div>`; return; }
  const nm = id => (MACRO.assets.find(x => x.id === id) || {}).name || id;
  await loadCal();
  let h = calendarHTML(UI.market);
  h += `<div class="note">Hisse endeksleri, faiz, döviz, emtia ve kripto arasındaki ilişkiler · haftalık veri, ${esc(fmtDay(MACRO.from))} ${MACRO.from.slice(0, 4)}'ten beri · güncelleme ${esc(ageH(MACRO.generated))}</div>`;
  h += `<div class="sec"><h2>Şu an piyasalarda</h2>${MACRO.now.map(p => `<div class="mxrow ${p.tone}"><div class="m1"><b>${esc(p.lbl)}</b><span>${esc(p.val)}</span></div><div class="m2">${esc(p.txt)}</div></div>`).join("")}</div>`;
  h += indHTML();
  if (MACRO.pairs.length) {
    if (UI.mxPair >= MACRO.pairs.length) UI.mxPair = 0;
    const p = MACRO.pairs[UI.mxPair], sh = id => (MACRO.assets.find(x => x.id === id) || {}).short || id;
    h += `<div class="sec"><h2>İlişkiler zamanla değişir</h2>
      <div class="chips wrap">${MACRO.pairs.map((q, i) => chip(UI.mxPair === i, `data-mxpair="${i}"`, `${esc(sh(q.a))} – ${esc(sh(q.b))}`)).join("")}</div>
      <div class="m2"><b>${esc(nm(p.a))}</b> ile <b>${esc(nm(p.b))}</b> arasındaki 1 yıllık (52 hafta) korelasyon. Sıfırın üstü birlikte, altı ters hareket demek.</div>
      <div id="mxChart" class="mxchart"></div><div class="m2">${pairText(p)}</div></div>`;
  }
  const list = MACRO.assets.filter(a => UI.mxGrp === "all" || a.grp === UI.mxGrp);
  const groups = [...new Set(list.map(a => a.grp))];
  for (const g of groups) h += `<div class="mxgrp">${esc(GRP_TR[g] || g)}</div>` + (g === "sektor" ? sectorTable(list.filter(a => a.grp === g)) : "") + list.filter(a => a.grp === g).map(mxCard).join("");
  h += matrixHTML();
  h += `<div class="note">Korelasyon, iki varlığın geçmişte birlikte mi ters mi hareket ettiğini ölçer; birinin diğerine yol açtığını göstermez ve zamanla değişir (yukarıdaki grafik). "Destek/baskı" satırları, son 4 haftadaki etken hareketini son 1 yıllık duyarlılıkla çarpar; bir tahmin değil, mevcut ilişki sürerse ne anlama geleceğinin kaba bir ölçüsüdür. Vadeli işlem serilerinde (altın, petrol vb.) kontrat geçişleri küçük sıçramalar yaratabilir.</div>`;
  $("#main").innerHTML = h;
  drawPair(); drawInd();
}

// ------------------------------------------------------------ EKONOMİK TAKVİM (news.yml → news-data/calendar.json)
let CAL;
async function loadCal() {
  if (CAL !== undefined) return CAL;
  CAL = null;
  try {
    if (window.DEMO) CAL = window.DEMO["data/calendar.json"] || null;
    else if (GH.owner && GH.repo) {
      const r = await fetch(`https://raw.githubusercontent.com/${GH.owner}/${GH.repo}/news-data/calendar.json?t=${Math.floor(Date.now() / 300000)}`);
      if (r.ok) CAL = await r.json();
    }
  } catch {}
  return CAL;
}
const CAL_ASSET = { "SPY": "S&P 500", "QQQ": "Nasdaq 100", "^TNX": "10Y faiz", "DX-Y.NYB": "Dolar", "GC=F": "Altın", "BTC-USD": "Bitcoin", "XU100.IS": "BIST 100", "USDTRY=X": "USD/TRY" };
const calWhen = iso => new Date(iso).toLocaleString("tr-TR", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const calTime = iso => new Date(iso).toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
const calDay = iso => new Date(iso).toLocaleDateString("tr-TR", { weekday: "long", day: "numeric", month: "long" });
const dots = n => `<span class="dots">${"●".repeat(n)}<i>${"●".repeat(3 - n)}</i></span>`;
const mvA = (a, v, sign = true) => v == null ? "–" : a === "^TNX" ? `${sign && v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(1).replace(".", ",")} bp` : sign ? pct(v, 2) : `%${Math.abs(v).toFixed(2).replace(".", ",")}`;
function calMarketOk(u, m) { return m === "bist" ? (u.cc === "TR" || u.id === "fomc") : u.cc === "US"; }
function calBanner(m) {
  // önümüzdeki 36 saatte önemli olay varsa sinyal ekranında uyar
  if (!CAL || !CAL.upcoming) return "";
  const now = Date.now(), lim = now + 36 * 36e5;
  const soon = CAL.upcoming.filter(u => { const t = Date.parse(u.t); return t >= now - 2 * 36e5 && t <= lim && u.imp >= 3 && calMarketOk(u, m); });
  if (!soon.length) return "";
  return `<div class="calban">${soon.slice(0, 3).map(u => {
    const r = (CAL.events[u.id] || {}).react || {}, a = r.SPY ? "SPY" : r["XU100.IS"] ? "XU100.IS" : null;
    const eff = a ? ` · bu günlerde ${CAL_ASSET[a]} ort. ±${mvA(a, r[a].ev, false)} (normal ±${mvA(a, r[a].norm, false)})` : "";
    const past = Date.parse(u.t) < now;
    return `<div>📅 <b>${esc(calWhen(u.t))}</b> ${esc(u.name)}${past ? " <span class=\"mut\">(açıklandı)</span>" : ""}${eff}</div>`;
  }).join("")}</div>`;
}
function reactTable(info) {
  const r = info.react; if (!r) return "";
  const fomc = info.hold != null;
  const cols = fomc ? [["up", "Artışta"], ["dn", "İndirimde"], ["hold", "Sabitte"]] : info.noval ? [] : [["up", "Yüksek"], ["dn", "Düşük"]];
  const rows = Object.entries(r);
  const n = rows.length ? rows[0][1].n : 0;
  return `<div class="mxh">Geçmiş tepki · ${n} olay (${esc(CAL.hist_from.slice(0, 4))}'dan beri)</div>
    <table class="ftab ctab"><thead><tr><th></th><th>O gün ±</th><th>Normal ±</th><th>Kat</th>${cols.map(([, l]) => `<th>${l}</th>`).join("")}</tr></thead><tbody>${rows.map(([a, x]) =>
      `<tr><th>${esc(CAL_ASSET[a] || a)}</th><td class="num">${mvA(a, x.ev, false)}</td><td class="num mut">${mvA(a, x.norm, false)}</td><td class="num ${x.x >= 1.3 ? "neg" : ""}"><b>${x.x != null ? String(x.x.toFixed(1)).replace(".", ",") + "×" : "–"}</b></td>${cols.map(([k]) => `<td class="num ${mvCls(x[k])}">${x[k] != null ? mvA(a, x[k]) : "–"}</td>`).join("")}</tr>`).join("")}</tbody></table>
    <div class="nt">"O gün ±": verinin açıklandığı günün kapanış-kapanış hareketinin ortalama büyüklüğü; "Kat": normal günlere göre. ${fomc ? "Artış/indirim/sabit: o karar tipindeki toplantı günlerinde ortalama yönlü hareket." : info.noval ? "" : `"Yüksek/Düşük": veri önceki dönemden yüksek (${esc(info.up || "")}) ya da düşük (${esc(info.dn || "")}) geldiğinde ortalama yönlü hareket. Analist beklentisi verisi olmadığı için önceki döneme göre karşılaştırılır; gerçek sürpriz ölçüsü değildir.`}</div>`;
}
let indChart = null;
function indHTML() {
  if (!CAL) return "";
  if (!CAL.ind) return CAL.fred ? "" : `<div class="note">Likidite, kredi ve enflasyon beklentisi göstergeleri için FRED anahtarı gerekiyor (README → "Ekonomik takvim").</div>`;
  return `<div class="sec"><h2>Likidite, kredi ve beklentiler</h2>${CAL.ind.map(x => {
    const open = UI.indOpen === x.id;
    return `<div class="mxrow ${x.tone} ind" data-ind="${esc(x.id)}"><div class="m1"><b>${esc(x.lbl)}</b><span>${esc(x.val)}</span></div>
      ${x.sub ? `<div class="m2">${esc(x.sub)}</div>` : ""}<div class="m2 t">${esc(x.txt)}</div>
      ${open ? `<div id="indChart" class="mxchart"></div>` : ""}<div class="mxtoggle">${open ? "Kapat ▲" : "Grafik ▼"}</div></div>`;
  }).join("")}<div class="nt">Kaynak: FRED (St. Louis Fed). Günlük ve haftalık seriler; grafikler son 5 yıl (Sahm kuralı 10 yıl).</div></div>`;
}
function drawInd() {
  if (indChart) { indChart.remove(); indChart = null; }
  const box = $("#indChart"), x = CAL && CAL.ind && CAL.ind.find(i => i.id === UI.indOpen);
  if (!box || !x || !x.hist || !x.hist.length) return;
  const css = getComputedStyle(document.documentElement), C = k => css.getPropertyValue(k).trim(), LW = window.LightweightCharts;
  indChart = LW.createChart(box, {
    autoSize: true, handleScroll: false, handleScale: false,
    layout: { background: { color: "transparent" }, textColor: C("--muted"), fontFamily: C("--font-num"), fontSize: 10 },
    grid: { vertLines: { visible: false }, horzLines: { color: "rgba(38,48,60,.45)" } },
    rightPriceScale: { borderColor: C("--line") }, timeScale: { borderColor: C("--line") },
    crosshair: { mode: 0 }, localization: { locale: "tr-TR", priceFormatter: v => v.toFixed(2).replace(".", ",") },
  });
  const s = indChart.addSeries(LW.LineSeries, { color: C("--accent"), lineWidth: 2, priceLineVisible: false });
  s.setData(x.hist.map(([t, v]) => ({ time: t, value: v })));
  const ref = { hy: 4.5, bei: 2, real: null, fci: 0, curve2: 0, sahm: 0.5 }[x.id];
  if (ref != null) s.createPriceLine({ price: ref, color: C("--muted"), lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: x.id === "bei" ? "Fed hedefi" : x.id === "sahm" ? "eşik" : "" });
  indChart.timeScale().fitContent();
}
function calendarHTML(m) {
  if (!CAL) return `<div class="note">Ekonomik takvim henüz kurulmadı (haber workflow'u: news.yml). Kurulum için README'deki "Ekonomik takvim" bölümüne bak.</div>`;
  let h = "";
  const f = CAL.fed;
  if (f) h += `<div class="sec"><h2>Fed beklentisi</h2><div class="mxrow mid"><div class="m1"><b>Politika faizi</b><span>%${String(f.lo.toFixed(2)).replace(".", ",")}–${String(f.hi.toFixed(2)).replace(".", ",")}</span></div>
      <div class="m2">3 aylık bono %${String(f.t3.toFixed(2)).replace(".", ",")} · 2 yıllık tahvil %${String(f.y2.toFixed(2)).replace(".", ",")} (${esc(fmtDay(f.asof))})</div>
      <div class="m2">${esc(f.txt3)}</div><div class="m2">${esc(f.txt2)}</div><div class="nt">${esc(f.note)}</div></div></div>`;
  const ups = (CAL.upcoming || []).filter(u => Date.parse(u.t) >= Date.now() - 6 * 36e5);
  h += `<div class="sec"><h2>Ekonomik takvim · önümüzdeki 3 hafta</h2>`;
  if (!CAL.fred) h += `<div class="nt">FRED anahtarı eklenmediği için sadece kurala göre bilinen tarihler (Fed, TCMB, TÜİK, ISM) görünüyor; değerler ve geçmiş etki analizi yok. README → "Ekonomik takvim".</div>`;
  let day = "";
  for (const u of ups) {
    const d = calDay(u.t);
    if (d !== day) { h += `<div class="calday">${esc(d)}</div>`; day = d; }
    const info = CAL.events[u.id] || {}, open = UI.calOpen === u.id + u.t, past = Date.parse(u.t) < Date.now();
    h += `<div class="calrow ${past ? "past" : ""}" data-cal="${esc(u.id + u.t)}"><div class="c1"><span class="ct">${esc(calTime(u.t))}</span><span class="cc">${u.cc === "TR" ? "TR" : "ABD"}</span><b>${esc(u.name)}</b>${dots(u.imp)}${u.approx ? `<span class="tag sector">tahmini</span>` : ""}</div>`;
    if (info.last) h += `<div class="c2">Son: <b>${esc(info.last.txt)}</b> <span class="mut">(${esc(info.last.per)})</span>${info.last.prev ? ` · önceki ${esc(info.last.prev)}` : ""}</div>`;
    if (open) {
      h += `<div class="mxopen">${info.effect ? `<div class="m2">${esc(info.effect)}</div>` : ""}`;
      if (info.recent && info.recent.length) h += `<div class="mxh">Son açıklananlar</div>${info.recent.map(x => `<div class="c2"><span class="mut">${esc(fmtDay(x.rel))}</span> ${esc(x.txt)} ${x.dir > 0 ? "▲" : x.dir < 0 ? "▼" : "="}</div>`).join("")}`;
      h += reactTable(info) + `</div>`;
    }
    h += `<div class="mxtoggle">${open ? "Kapat ▲" : "Etkisi ▼"}</div></div>`;
  }
  if (!ups.length) h += `<div class="nt">Önümüzdeki 3 haftada kayıtlı olay yok.</div>`;
  h += `<div class="nt">Saatler bu cihazın saat diliminde. "Tahmini" işaretli tarihler kurala göre hesaplanır (ISM ayın 1. ve 3. iş günü, TÜİK ayın 3'ü); resmî takvimden kontrol et.</div></div>`;
  return h;
}

// ------------------------------------------------------------ RİSK HABERLERİ (news.yml → news-data dalı)
let NEWS = null;
async function loadNews() {
  if (NEWS) return NEWS;
  let d = null;
  try {
    if (window.DEMO) d = window.DEMO["data/news.json"] || null;
    else if (GH.owner && GH.repo) {
      const r = await fetch(`https://raw.githubusercontent.com/${GH.owner}/${GH.repo}/news-data/news.json?t=${Math.floor(Date.now() / 300000)}`);
      if (r.ok) d = await r.json();
    }
  } catch {}
  const by = {};
  for (const x of (d && d.items) || []) (by[`${x.m}:${x.s}`] = by[`${x.m}:${x.s}`] || []).push(x);
  NEWS = { gen: d && d.generated, by, list: (d && d.items) || [] };
  return NEWS;
}
const newsKey = (m, s) => `${m}:${m === "crypto" ? s.split("/")[0].replace(/USDT?$/, "") : s}`;
function newsFor(m, s, days = 3) {
  if (!NEWS) return [];
  const lim = Date.now() - days * 864e5;
  return (NEWS.by[newsKey(m, s)] || []).filter(x => Date.parse(x.t) >= lim);
}
const ageH = iso => { const h = (Date.now() - Date.parse(iso)) / 36e5; return h < 1 ? "az önce" : h < 24 ? `${Math.round(h)} sa önce` : `${Math.round(h / 24)} gün önce`; };
const impCls = x => x.imp === "neg" ? "warn" : x.imp === "pos" ? "ok" : "sector";
function newsTag(m, s) {
  const n = newsFor(m, s, 3);
  if (!n.length) return "";
  const top = n.slice().sort((a, b) => b.sev - a.sev || (a.imp === "neg" ? -1 : 1))[0];
  return `<span class="tag ${impCls(top)}" title="${esc(top.title)}">📰 ${esc(top.label)}${n.length > 1 ? ` +${n.length - 1}` : ""}</span>`;
}
function newsRow(x, withSym = true) {
  return `<a class="nrow" href="${esc(x.link || "#")}" target="_blank" rel="noopener">
    <div class="n1">${withSym ? `<b>${esc(x.s)}</b>` : ""}<span class="tag ${impCls(x)}">${esc(x.label)}</span>${x.sev >= 3 ? `<span class="tag warn">önem yüksek</span>` : ""}<span class="nt">${esc(ageH(x.t))} · ${esc(x.src)}</span></div>
    <div class="n2">${esc(x.title)}</div>${x.why ? `<div class="n3">${esc(x.why)}</div>` : ""}</a>`;
}
function newsSection(m) {
  if (!NEWS || !NEWS.gen) return `<div class="note">Risk haberleri henüz kurulmadı. Kurulum için README'deki "Risk haberleri" bölümüne bak.</div>`;
  const nl = NEWS.list.filter(x => x.m === m && Date.parse(x.t) >= Date.now() - 3 * 864e5);
  return `<div class="sec"><h2>Risk haberleri · son 3 gün</h2>${nl.length ? nl.slice(0, 12).map(x => newsRow(x)).join("") : `<div class="nt">Son 3 günde önemli bir haber yok.</div>`}
    <div class="nt nfoot">İzleme listen ve sinyal veren semboller 30 dakikada bir taranır · son tarama ${esc(ageH(NEWS.gen))}. Bunlar al-sat sinyali değil, risk uyarısıdır.</div></div>`;
}

const fmtBeta = v => `${v < 0 ? "−" : ""}${Math.abs(v).toFixed(1).replace(".", ",")}`;
function slParts(cx, m, withLead = true) {
  // sektör / lider korelasyonu (ctx.sl) → kısa parçalar
  const sl = cx && cx.sl; if (!sl) return [];
  const p = [], nm = m === "crypto" ? (sl.sec || (sl.mkt ? "" : "")) : secName(sl.sec);
  if (sl.ref) p.push(`${esc(sl.ref[0].replace(".IS", ""))} ile <b class="${corrCls(sl.ref[1])}">${fmtCorr(sl.ref[1])}</b>${sl.ref[2] != null ? ` (beta ${fmtBeta(sl.ref[2])})` : ""}`);
  if (withLead && sl.lead && sl.lead.length) p.push(`${m === "crypto" ? (sl.sec ? `${esc(sl.sec)} liderleri` : "Liderler") : "Liderler"}: ${sl.lead.map(([s2, c]) => `${esc(s2)} <b class="${corrCls(c)}">${fmtCorr(c)}</b>`).join(" · ")}`);
  else if (sl.avg != null) p.push(`liderlerle ort. <b class="${corrCls(sl.avg)}">${fmtCorr(sl.avg)}</b>`);
  if (sl.mkt && sl.mkt.length) p.push(sl.mkt.map(([b, c]) => `${esc(b)} <b class="${corrCls(c)}">${fmtCorr(c)}</b>`).join(" · "));
  if (sl.ref && sl.ref[3] != null) p.push(`3 ayda sektörüne göre <b class="${mvCls(sl.ref[3])}">${pct(sl.ref[3])}</b>`);
  return p.length ? [{ head: m === "crypto" ? (sl.sec ? `Grup: ${esc(sl.sec)}` : "Kripto piyasası") : `Sektör: ${esc(nm || "?")}`, p }] : [];
}

function divHTML(ds, wsyms) {
  // listenin çeşitliliği: kendi içi korelasyon (sunucu) + ortalama etken duyarlılığı (ctx.fx)
  const d = ds && ds.wdiv;
  const fx = {};
  for (const s of wsyms) { const f = ctxOf(ds, s).fx; if (!f) continue; for (const k in f) (fx[k] = fx[k] || []).push(f[k][0]); }
  const avg = Object.entries(fx).filter(([, v]) => v.length >= 2).map(([k, v]) => [k, v.reduce((a, b) => a + b, 0) / v.length]);
  if (!d && !avg.length) return "";
  let h = `<div class="sec"><h2>Listenin çeşitliliği</h2>`;
  if (d) {
    const hi = d.avg >= 0.5, mid = d.avg >= 0.3;
    h += `<div class="m2">${d.n} sembol, kendi aralarında haftalık getirilerde ortalama <b class="${hi ? "neg" : mid ? "" : "pos"}">${fmtCorr(d.avg)}</b> korelasyonla hareket ediyor (son 1 yıl). Risk açısından bu, yaklaşık <b>${String(d.neff).replace(".", ",")}</b> bağımsız hisseye eşdeğer.</div>`;
    if (hi) h += `<div class="warnbox">⚠ Hisselerin çoğu birlikte yükselip birlikte düşüyor. Liste uzun ama çeşitlendirme düşük; bir düşüşte hepsi aynı anda etkilenebilir.</div>`;
    if (d.top && d.top.length) h += `<div class="m2">En çok birlikte hareket edenler: ${d.top.slice(0, 3).map(([a, b, c]) => `${esc(symOf(a))}–${esc(symOf(b))} <b>${fmtCorr(c)}</b>`).join(" · ")}</div>`;
  }
  if (avg.length) {
    h += `<div class="mxh">Ortalama duyarlılık (1 yıl)</div><div class="cbars">${avg.map(([k, c]) =>
      `<div class="cb"><span>${esc(FX_NAME[k] || k)}</span><div class="cbt"><i style="${c >= 0 ? `left:50%;width:${c * 50}%` : `right:50%;width:${-c * 50}%`}" class="${c >= 0 ? "p" : "n"}"></i></div><b class="${corrCls(c)}">${fmtCorr(c)}</b></div>`).join("")}</div>`;
    const t = avg.find(([k]) => k === "^TNX"), dl = avg.find(([k]) => k === "DX-Y.NYB"), oil = avg.find(([k]) => k === "CL=F");
    const notes = [];
    if (t && t[1] <= -0.25) notes.push("Listen faiz artışlarında zayıflama eğiliminde (10Y faizle ters ilişki).");
    if (t && t[1] >= 0.25) notes.push("Listen faiz yükselirken güçlenme eğiliminde (bankalar, enerji gibi).");
    if (dl && dl[1] <= -0.25) notes.push("Güçlü dolar listene baskı yapıyor.");
    if (oil && Math.abs(oil[1]) >= 0.3) notes.push(`Liste petrol fiyatıyla ${oil[1] > 0 ? "birlikte" : "ters"} hareket ediyor.`);
    if (notes.length) h += `<div class="m2">${notes.join(" ")}</div>`;
  }
  return h + `</div>`;
}

function watchTags(ds, row, tf) {
  const cx = ctxOf(ds, row.s), t = cx.t || [], tags = [], tn = trendName(tf, ds), sn = shortName(tf, ds);
  const nt = newsTag(UI.market, row.s);
  if (nt) tags.push(nt);
  if (t[0] === 1) tags.push(`<span class="tag ok">${tn} üstünde ${pct(t[1], 0)}</span>`);
  else if (t[0] === 0) tags.push(`<span class="tag warn">${tn} altında ${pct(t[1], 0)}</span>`);
  if (t[4] && t[5] != null && t[5] <= 30) tags.push(`<span class="tag ${t[4] === "G" ? "ok" : "warn"}">${t[4] === "G" ? "Altın" : "Ölüm"} kesişimi · ${agoTxt(t[5])}</span>`);
  const ed = UI.market === "crypto" ? null : daysTo(cx.er);
  if (ed != null && ed >= 0 && ed <= Math.max(+CFG.risk.earnDays, 0)) tags.push(`<span class="tag warn">Bilanço ${ed === 0 ? "bugün" : ed === 1 ? "yarın" : `${ed} gün`}</span>`);
  if (cx.sec && UI.market !== "crypto") tags.push(`<span class="tag sector">${esc(secName(cx.sec))}</span>`);
  const p = [];
  if (cx.hi != null && cx.hi < -0.5) p.push(`52h zirveden <b>${pct(cx.hi, 0)}</b>`);
  if (t[2] != null && t[3] != null) p.push(`${sn} <b>${fmtPx(t[2])}</b> · ${tn} <b>${fmtPx(t[3])}</b>`);
  if (ed != null && ed > +CFG.risk.earnDays && ed <= 90) p.push(`bilanço ${esc(fmtDay(cx.er))}`);
  const sp = slParts(cx, UI.market, false)[0];
  const sline = sp ? `<div class="meta">${sp.head} · ${sp.p.join(" · ")}</div>` : "";
  return { tags, line: (p.length ? `<div class="meta">${p.join(" · ")}</div>` : "") + sline };
}

// ------------------------------------------------------------ ortak render
async function render(sub = true) {
  render.sub = sub;
  document.querySelectorAll("#segMarket button").forEach(b => b.classList.toggle("on", b.dataset.v === UI.market));
  document.querySelectorAll("#tabbar button").forEach(b => b.classList.toggle("on", b.dataset.v === UI.tab));
  updateHeader();
  if (sub) renderSub();
  if (!window.__rendering) window.__rendering = 0;
  const token = ++window.__rendering;
  if (!$("#main").innerHTML) $("#main").innerHTML = `<div class="empty">Yükleniyor…</div>`;
  await loadNews();
  if (UI.tab === "signals") await renderSignals();
  else if (UI.tab === "lists") await renderLists();
  else if (UI.tab === "perf") await renderPerf();
  else if (UI.tab === "macro") await renderMacro();
  else if (UI.tab === "regime") await renderRegime();
  else await renderWatch();
  if (token !== window.__rendering) return;
}
function describeRule() {
  const t = [];
  if (CFG.st.on) t.push(`Supertrend(${CFG.st.atr}, ${CFG.st.mult})`);
  if (CFG.ema.on) t.push(`EMA ${CFG.ema.fast}/${CFG.ema.slow}`);
  if (CFG.macd.on) t.push(`MACD ${CFG.macd.fast}/${CFG.macd.slow}/${CFG.macd.sig}`);
  if (CFG.wtx.on) t.push(`WT kesişimi`);
  if (!t.length) return "Hiç tetikleyici seçili değil. Ayarlardan en az birini aç.";
  const r = CFG.rsi.role === "off" ? "RSI kapalı" : CFG.rsi.role === "require" ? "RSI teyidi zorunlu" : "RSI teyidi güçlü/zayıf ayırır";
  return `Kural: ${t.join(CFG.combine === "all" ? " ve " : " veya ")} · ${r}.`;
}

// ------------------------------------------------------------ grafik
let chart = null;
async function openChart(x) {
  const r = x.row, ds = DS[`${x.m}_${x.tf}`];
  $("#chartView").classList.remove("hidden");
  $("#cSym").textContent = symOf(r.s);
  const zoneTxt = r.st ? ` · ${r.zl} · ${r.st === "active" ? `bölgede ${r.biz} bar` : `çıktı ${r.bse} bar önce`}` : "";
  $("#cSub").textContent = `${TF_LABEL[x.tf]}${zoneTxt}${ds && ds.live && x.tf === "4h" ? " · son bar canlı" : ""}`;
  $("#cTv").href = "https://www.tradingview.com/chart/?symbol=" + encodeURIComponent(r.tv) + (x.tf === "4h" ? "&interval=240" : x.tf === "weekly" ? "&interval=W" : "&interval=D");
  const box = $("#chartBox"); box.innerHTML = `<div id="ohlc"></div>`;
  let b;
  try { b = await getJSON(`data/bars/${x.m}_${x.tf}/${safe(r.s)}.json`); }
  catch { b = ds.bars[r.s]; }
  drawChart(box, b, ds, x.tf, x);
}
const fmtTime = (sec, intra) => new Date(sec * 1000).toLocaleString("tr-TR", Object.assign(
  { timeZone: "UTC", day: "2-digit", month: "short", year: "2-digit" }, intra ? { hour: "2-digit", minute: "2-digit" } : {}));
function drawChart(box, b, ds, tf, x = {}) {
  if (chart) { chart.remove(); chart = null; }
  const css = getComputedStyle(document.documentElement);
  const C = k => css.getPropertyValue(k).trim();
  const wt = (ds && ds.wt) || (META && META.wt);
  const R = analyze(b, CFG, wt);
  const intra = b.u === "s";
  const T = b.t.map(d => intra ? d : d * 86400);
  const LW = window.LightweightCharts;
  chart = LW.createChart(box, {
    autoSize: true,
    layout: { background: { color: C("--bg") }, textColor: C("--muted"), fontFamily: C("--font-num"), fontSize: 11,
              panes: { separatorColor: C("--line"), separatorHoverColor: C("--raise") } },
    grid: { vertLines: { color: "rgba(38,48,60,.45)" }, horzLines: { color: "rgba(38,48,60,.45)" } },
    rightPriceScale: { borderColor: C("--line") },
    timeScale: { borderColor: C("--line"), rightOffset: 4, barSpacing: 6, timeVisible: intra, secondsVisible: false },
    crosshair: { mode: 0 },
    localization: { locale: "tr-TR" },
  });
  const bull = C("--bull"), bear = C("--bear"), acc = C("--accent");
  // Rejim sekmesinden açıldıysa: arka plan rejime göre renkli (Ichimoku bulutu gibi bantlar)
  const rgOn = !!(x && x.rgChart && b.rg && b.rg.length === T.length);
  if (rgOn) {
    // her kesintisiz dönem (segment) ayrı bir alan; bir sonraki segmentin ilk barına kadar uzar ki bantlar birleşsin
    const RGC = { "1": "rgba(38,176,122,.17)", "-1": "rgba(236,91,86,.17)", "0": "rgba(154,164,178,.17)" }, rg = b.rg;
    let st = 0;
    for (let i = 1; i <= rg.length; i++) {
      if (i < rg.length && rg[i] === rg[st]) continue;
      const v = rg[st];
      if (RGC[v]) {
        const a = chart.addSeries(LW.AreaSeries, { priceScaleId: "rgbg", lineColor: "rgba(0,0,0,0)", lineWidth: 1, topColor: RGC[v], bottomColor: RGC[v],
          priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
          autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 1 } }) }, 0);
        const end = Math.min(i, rg.length - 1);
        a.setData(T.slice(st, end + 1).map(t => ({ time: t, value: 1 })));
      }
      st = i;
    }
    chart.priceScale("rgbg").applyOptions({ scaleMargins: { top: 0, bottom: 0 }, visible: false });
  }
  const candle = chart.addSeries(LW.CandlestickSeries, {
    upColor: bull, downColor: bear, borderUpColor: bull, borderDownColor: bear, wickUpColor: bull, wickDownColor: bear,
    priceLineVisible: true, priceLineStyle: 2,
  });
  candle.setData(T.map((t, i) => ({ time: t, open: b.o[i], high: b.h[i], low: b.l[i], close: b.c[i] })));
  const line = (data, color, w = 1.5, pane = 0, extra = {}) => {
    const s = chart.addSeries(LW.LineSeries, { color, lineWidth: w, priceLineVisible: false, lastValueVisible: false,
      crosshairMarkerVisible: false, ...extra }, pane);
    s.setData(data); return s;
  };
  const pts = (arr, ok = () => true) => T.map((t, i) => (!isNaN(arr[i]) && ok(i)) ? { time: t, value: arr[i] } : { time: t });
  if (R.st) {
    const d = R.st.dir;   // tek çizgi, yön değişen yerde kopukluk (TradingView gibi)
    line(T.map((t, i) => isNaN(R.st.line[i]) ? { time: t } : { time: t, value: R.st.line[i],
      color: i < d.length - 1 && d[i + 1] !== d[i] && d[i] !== 0 ? "rgba(0,0,0,0)" : d[i] === 1 ? bull : bear }), bull, 1.5);
  }
  if (R.ef) { line(pts(R.ef), acc, 1.2); line(pts(R.es), "#6aa6f8", 1.2); }
  // trend ortalamaları (50/200 gün, haftalıkta 10/40 hafta)
  const [tls, tll] = (ds && ds.trend_len) || [50, 200];
  const smaS = window.WTI.sma(b.c, tls), smaL = window.WTI.sma(b.c, tll);
  const hasS = smaS.some(v => !isNaN(v)), hasL = smaL.some(v => !isNaN(v));
  if (hasS) line(pts(smaS), "rgba(200,206,214,.55)", 1, 0, { lineStyle: 2 });
  if (hasL) line(pts(smaL), "#e4e8ee", 2);
  // ATR stopu (sadece sinyal kartından açıldıysa)
  const rk = x && x.rk;
  if (rk && rk.stop) candle.createPriceLine({ price: rk.stop.px, color: bear, lineWidth: 1, lineStyle: 0, axisLabelVisible: true, title: "Stop" });

  // sinyal okları: sinyalin başladığı (veya zayıftan güçlüye döndüğü) bar
  const markers = [];
  for (const dir of ["BULL", "BEAR"]) {
    const allowed = dir === "BULL" ? (i => R.nearOS[i] || (CFG.obBull && R.nearOB[i]))
                                   : (i => R.nearOB[i] || (CFG.osBear && R.nearOS[i]));
    let prev = null;
    for (let i = 30; i < R.L; i++) {
      const sg = allowed(i) ? R.signalAt(i, dir) : null;
      const lvl = sg ? (sg.strength === "WEAK" ? 1 : 2) : 0, pl = prev ? (prev.strength === "WEAK" ? 1 : 2) : 0;
      if (lvl > pl) {
        const strong = lvl === 2;
        markers.push({ time: T[i], position: dir === "BULL" ? "belowBar" : "aboveBar",
          color: strong ? (dir === "BULL" ? bull : bear) : "#9aa5b4",
          shape: strong ? (dir === "BULL" ? "arrowUp" : "arrowDown") : "circle", size: strong ? 1.3 : 0.8 });
      }
      prev = sg;
    }
  }
  markers.sort((a, b) => a.time - b.time);
  LW.createSeriesMarkers(candle, markers);

  // WT alpha paneli (TradingView: WT1 yeşil, WT2 kırmızı)
  let pane = 1;
  const w1 = line(pts(R.wt.wt1), bull, 1.6, pane, { lastValueVisible: true });
  line(pts(R.wt.wt2), "rgba(236,91,86,.85)", 1.2, pane);
  for (const [v, c] of [[wt.ob_level2, bear], [wt.ob_level1, "rgba(236,91,86,.5)"], [0, C("--line")],
                        [wt.os_level1, "rgba(38,176,122,.5)"], [wt.os_level2, bull]])
    w1.createPriceLine({ price: +v, color: c, lineWidth: 1, lineStyle: 2, axisLabelVisible: v !== 0, title: "" });
  const dots = [];
  for (let i = 1; i < R.L; i++) {
    if (R.wtxUp[i] || R.wtxDn[i]) dots.push({ time: T[i], position: "inBar", color: "#f5d90a", shape: "circle", size: 1.4 });
    else if (R.wtxAll[i]) dots.push({ time: T[i], position: "inBar", color: R.wt.wt1[i] > R.wt.wt2[i] ? bull : bear, shape: "circle", size: 0.5 });
  }
  LW.createSeriesMarkers(w1, dots);
  const panes = [[pane, 120]];
  if (CFG.rsi.role !== "off") {
    pane++;
    const rs = line(pts(R.rsi), "#c79bf2", 1.4, pane, { lastValueVisible: true });
    for (const v of [70, 50, 30]) rs.createPriceLine({ price: v, color: v === 50 ? C("--muted") : C("--line"), lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: "" });
    panes.push([pane, 80]);
  }
  if (R.macd) {
    pane++;
    const h = chart.addSeries(LW.HistogramSeries, { priceLineVisible: false, lastValueVisible: false }, pane);
    h.setData(T.map((t, i) => { const v = R.macd.m[i] - R.macd.sig[i]; return isNaN(v) ? { time: t } : { time: t, value: v, color: v >= 0 ? "rgba(38,176,122,.6)" : "rgba(236,91,86,.6)" }; }));
    line(pts(R.macd.m), "#6aa6f8", 1.2, pane); line(pts(R.macd.sig), acc, 1.2, pane);
    panes.push([pane, 80]);
  }
  requestAnimationFrame(() => { const ps = chart.panes(); for (const [i, hgt] of panes) if (ps[i]) ps[i].setHeight(hgt); });
  chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, R.L - (innerWidth < 500 ? 90 : 160)), to: R.L + 3 });

  // bar bilgisi: parmağını/fareyi grafikte gezdir
  const idxOf = new Map(T.map((t, i) => [t, i]));
  const ohlc = box.querySelector("#ohlc");
  const show = i => {
    const p = i > 0 ? b.c[i - 1] : b.o[i], ch = (b.c[i] - p) / p * 100;
    const f = v => fmtPx(v);
    ohlc.innerHTML = `${fmtTime(T[i], intra)}${i === R.L - 1 && ds && ds.live && intra ? " · canlı" : ""}<br>
      A <b>${f(b.o[i])}</b> Y <b>${f(b.h[i])}</b> D <b>${f(b.l[i])}</b> K <b>${f(b.c[i])}</b> <span class="${ch >= 0 ? "up" : "dn"}">${ch >= 0 ? "+" : ""}${ch.toFixed(2)}%</span><br>
      WT1 <b>${isNaN(R.wt.wt1[i]) ? "–" : R.wt.wt1[i].toFixed(1)}</b> WT2 <b>${isNaN(R.wt.wt2[i]) ? "–" : R.wt.wt2[i].toFixed(1)}</b>${R.rsi ? ` RSI <b>${isNaN(R.rsi[i]) ? "–" : R.rsi[i].toFixed(1)}</b>` : ""}`;
  };
  show(R.L - 1);
  chart.subscribeCrosshairMove(p => { const i = p && p.time != null ? idxOf.get(p.time) : undefined; show(i == null ? R.L - 1 : i); });

  const lg = [`<span><i class="tri-up"></i> güçlü yükseliş</span>`, `<span><i class="tri-dn"></i> güçlü düşüş</span>`,
    `<span><i class="dot" style="background:#9aa5b4"></i> zayıf</span>`, `<span><i class="dot" style="background:#f5d90a"></i> WT bölge içi kesişim</span>`];
  if (R.st) lg.push(`<span><i class="sw" style="background:${bull}"></i><i class="sw" style="background:${bear}"></i> Supertrend</span>`);
  if (R.ef) lg.push(`<span><i class="sw" style="background:${acc}"></i> EMA${CFG.ema.fast}</span><span><i class="sw" style="background:#6aa6f8"></i> EMA${CFG.ema.slow}</span>`);
  if (hasS) lg.push(`<span><i class="sw" style="background:rgba(200,206,214,.55)"></i> ${shortName(tf, ds)} ort.</span>`);
  if (hasL) lg.push(`<span><i class="sw" style="background:#e4e8ee"></i> ${trendName(tf, ds)} ort.</span>`);
  if (rk && rk.stop) lg.push(`<span><i class="sw" style="background:${bear}"></i> Stop ${fmtPx(rk.stop.px)}</span>`);
  let rgInfo = "";
  if (rgOn) {
    lg.unshift(`<span><i class="sw rgsw" style="background:rgba(38,176,122,.55)"></i> yükselen</span><span><i class="sw rgsw" style="background:rgba(236,91,86,.55)"></i> düşen</span><span><i class="sw rgsw" style="background:rgba(154,164,178,.55)"></i> yatay</span><span><i class="sw rgsw" style="background:transparent;border:1px solid var(--line)"></i> geçiş</span>`);
    const NM = { "1": "yükselen", "0": "yatay", "-1": "düşen", "9": "geçiş" }, rg = b.rg, ch = [];
    for (let i = 1; i < rg.length; i++) if (rg[i] !== rg[i - 1]) ch.push(i);
    const cur = rg[rg.length - 1], last = ch.length ? ch[ch.length - 1] : 0;
    const days = rg.length - last, D = i => esc(fmtTime(T[i], intra));
    // kısa kesintileri (5 işlem gününden az) atlayarak asıl başlangıç
    let s0 = last;
    while (s0 > 0) {
      let j = s0 - 1; const pv = rg[j]; while (j > 0 && rg[j - 1] === pv) j--;
      if (pv !== cur && s0 - j < 5 && j > 0 && rg[j - 1] === cur) { s0 = j - 1; while (s0 > 0 && rg[s0 - 1] === cur) s0--; } else break;
    }
    const realTxt = s0 < last ? ` Arada kısa kesintiler oldu; ${NM[cur]} asıl ${D(s0)} tarihinde başladı (${rg.length - s0} işlem günü).` : "";
    rgInfo = `<div class="cinfo"><b>Durum:</b> şu an <b>${NM[cur]}</b>${ch.length ? `, ${D(last)} tarihinden beri (${days} işlem günü; önce ${NM[rg[last - 1]]}).${realTxt}` : ` (grafikteki dönemin tamamında).`} Grafikteki 400 günde ${ch.length} kez durum değişti.</div>`;
  }
  const cx = ctxOf(ds, x && x.row ? x.row.s : ""), info = [];
  if (cx.sec) info.push(esc(secName(cx.sec)));
  if (x && x.m !== "crypto" && x.row) { const ed = daysTo(cx.er); info.push(cx.er && ed >= 0 ? `Bilanço ${esc(fmtDay(cx.er))} (${ed === 0 ? "bugün" : `${ed} gün`})` : "Bilanço tarihi bilinmiyor"); }
  if (cx.t && cx.t[4]) info.push(`${cx.t[4] === "G" ? "Altın" : "Ölüm"} kesişimi${cx.t[5] != null ? ` ${agoTxt(cx.t[5])}` : ""}`);
  if (cx.hi != null) info.push(`52h zirveden ${pct(cx.hi, 0)}`);
  const slp = slParts(cx, (x && x.m) || UI.market)[0];
  const fxl = cx.fx ? Object.entries(cx.fx).map(([k, v]) => `${esc(FX_NAME[k] || k)} <b class="${corrCls(v[0])}">${fmtCorr(v[0])}</b>${k === "SPY" && v[1] != null ? ` (beta ${fmtBeta(v[1])})` : ""}`) : [];
  const cn = x && x.row ? newsFor(x.m || UI.market, x.row.s, 7) : [];
  $("#chartInfo").innerHTML = `<div class="legend">${lg.join("")}</div>${rgInfo}${info.length ? `<div class="cinfo">${info.join(" · ")}</div>` : ""}${fxl.length ? `<div class="cinfo">Korelasyon (1 yıl, haftalık): ${fxl.join(" · ")}</div>` : ""}${slp ? `<div class="cinfo">${slp.head} (6 ay, günlük): ${slp.p.join(" · ")}</div>` : ""}${cn.length ? `<div class="cnews">${cn.slice(0, 5).map(n => newsRow(n, false)).join("")}</div>` : ""}
    <div>Bar fiyatlarını görmek için parmağını grafikte gezdir. Oklar yalnızca WT bölgesindeyken ya da çıktıktan sonraki ${wt.keep_after_exit} bar içinde gösterilir.</div>`;
}

// ------------------------------------------------------------ ayarlar
const GH = Object.assign({ owner: "", repo: "", token: "" }, store.get("wt_gh", {}));
(function guessRepo() {
  if (!GH.owner && /\.github\.io$/.test(location.hostname)) {
    GH.owner = location.hostname.split(".")[0];
    GH.repo = location.pathname.split("/").filter(Boolean)[0] || `${GH.owner}.github.io`;
  }
})();
function numIn(id, label, val, step = 1) {
  return `<label>${label}<input id="${id}" type="number" inputmode="decimal" step="${step}" value="${val}"></label>`;
}
function toggle(id, on) { return `<span class="sw-toggle"><input type="checkbox" id="${id}" ${on ? "checked" : ""}><span></span></span>`; }
function sel(id, label, val, opts) {
  return `<label>${label}<select id="${id}">${opts.map(([v, t]) => `<option value="${v}" ${v === val ? "selected" : ""}>${t}</option>`).join("")}</select></label>`;
}
function renderSettings() {
  const wt = (META && META.wt) || {};
  $("#form").innerHTML = `
  <section class="sec"><h2>Kırılım tetikleyicileri</h2>
    <div class="opt"><div class="hd"><label for="st_on">Supertrend<small>Yön değişimi</small></label>${toggle("st_on", CFG.st.on)}</div>
      <div class="params">${numIn("st_atr", "ATR periyodu", CFG.st.atr)}${numIn("st_mult", "Çarpan", CFG.st.mult, 0.1)}</div></div>
    <div class="opt"><div class="hd"><label for="ema_on">EMA kesişimi<small>Hızlı EMA yavaşı keser</small></label>${toggle("ema_on", CFG.ema.on)}</div>
      <div class="params">${numIn("ema_fast", "Hızlı", CFG.ema.fast)}${numIn("ema_slow", "Yavaş", CFG.ema.slow)}</div></div>
    <div class="opt"><div class="hd"><label for="macd_on">MACD kesişimi<small>MACD sinyal çizgisini keser</small></label>${toggle("macd_on", CFG.macd.on)}</div>
      <div class="params">${numIn("macd_fast", "Hızlı", CFG.macd.fast)}${numIn("macd_slow", "Yavaş", CFG.macd.slow)}${numIn("macd_sig", "Sinyal", CFG.macd.sig)}</div></div>
    <div class="opt"><div class="hd"><label for="wtx_on">WT alpha kesişimi<small>Oversold'da WT1 WT2'yi yukarı, overbought'ta aşağı keser</small></label>${toggle("wtx_on", CFG.wtx.on)}</div>
      <div class="params">${numIn("wtx_lb", "Son kaç bar", CFG.wtx.lookback)}</div></div>
    <div class="opt"><div class="params">
      ${sel("combine", "Birden fazla açıksa", CFG.combine, [["any", "Herhangi"], ["all", "Hepsi"]])}
      ${numIn("lookback", "Son kaç bar (ST/EMA/MACD)", CFG.lookback)}</div></div>
  </section>
  <section class="sec"><h2>RSI teyidi</h2>
    <div class="status">Ayırıcı: RSI teyidi olan sinyal GÜÇLÜ, olmayan ZAYIF sayılır. Zorunlu: teyitsiz sinyaller gizlenir. Kesişim: yükselişte RSI 30 veya 50'yi yukarı keser, düşüşte 70 veya 50'yi aşağı keser. Seviye: RSI 50'nin üstünde (yükseliş) veya altında (düşüş).</div>
    <div class="params">
      ${sel("rsi_role", "Rol", CFG.rsi.role, [["confirm", "Ayırıcı"], ["require", "Zorunlu"], ["off", "Kapalı"]])}
      ${sel("rsi_mode", "Koşul", CFG.rsi.mode, [["cross", "Kesişim"], ["level", "Seviye"]])}
      ${numIn("rsi_len", "Periyot", CFG.rsi.len)}${numIn("rsi_lb", "Son kaç bar", CFG.rsiLookback)}</div>
  </section>
  <section class="sec"><h2>Yön</h2>
    <div class="opt"><div class="hd"><label for="obBull">Overbought'ta yükseliş devamı<small>OB listesinde yükseliş kırılımlarını da göster</small></label>${toggle("obBull", CFG.obBull)}</div></div>
    <div class="opt"><div class="hd"><label for="osBear">Oversold'da düşüş devamı<small>OS listesinde düşüş kırılımlarını da göster</small></label>${toggle("osBear", CFG.osBear)}</div></div>
    <button class="btn" id="btnReset">Kırılım ayarlarını varsayılana döndür</button>
  </section>
  <section class="sec"><h2>Risk filtreleri</h2>
    <div class="status">Bu ayarlar sinyali değiştirmez; düşen bir hisseye "ucuzladı" diye girmeyi zorlaştırır. Etiket: sadece gösterir. Puan düşür: sinyal listede kalır ama aşağı iner. Gizle: listeden çıkarır.</div>
    <div class="params">
      ${sel("rk_trend", "Uzun ortalamanın ters tarafı", CFG.risk.trend, [["label", "Etiket"], ["penalize", "Puan düşür"], ["hide", "Gizle"]])}
      ${sel("rk_earn", "Yaklaşan bilanço", CFG.risk.earn, [["label", "Etiket"], ["penalize", "Puan düşür"], ["hide", "Gizle"]])}
      ${numIn("rk_ed", "Bilanço uyarısı (gün)", CFG.risk.earnDays)}
      ${numIn("rk_atr", "Stop (ATR çarpanı)", CFG.risk.atrMult, 0.1)}</div>
    <div class="opt"><div class="hd"><label for="rk_regime">Piyasa durumunu puana kat<small>Endeksler düşüş trendindeyken yükseliş sinyallerinin puanı 10 düşer (düşüşte tersi)</small></label>${toggle("rk_regime", CFG.risk.regime)}</div></div>
  </section>
  <section class="sec"><h2><span class="main">WT alpha</span> · ana gösterge</h2>
    <div class="status">Bu ayarlar listeleri belirler. Değişiklik GitHub'daki tarayıcıya kaydedilir ve tüm piyasalar yeniden taranır (10–20 dk).</div>
    <div class="params">
      ${numIn("wt_n1", "Channel (n1)", wt.n1 ?? 10)}${numIn("wt_n2", "Average (n2)", wt.n2 ?? 21)}${numIn("wt_sig", "Sinyal SMA", wt.signal ?? 4)}
      ${numIn("wt_os1", "OS1 bandı", wt.os_level1 ?? -45)}${numIn("wt_os2", "OS2 bandı", wt.os_level2 ?? -55)}
      ${numIn("wt_ob1", "OB1 bandı", wt.ob_level1 ?? 45)}${numIn("wt_ob2", "OB2 bandı", wt.ob_level2 ?? 55)}
      ${numIn("wt_keep", "Çıkıştan sonra tut (bar)", wt.keep_after_exit ?? 10)}</div>
    <label class="wide">GitHub kullanıcı adı<input id="gh_owner" value="${esc(GH.owner)}" autocapitalize="none" autocomplete="off"></label>
    <label class="wide">Repo adı<input id="gh_repo" value="${esc(GH.repo)}" autocapitalize="none" autocomplete="off"></label>
    <label class="wide">GitHub token (sadece bu cihazda saklanır)<input id="gh_token" type="password" value="${esc(GH.token)}" autocomplete="off" placeholder="github_pat_…"></label>
    <button class="btn primary" id="btnWt" ${window.DEMO ? "disabled" : ""}>Kaydet ve yeniden tara</button>
    <button class="btn" id="btnRun" ${window.DEMO ? "disabled" : ""}>Sadece yeniden tara</button>
    <div class="status" id="ghStatus">${window.DEMO ? "Demo modunda GitHub bağlantısı kapalı." : ""}</div>
  </section>`;
  if (!window.DEMO && GH.token) ghLastRun();
}
function readSettings() {
  const v = id => document.getElementById(id);
  const n = (id, d, min = 1) => { const x = parseFloat(v(id).value); return isFinite(x) && x >= min ? x : d; };
  CFG = {
    st: { on: v("st_on").checked, atr: n("st_atr", 10), mult: n("st_mult", 3, 0.1) },
    ema: { on: v("ema_on").checked, fast: n("ema_fast", 5), slow: n("ema_slow", 12) },
    macd: { on: v("macd_on").checked, fast: n("macd_fast", 12), slow: n("macd_slow", 26), sig: n("macd_sig", 9) },
    wtx: { on: v("wtx_on").checked, lookback: n("wtx_lb", 3) },
    combine: v("combine").value,
    rsi: { role: v("rsi_role").value, mode: v("rsi_mode").value, len: n("rsi_len", 14, 2) },
    lookback: n("lookback", 2), rsiLookback: n("rsi_lb", 3),
    obBull: v("obBull").checked, osBear: v("osBear").checked,
    risk: { v: 2, trend: v("rk_trend").value, earn: v("rk_earn").value, earnDays: n("rk_ed", 7, 0),
            atrMult: n("rk_atr", 2, 0.1), regime: v("rk_regime").checked },
  };
  store.set("wt_cfg", CFG);
  GH.owner = v("gh_owner").value.trim(); GH.repo = v("gh_repo").value.trim(); GH.token = v("gh_token").value.trim();
  store.set("wt_gh", GH);
}

// GitHub API
async function gh(path, opt = {}) {
  const r = await fetch("https://api.github.com" + path, { ...opt, headers: {
    Authorization: "Bearer " + GH.token, Accept: "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
    ...(opt.body ? { "Content-Type": "application/json" } : {}) } });
  if (!r.ok && r.status !== 204) {
    let m = ""; try { m = (await r.json()).message; } catch {}
    throw new Error(`${r.status} ${m}`);
  }
  return r.status === 204 ? null : r.json();
}
function ghStatus(t, cls = "") { const e = $("#ghStatus"); if (e) { e.textContent = t; e.className = "status " + cls; } }
async function ghDispatch(market = "all", tf = "all") {
  const repo = await gh(`/repos/${GH.owner}/${GH.repo}`);
  await gh(`/repos/${GH.owner}/${GH.repo}/actions/workflows/scan.yml/dispatches`,
    { method: "POST", body: JSON.stringify({ ref: repo.default_branch, inputs: { market, tf } }) });
}
async function ghPutJSON(file, obj, message) {
  const path = `/repos/${GH.owner}/${GH.repo}/contents/${file}`;
  let sha; try { sha = (await gh(path)).sha; } catch {}
  await gh(path, { method: "PUT", body: JSON.stringify({ message, content: b64(JSON.stringify(obj, null, 2) + "\n"), sha }) });
}
async function saveWatch() {
  const st = t => { const e = $("#wStatus"); if (e) e.textContent = t; };
  if (!GH.owner || !GH.repo || !GH.token) { st("Kaydetmek için Ayarlar'da GitHub kullanıcı adı, repo ve token gir."); return; }
  st("Kaydediliyor…");
  try {
    await ghPutJSON("my_symbols.json", WATCH.edit, "İzleme listesi uygulamadan güncellendi");
    await ghDispatch(UI.market, "all");
    WATCH.saved = clone(WATCH.edit); store.set("wt_watch_edit", {});
    if (META) META.watch = clone(WATCH.saved);
    toast("Kaydedildi, tarama başladı");
    render();
  } catch (e) { st("Hata: " + e.message + " (token yetkilerini kontrol et)"); }
}
async function ghLastRun() {
  try {
    const r = await gh(`/repos/${GH.owner}/${GH.repo}/actions/workflows/scan.yml/runs?per_page=1`);
    const run = r.workflow_runs && r.workflow_runs[0];
    if (run) ghStatus(`Son tarama: ${new Date(run.created_at).toLocaleString("tr-TR")} · ${run.status === "completed" ? (run.conclusion === "success" ? "başarılı" : "hata: " + run.conclusion) : "çalışıyor…"}`,
      run.conclusion === "success" ? "ok" : run.conclusion && run.conclusion !== "success" ? "err" : "");
  } catch (e) { ghStatus("GitHub'a bağlanılamadı: " + e.message, "err"); }
}
function readWt() {
  const g = id => parseFloat(document.getElementById(id).value);
  const p = { n1: g("wt_n1"), n2: g("wt_n2"), signal: g("wt_sig"), os_level1: g("wt_os1"), os_level2: g("wt_os2"),
              ob_level1: g("wt_ob1"), ob_level2: g("wt_ob2"), keep_after_exit: g("wt_keep") };
  if (Object.values(p).some(x => !isFinite(x))) throw new Error("Tüm WT alanları sayı olmalı.");
  for (const k of ["n1", "n2", "signal"]) if (p[k] < 1 || p[k] % 1) throw new Error(`${k} pozitif tam sayı olmalı.`);
  if (!(p.os_level2 <= p.os_level1 && p.os_level1 < 0)) throw new Error("OS bantları: OS2 ≤ OS1 < 0 olmalı.");
  if (!(p.ob_level2 >= p.ob_level1 && p.ob_level1 > 0)) throw new Error("OB bantları: OB2 ≥ OB1 > 0 olmalı.");
  if (p.keep_after_exit < 0 || p.keep_after_exit % 1) throw new Error("Tutma süresi 0 veya pozitif tam sayı olmalı.");
  return p;
}
const b64 = s => btoa(unescape(encodeURIComponent(s)));
async function saveWt() {
  readSettings();
  if (!GH.owner || !GH.repo || !GH.token) return ghStatus("Kullanıcı adı, repo ve token gerekli.", "err");
  let p; try { p = readWt(); } catch (e) { return ghStatus(e.message, "err"); }
  ghStatus("Kaydediliyor…");
  try {
    await ghPutJSON("wt_params.json", p, "WT alpha parametreleri uygulamadan güncellendi");
    await ghDispatch();
    ghStatus("Kaydedildi, tarama başladı. 10–20 dk sonra uygulamayı yenile.", "ok");
  } catch (e) { ghStatus("Hata: " + e.message + " (token yetkilerini kontrol et)", "err"); }
}
async function runOnly() {
  readSettings();
  if (!GH.owner || !GH.repo || !GH.token) return ghStatus("Kullanıcı adı, repo ve token gerekli.", "err");
  ghStatus("Başlatılıyor…");
  try { await ghDispatch(); ghStatus("Tarama başladı. 10–20 dk sonra uygulamayı yenile.", "ok"); }
  catch (e) { ghStatus("Hata: " + e.message, "err"); }
}


// ------------------------------------------------------------ olaylar
$("#segMarket").addEventListener("click", e => { const b = e.target.closest("button"); if (!b) return; UI.market = b.dataset.v; shown = 120; saveUI(); $("#main").innerHTML = ""; render(); });
$("#tabbar").addEventListener("click", e => { const b = e.target.closest("button"); if (!b) return; UI.tab = b.dataset.v; shown = 120; saveUI(); $("#main").innerHTML = ""; render(); $("#main").scrollTop = 0; });
$("#sub").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.id === "btnCopy") return copyTV();
  if (b.dataset.t) UI[b.dataset.t] = !UI[b.dataset.t];
  else if (b.dataset.k) {
    const k = b.dataset.k, v = b.dataset.v;
    if (b.dataset.toggle) UI[k] = UI[k] === v ? (k === "listStatus" ? "all" : "") : v; else UI[k] = v;
  } else return;
  shown = 120; saveUI(); render();
});
let qTimer; $("#sub").addEventListener("input", e => { if (e.target.id === "search") { clearTimeout(qTimer); qTimer = setTimeout(() => { shown = 120; render(false); }, 150); } });
$("#main").addEventListener("click", e => {
  if (e.target.id === "btnMore") { shown += 120; render(); return; }
  if (e.target.id === "btnWAdd") return addWatch();
  if (e.target.id === "btnWSave") return saveWatch();
  const del = e.target.closest("[data-del]");
  if (del) { const m = UI.market; WATCH.edit[m] = (WATCH.edit[m] || []).filter(s => s !== del.dataset.del); persistWatch(); render(); return; }
  const ir = e.target.closest("[data-ind]");
  if (ir) { UI.indOpen = UI.indOpen === ir.dataset.ind ? "" : ir.dataset.ind; saveUI(); render(false); return; }
  const cr = e.target.closest("[data-cal]");
  if (cr) { UI.calOpen = UI.calOpen === cr.dataset.cal ? "" : cr.dataset.cal; saveUI(); render(false); return; }
  const mp = e.target.closest("[data-mxpair]");
  if (mp) { UI.mxPair = +mp.dataset.mxpair; saveUI(); render(false); return; }
  const mx = e.target.closest("[data-mx]");
  if (mx) { UI.mxOpen = UI.mxOpen === mx.dataset.mx ? "" : mx.dataset.mx; saveUI(); render(false); return; }
  const rl = e.target.closest("[data-rgl]");
  if (rl) { UI.rgState = rl.dataset.v; UI.rgView = "list"; shown = 120; saveUI(); render(); return; }
  const st = e.target.closest("tr[data-strat]");
  if (st) { UI.perfStrat = st.dataset.strat; if (UI.perfStrat !== "wt") UI.perfTf = "daily"; saveUI(); render(); return; }
  const c = e.target.closest(".card[data-i]"); if (c) openChart(ITEMS[+c.dataset.i]);
});
$("#main").addEventListener("keydown", e => { if (e.target.id === "wAdd" && e.key === "Enter") addWatch(); });
function persistWatch() { const diff = {}; for (const m in WATCH.edit) diff[m] = WATCH.edit[m]; store.set("wt_watch_edit", diff); }
function addWatch() {
  const inp = $("#wAdd"); if (!inp) return;
  const vals = inp.value.toUpperCase().split(/[\s,;]+/).map(v => v.replace(/^[A-Z]+:/, "").trim()).filter(Boolean);
  if (!vals.length) return;
  const m = UI.market; watchList();
  const cur = WATCH.edit[m] || (WATCH.edit[m] = []);
  for (const v of vals) if (!cur.includes(v)) cur.push(v);
  persistWatch(); render();
}
async function copyTV() {
  const syms = [...new Set(ITEMS.map(x => x.row.tv).filter(Boolean))];
  if (!syms.length) return toast("Kopyalanacak sembol yok");
  const text = `###${UI.market}_${UI.tab},` + syms.join(",");
  try { await navigator.clipboard.writeText(text); toast(`${syms.length} sembol kopyalandı`); }
  catch {
    const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); toast(`${syms.length} sembol kopyalandı`); } catch { toast("Kopyalanamadı"); }
    ta.remove();
  }
}
$("#btnBack").addEventListener("click", () => { $("#chartView").classList.add("hidden"); if (chart) { chart.remove(); chart = null; } });
$("#btnSettings").addEventListener("click", () => { renderSettings(); $("#settingsView").classList.remove("hidden"); });
$("#btnSetBack").addEventListener("click", () => { readSettings(); invalidate(); $("#settingsView").classList.add("hidden"); render(); });
$("#form").addEventListener("change", e => { if (!e.target.id.startsWith("wt_") && !e.target.id.startsWith("gh_")) { readSettings(); invalidate(); } });
$("#form").addEventListener("click", e => {
  if (e.target.id === "btnReset") { CFG = clone(DEFAULTS); store.set("wt_cfg", CFG); invalidate(); renderSettings(); toast("Varsayılanlar yüklendi"); }
  if (e.target.id === "btnWt") saveWt();
  if (e.target.id === "btnRun") runOnly();
});

// ------------------------------------------------------------ başlat
(async () => {
  try { META = await getJSON("data/meta.json"); } catch { META = null; }
  if (META && META.breakout_defaults && !store.get("wt_cfg", null)) {
    const d = META.breakout_defaults;   // sunucu config.yaml'daki varsayılanları uygula
    CFG.st.atr = d.supertrend_atr; CFG.st.mult = d.supertrend_mult; CFG.ema.fast = d.ema_fast; CFG.ema.slow = d.ema_slow;
    CFG.rsi.len = d.rsi_len; CFG.rsi.mode = d.rsi_mode; CFG.lookback = d.lookback; CFG.rsiLookback = d.rsi_lookback;
    if (d.wt_cross != null) CFG.wtx.on = !!d.wt_cross; if (d.wt_cross_lookback) CFG.wtx.lookback = d.wt_cross_lookback;
    CFG.obBull = !!d.overbought_bullish_continuation; CFG.osBear = !!d.oversold_bearish_continuation;
    const r = META.risk_defaults;
    if (r) { if (r.atr_mult) CFG.risk.atrMult = r.atr_mult; if (r.warn_days != null) CFG.risk.earnDays = r.warn_days; }
  }
  await render();
})();
})();
