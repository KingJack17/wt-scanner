"""Piyasalar arası analiz: hisse endeksleri, faiz, döviz, emtia, kripto ve VIX arasındaki ilişkiler.

Yöntem
- Haftalık (Cuma kapanışı) getiriler kullanılır. Farklı saat dilimlerinde ve günlerde işlem gören
  varlıklar (kripto 7/24, BIST, ABD) günlük veride yanlış eşleşir; haftalıkta bu sorun büyük ölçüde kalkar.
- Fiyatlar için yüzde (log) getiri, faizler için baz puan değişimi kullanılır.
- Korelasyon pencereleri: 26, 52, 104, 260 hafta. Zaman içinde değişimi görmek için 52 haftalık kayan korelasyon.
- Beta: varlığın haftalık getirisinin etken değişimine duyarlılığı (son 52 hafta).
Korelasyon nedensellik değildir ve zamanla değişir; çıktılar bu yüzden "son dönemde böyle hareket etti" diye yazılır.
"""
import json
import logging
import os
from datetime import datetime, timezone

import numpy as np
import pandas as pd

log = logging.getLogger("macro")
WINS = {"26": 26, "52": 52, "104": 104, "260": 260}
WIN_TR = {"26": "6 ay", "52": "1 yıl", "104": "2 yıl", "260": "5 yıl"}
UNIT = {"price": "%", "level": "%", "yield": "bp"}


# ------------------------------------------------------------------ veri
def fetch(cfg: dict, demo: bool = False) -> dict[str, pd.Series]:
    mc = cfg["macro"]
    if demo:
        return demo_closes(mc)
    from data import _yf_download, fix_jumps
    ids = [a["id"] for a in mc["assets"] if not a.get("derive")]
    raw = _yf_download(ids, mc.get("history", "10y"), 25)
    kinds = {a["id"]: a.get("kind") for a in mc["assets"]}
    closes = {k: (df if kinds.get(k) == "yield" else fix_jumps(df))["close"].astype(float) for k, df in raw.items()}
    for a in mc["assets"]:
        if a.get("derive"):
            x, y = a["derive"]
            if x in closes and y in closes:
                j = pd.concat([closes[x], closes[y]], axis=1, join="inner").dropna()
                closes[a["id"]] = j.iloc[:, 0] / j.iloc[:, 1]
    return closes


def weekly_returns(closes: dict[str, pd.Series], kinds: dict[str, str]) -> pd.DataFrame:
    W = pd.concat({k: s.resample("W-FRI").last() for k, s in closes.items()}, axis=1).sort_index()
    W = W.ffill(limit=1)
    R = {}
    for k in W.columns:
        if kinds.get(k) == "yield":
            R[k] = W[k].diff() * 100                      # baz puan
        else:
            R[k] = np.log(W[k]).diff() * 100              # yüzde
    R = pd.DataFrame(R)
    # henüz bitmemiş haftayı at
    today = pd.Timestamp(datetime.now(timezone.utc).date())
    if len(R) and R.index[-1] > today:
        R = R.iloc[:-1]
    return R


def _corr(a: pd.Series, b: pd.Series, n: int, minp: float = 0.7):
    j = pd.concat([a, b], axis=1).dropna().tail(n)
    if len(j) < max(12, int(n * minp)) or j.iloc[:, 0].std() == 0 or j.iloc[:, 1].std() == 0:
        return None
    return float(j.iloc[:, 0].corr(j.iloc[:, 1]))


def _beta(y: pd.Series, x: pd.Series, n: int):
    j = pd.concat([y, x], axis=1).dropna().tail(n)
    if len(j) < max(12, int(n * 0.7)):
        return None
    v = j.iloc[:, 1].var()
    return None if not v else float(j.iloc[:, 0].cov(j.iloc[:, 1]) / v)


def _r(v, nd=2):
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else round(float(v), nd)


# ------------------------------------------------------------------ varlık özeti
def asset_stats(s: pd.Series, kind: str) -> dict:
    s = s.dropna()
    last = float(s.iloc[-1])

    def chg(n):
        if len(s) <= n:
            return None
        prev = float(s.iloc[-1 - n])
        return (last - prev) * 100 if kind == "yield" else (last / prev - 1) * 100

    y0 = s[s.index.year == s.index[-1].year]
    ytd = None
    prev_year = s[s.index.year < s.index[-1].year]
    if len(prev_year):
        p = float(prev_year.iloc[-1])
        ytd = (last - p) * 100 if kind == "yield" else (last / p - 1) * 100
    sma = s.rolling(200, min_periods=200).mean().iloc[-1]
    tail = s.tail(252)
    lo, hi = float(tail.min()), float(tail.max())
    return {
        "last": _r(last, 4), "date": str(s.index[-1].date()),
        "c1w": _r(chg(5)), "c1m": _r(chg(21)), "c3m": _r(chg(63)), "c1y": _r(chg(252)),
        "ytd": _r(ytd) if len(y0) else None,
        "above": None if pd.isna(sma) else int(last > sma),
        "d200": None if pd.isna(sma) else _r((last - sma) * 100 if kind == "yield" else (last / sma - 1) * 100),
        "rng": _r((last - lo) / (hi - lo) * 100, 0) if hi > lo else None,
    }


# ------------------------------------------------------------------ yorumlar
def fmt_num(v, nd=2):
    return f"{v:+.{nd}f}".replace(".", ",").replace("-", "−")


def fmt_move(v, kind):
    if v is None:
        return "–"
    if kind == "yield":
        return f"{'+' if v >= 0 else '−'}{abs(v):.0f} bp"
    return f"{'+' if v >= 0 else '−'}%{abs(v):.1f}".replace(".", ",")


def narrative(aid, A, info, R, corr52, corr260, factors, kinds, names):
    """Varlık için 2–4 kısa Türkçe cümle."""
    out = []
    grp = info.get("grp", {})
    # sektör ETF'leri diğer varlıkların yorumunda tekrar tekrar "en çok benzeyen" çıkmasın; sektörler de birbirleriyle değil
    rel = [(o, c) for o, c in corr52.items() if o != aid and c is not None and o not in info.get("same", [])
           and grp.get(o) != "sektor"]
    pos = sorted([x for x in rel if x[1] >= 0.4], key=lambda x: -x[1])[:3]
    neg = sorted([x for x in rel if x[1] <= -0.3], key=lambda x: x[1])[:2]
    if pos:
        out.append("Son 1 yılda en çok birlikte hareket ettiği varlıklar: " +
                   ", ".join(f"{names[o]} ({fmt_num(c)})" for o, c in pos) + ".")
    if neg:
        out.append("Ters yönde hareket ettikleri: " + ", ".join(f"{names[o]} ({fmt_num(c)})" for o, c in neg) + ".")
    if not pos and not neg:
        out.append("Son 1 yılda diğer varlıklarla belirgin bir ilişkisi yok; kendi dinamikleriyle hareket ediyor.")
    # değişen ilişkiler (etkenlerle)
    ch = []
    for f in factors:
        if f == aid:
            continue
        a, b = corr52.get(f), corr260.get(f)
        if a is not None and b is not None and abs(a - b) >= 0.3 and (abs(a) >= 0.3 or abs(b) >= 0.3):
            ch.append(f"{names[f]} ile ilişkisi 5 yıllık ortalamada {fmt_num(b)} iken son 1 yılda {fmt_num(a)}")
    if ch:
        out.append("Değişen ilişki: " + "; ".join(ch[:2]) + ".")
    return out


DRIVERS = ["^TNX", "DX-Y.NYB", "CL=F", "^VIX", "SPY"]


def winds(aid, R, kinds, factors, names, closes, grp=""):
    """Son 4 haftadaki makro etken hareketlerinin, son 1 yıllık ilişkiye göre bu varlık için olası etkisi.
    Hisse endeksleri için S&P 500 etken sayılmaz (aynı piyasanın parçası)."""
    out = []
    for f in [d for d in DRIVERS if d in factors or d in R]:
        if grp == "hisse" and f == "SPY":
            continue
        if f == aid or f not in R or aid not in R:
            continue
        c = _corr(R[aid], R[f], 52)
        b = _beta(R[aid], R[f], 52)
        if c is None or b is None or abs(c) < 0.3:
            continue
        s = closes[f].dropna()
        if len(s) < 22:
            continue
        mv = (s.iloc[-1] - s.iloc[-21]) * 100 if kinds.get(f) == "yield" else (s.iloc[-1] / s.iloc[-21] - 1) * 100
        imp = b * float(mv)
        if abs(imp) < 0.5:
            continue
        out.append({"f": f, "mv": _r(mv, 1), "c": _r(c), "imp": _r(imp, 1),
                    "txt": f"{names[f]} son 4 haftada {fmt_move(float(mv), kinds.get(f, 'price'))}. Son 1 yıldaki ilişkiye "
                           f"({fmt_num(c)}) göre bu hareket tek başına yaklaşık {fmt_move(imp, kinds.get(aid, 'price'))} "
                           f"{'destek' if imp > 0 else 'baskı'} anlamına gelir."})
    return sorted(out, key=lambda x: -abs(x["imp"]))[:3]


def now_panel(closes, stats, R, kinds, names):
    """Bugünün makro tablosu: kısa satırlar, renk ipucu (pos/neg/mid)."""
    P = []

    def g(k):
        return stats.get(k) or {}

    t = g("^TNX")
    if t:
        P.append({"k": "rates", "lbl": "ABD 10Y faiz", "val": f"%{t['last']:.2f}".replace(".", ","),
                  "txt": f"1 ayda {fmt_move(t['c1m'], 'yield')}, 3 ayda {fmt_move(t['c3m'], 'yield')}. "
                         f"{'200 günlük ortalamanın üstünde (yükselen faiz eğilimi)' if t.get('above') else '200 günlük ortalamanın altında (düşen faiz eğilimi)' if t.get('above') == 0 else ''}",
                  "tone": "neg" if (t.get("c3m") or 0) > 25 else "pos" if (t.get("c3m") or 0) < -25 else "mid"})
    if "^TNX" in closes and "^IRX" in closes:
        j = pd.concat([closes["^TNX"], closes["^IRX"]], axis=1).dropna()
        if len(j):
            sp = float(j.iloc[-1, 0] - j.iloc[-1, 1])
            P.append({"k": "curve", "lbl": "Getiri eğrisi (10Y − 3A)", "val": fmt_num(sp, 2) + " puan",
                      "txt": "Ters eğri: kısa vadeli faiz uzun vadeliden yüksek. Tarihsel olarak çoğu resesyondan önce görüldü, ama zamanlaması çok değişken."
                      if sp < 0 else "Normal eğri: uzun vadeli faiz kısa vadeliden yüksek.",
                      "tone": "neg" if sp < 0 else "pos"})
    d = g("DX-Y.NYB")
    if d:
        P.append({"k": "dollar", "lbl": "Dolar endeksi", "val": f"{d['last']:.1f}".replace(".", ","),
                  "txt": f"3 ayda {fmt_move(d['c3m'], 'price')}. Güçlü dolar genelde gelişmekte olan piyasalara, emtialara ve ABD dışı gelire sahip şirketlere baskı yapar.",
                  "tone": "neg" if (d.get("c3m") or 0) > 3 else "pos" if (d.get("c3m") or 0) < -3 else "mid"})
    v = g("^VIX")
    if v:
        lv = v["last"]
        zone = "sakin" if lv < 15 else "normal" if lv < 20 else "gergin" if lv < 30 else "panik"
        P.append({"k": "vix", "lbl": "VIX (korku endeksi)", "val": f"{lv:.1f}".replace(".", ","),
                  "txt": f"Piyasa {zone}. 15 altı sakin, 20–30 gergin, 30 üstü panik kabul edilir.",
                  "tone": "pos" if lv < 20 else "neg" if lv >= 30 else "mid"})
    h = g("HYG")
    if h:
        P.append({"k": "credit", "lbl": "Kredi piyasası (HYG)", "val": fmt_move(h["c3m"], "price") + " (3 ay)",
                  "txt": "Riskli şirket tahvilleri 200 günlük ortalamanın üstünde: kredi piyasasında stres yok." if h.get("above")
                  else "Riskli şirket tahvilleri 200 günlük ortalamanın altında: kredi piyasasında stres işareti. Hisse düşüşlerinde dikkat edilen bir sinyaldir.",
                  "tone": "pos" if h.get("above") else "neg"})
    if "HG=F" in closes and "GC=F" in closes:
        j = pd.concat([closes["HG=F"], closes["GC=F"]], axis=1).dropna()
        if len(j) > 63:
            ratio = j.iloc[:, 0] / j.iloc[:, 1]
            c3 = (ratio.iloc[-1] / ratio.iloc[-64] - 1) * 100
            P.append({"k": "cugold", "lbl": "Bakır / altın oranı", "val": fmt_move(float(c3), "price") + " (3 ay)",
                      "txt": "Bakır endüstriyel talebi, altın güvenli limanı temsil eder. Oran yükseliyorsa piyasa büyüme bekliyor, düşüyorsa yavaşlama ya da güvenli liman talebi."
                      , "tone": "pos" if c3 > 3 else "neg" if c3 < -3 else "mid"})
    # hisse-tahvil rejimi
    c26 = _corr(R.get("SPY"), R.get("TLT"), 26) if "SPY" in R and "TLT" in R else None
    c104 = _corr(R.get("SPY"), R.get("TLT"), 104) if "SPY" in R and "TLT" in R else None
    if c26 is not None:
        P.append({"k": "stockbond", "lbl": "Hisse – tahvil ilişkisi", "val": f"{fmt_num(c26)} (6 ay)",
                  "txt": ("Hisse ve tahvil birlikte hareket ediyor: faiz yükselişi ikisini birden düşürebilir; tahvil, hisse düşüşüne karşı koruma sağlamıyor."
                          if c26 > 0.2 else
                          "Hisse ve tahvil ters yönde hareket ediyor: hisseler düşerken tahviller genelde yükseliyor, tahvil portföyü dengeliyor."
                          if c26 < -0.2 else "Hisse ve tahvil arasında belirgin bir ilişki yok.") +
                         (f" 2 yıllık: {fmt_num(c104)}." if c104 is not None else ""),
                  "tone": "neg" if c26 > 0.2 else "pos" if c26 < -0.2 else "mid"})
    return P


# ------------------------------------------------------------------ ana hesap
def analyze(cfg: dict, closes: dict[str, pd.Series]) -> tuple[dict, pd.DataFrame]:
    mc = cfg["macro"]
    assets = [a for a in mc["assets"] if a["id"] in closes and len(closes[a["id"]].dropna()) >= 60]
    ids = [a["id"] for a in assets]
    kinds = {a["id"]: a.get("kind", "price") for a in assets}
    names = {a["id"]: a["name"] for a in assets}
    R = weekly_returns({k: closes[k] for k in ids}, kinds)
    factors = [f for f in mc.get("factors", []) if f in ids]
    # aynı şeyin farklı hali (BIST TL / dolar bazlı, TNX/TLT) yorumlarda "en çok benzeyen" olarak öne çıkmasın
    same = {"XU100.IS": ["XU100USD"], "XU100USD": ["XU100.IS"], "^TNX": ["TLT"], "TLT": ["^TNX"],
            "BTC-USD": [], "DX-Y.NYB": ["EURUSD=X"], "EURUSD=X": ["DX-Y.NYB"]}
    mats = {}
    for w, n in WINS.items():
        M = []
        for a in ids:
            M.append([_r(_corr(R[a], R[b], n)) if a != b else 1.0 for b in ids])
        mats[w] = M
    stats = {a: asset_stats(closes[a], kinds[a]) for a in ids}
    per = {}
    for a in assets:
        aid = a["id"]
        c = {w: {b: (mats[w][ids.index(aid)][ids.index(b)]) for b in ids} for w in WINS}
        ftab = []
        for f in factors:
            if f == aid:
                continue
            ftab.append({"f": f, "c52": c["52"][f], "c260": c["260"][f], "b52": _r(_beta(R[aid], R[f], 52), 3)})
        per[aid] = {"factors": ftab,
                    "notes": narrative(aid, a, {"same": same.get(aid, []), "grp": {x["id"]: x.get("grp") for x in assets}},
                                       R, c["52"], c["260"], factors, kinds, names),
                    "winds": winds(aid, R, kinds, factors, names, closes, a.get("grp", ""))}
    pairs = []
    for x, y in mc.get("pairs", []):
        if x in R and y in R:
            rc = R[x].rolling(52, min_periods=40).corr(R[y]).dropna()
            pairs.append({"a": x, "b": y, "t": [int(t.timestamp()) for t in rc.index],
                          "v": [round(float(v), 3) for v in rc.to_numpy()]})
    out = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "assets": [{**{k: a[k] for k in ("id", "name", "short", "grp")}, "kind": kinds[a["id"]],
                    **stats[a["id"]], **per[a["id"]]} for a in assets],
        "ids": ids, "mats": mats, "wins": WIN_TR, "pairs": pairs,
        "now": now_panel(closes, stats, R, kinds, names),
        "weeks": int(R.dropna(how="all").shape[0]),
        "from": str(R.dropna(how="all").index[0].date()) if len(R.dropna(how="all")) else None,
    }
    return out, R


def run(cfg: dict, demo: bool = False) -> pd.DataFrame | None:
    """macro.json yazar; hisse duyarlılıkları için haftalık etken getirilerini döndürür."""
    mc = cfg.get("macro") or {}
    if not mc.get("enabled", True):
        return None
    log.info("━━ Piyasalar arası analiz")
    closes = fetch(cfg, demo)
    if len(closes) < 5:
        log.warning("  piyasa verisi alınamadı (%d varlık)", len(closes))
        return None
    cfg["_macro_px"] = closes            # sektör karşılaştırmaları için günlük kapanışlar
    out, R = analyze(cfg, closes)
    with open(os.path.join(cfg["data_dir"], "macro.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    log.info("  %d varlık, %d hafta (%s'den beri)", len(out["assets"]), out["weeks"], out["from"])
    keep = [f for f in mc.get("stock_factors", []) if f in R]
    return R[keep] if keep else None


# ------------------------------------------------------------------ hisse duyarlılığı ve liste çeşitliliği
def weekly_from_close(close: pd.Series) -> pd.Series:
    w = close.resample("W-FRI").last()
    r = np.log(w).diff() * 100
    today = pd.Timestamp(datetime.now(timezone.utc).date())
    if len(r) and r.index[-1] > today:
        r = r.iloc[:-1]
    return r


def symbol_fx(close: pd.Series, F: pd.DataFrame, n: int = 52) -> dict:
    """{etken: [korelasyon, beta]} son n hafta."""
    r = weekly_from_close(close)
    out = {}
    for f in F.columns:
        c, b = _corr(r, F[f], n), _beta(r, F[f], n)
        if c is not None:
            out[f] = [_r(c), _r(b, 3)]
    return out


def diversification(closes: dict[str, pd.Series], n: int = 52) -> dict | None:
    """Listenin kendi içindeki ortalama korelasyonu ve 'etkin bağımsız hisse sayısı'."""
    rets = pd.DataFrame({s: weekly_from_close(c) for s, c in closes.items()}).tail(n)
    rets = rets.loc[:, rets.notna().sum() >= int(n * 0.7)]
    k = rets.shape[1]
    if k < 2:
        return None
    C = rets.corr().to_numpy()
    iu = np.triu_indices(k, 1)
    vals = C[iu]
    avg = float(np.nanmean(vals))
    neff = k / (1 + (k - 1) * max(avg, 0))
    cols = list(rets.columns)
    order = np.argsort(-vals)
    top = [[cols[iu[0][i]], cols[iu[1][i]], _r(vals[i])] for i in order[:5]]
    low = [[cols[iu[0][i]], cols[iu[1][i]], _r(vals[i])] for i in order[::-1][:3]]
    return {"n": k, "avg": _r(avg), "neff": _r(neff, 1), "top": top, "low": low}


# ------------------------------------------------------------------ demo (sentetik)
def demo_closes(mc: dict) -> dict[str, pd.Series]:
    """Gerçekçi ilişkileri taklit eden sentetik seriler; ortada faiz–hisse ilişkisi yön değiştirir."""
    rng = np.random.default_rng(11)
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize() - pd.Timedelta(days=1), periods=2520)
    n = len(idx)
    g = rng.normal(0, 1, n)        # büyüme / risk iştahı
    infl = rng.normal(0, 1, n)     # enflasyon / faiz şoku
    usd = rng.normal(0, 1, n)
    oil = rng.normal(0, 1, n)
    half = np.arange(n) >= n * 0.6
    eq = 0.8 * g - np.where(half, 0.5, -0.1) * infl          # 2. yarıda faiz yükselişi hisseyi düşürüyor
    spec = {
        "SPY": (0.010, eq + 0.3 * rng.normal(0, 1, n)),
        "QQQ": (0.013, 1.1 * eq - np.where(half, 0.3, 0) * infl + 0.4 * rng.normal(0, 1, n)),
        "IWM": (0.014, eq + 0.3 * g + 0.6 * rng.normal(0, 1, n)),
        "EFA": (0.010, 0.7 * eq - 0.4 * usd + 0.5 * rng.normal(0, 1, n)),
        "EEM": (0.012, 0.6 * eq - 0.6 * usd + 0.6 * rng.normal(0, 1, n)),
        "XU100.IS": (0.016, 0.3 * eq + 0.5 * rng.normal(0, 1, n) + 0.4),
        "TLT": (0.009, -0.9 * infl + 0.1 * rng.normal(0, 1, n)),
        "HYG": (0.004, 0.5 * eq + 0.3 * rng.normal(0, 1, n)),
        "DX-Y.NYB": (0.004, usd + 0.2 * infl),
        "EURUSD=X": (0.005, -0.9 * usd + 0.3 * rng.normal(0, 1, n)),
        "USDTRY=X": (0.006, 0.3 * usd + 0.7 * rng.normal(0, 1, n) + 1.5),
        "GC=F": (0.009, -0.5 * usd - 0.3 * infl + 0.7 * rng.normal(0, 1, n)),
        "SI=F": (0.017, -0.4 * usd + 0.3 * g + 0.8 * rng.normal(0, 1, n)),
        "CL=F": (0.022, oil + 0.3 * g),
        "HG=F": (0.014, 0.6 * g - 0.3 * usd + 0.6 * rng.normal(0, 1, n)),
        "NG=F": (0.035, rng.normal(0, 1, n)),
        "BTC-USD": (0.035, 0.6 * eq + 0.8 * rng.normal(0, 1, n)),
        "ETH-USD": (0.045, 0.6 * eq + 0.8 * rng.normal(0, 1, n)),
    }
    out = {}
    for k, (vol, z) in spec.items():
        z = z / np.std(z)
        drift = 0.0006 if k == "USDTRY=X" else 0.0002
        out[k] = pd.Series(100 * np.exp(np.cumsum(drift + vol * z)), index=idx)
    out["^TNX"] = pd.Series(np.clip(2.5 + np.cumsum(0.03 * infl / np.std(infl)) * 0.6, 0.5, 6), index=idx)
    out["^IRX"] = pd.Series(np.clip(out["^TNX"].to_numpy() - 0.5 + 0.8 * np.sin(np.arange(n) / 400), 0.05, 6), index=idx)
    out["^VIX"] = pd.Series(np.clip(18 - 6 * pd.Series(eq).rolling(10, min_periods=1).mean().to_numpy() + rng.normal(0, 1, n), 10, 60), index=idx)
    for i, a in enumerate([a for a in mc["assets"] if a.get("grp") == "sektor"]):
        rate = {"XLF": -0.4, "XLU": 0.5, "XLRE": 0.5, "XLK": 0.3, "XLE": -0.3}.get(a["id"], 0.0)
        z = 0.8 * eq - rate * infl + (0.5 * oil if a["id"] == "XLE" else 0) + 0.5 * rng.normal(0, 1, n)
        out[a["id"]] = pd.Series(100 * np.exp(np.cumsum(0.0002 + 0.011 * z / np.std(z))), index=idx)
    for a in mc["assets"]:
        if a.get("derive"):
            x, y = a["derive"]
            out[a["id"]] = out[x] / out[y]
    return out
