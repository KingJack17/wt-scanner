"""Ekonomik takvim: yaklaşan veri ve faiz kararları, son değerler, Fed beklentisi ve geçmiş piyasa tepkileri.

Kaynaklar
- ABD verileri: FRED API (ücretsiz anahtar, FRED_API_KEY). Yayın tarihleri (gelecek dahil) ve her verinin
  İLK açıklanan değeri (output_type=4) kullanılır; geçmiş tepki analizi bu tarihlere göre yapılır.
- FOMC ve TCMB PPK tarihleri: config.yaml (resmî takvimlerden).
- ISM PMI ve TÜİK TÜFE: kurala göre (ISM ayın 1./3. iş günü 10:00 ET; TÜİK ayın 3'ü, hafta sonuysa sonraki iş günü 10:00).
- Fiyatlar: Yahoo (günlük kapanış). Tepki = verinin açıklandığı günün kapanış-kapanış değişimi.

Analist beklentisi (konsensüs) ücretsiz kaynaklarda olmadığı için "önceki döneme göre yüksek/düşük" karşılaştırması
kullanılır; bu, gerçek sürpriz ölçüsü değildir.
"""
import json
import logging
import os
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

log = logging.getLogger("calendar")
UTC = timezone.utc
NY, IST = ZoneInfo("America/New_York"), ZoneInfo("Europe/Istanbul")
FRED = "https://api.stlouisfed.org/fred/"
YIELD = {"^TNX"}


def _d(x) -> date:
    return x if isinstance(x, date) and not isinstance(x, datetime) else pd.Timestamp(x).date()


def _r(v, nd=2):
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else round(float(v), nd)


def _num(v, nd=1):
    return f"{v:.{nd}f}".replace(".", ",")


def _pct(v, nd=1):
    t = f"{abs(v):.{nd}f}".replace(".", ",")
    return f"−%{t}" if v < 0 and float(t.replace(",", ".")) != 0 else f"%{t}"


# ------------------------------------------------------------------ FRED
class Fred:
    def __init__(self, key: str):
        self.key = key
        self.calls = 0

    def get(self, path, **p):
        p.update(api_key=self.key, file_type="json")
        self.calls += 1
        r = requests.get(FRED + path, params=p, timeout=30)
        r.raise_for_status()
        return r.json()

    def release_id(self, series):
        return self.get("series/release", series_id=series)["releases"][0]["id"]

    def release_dates(self, rid, start: date):
        js = self.get("release/dates", release_id=rid, realtime_start=start.isoformat(),
                      include_release_dates_with_no_data="true", sort_order="asc", limit=10000)
        return sorted({_d(x["date"]) for x in js.get("release_dates", [])})

    def first_releases(self, series, start: str) -> pd.DataFrame:
        """Her dönemin ilk açıklanan değeri ve açıklandığı gün."""
        js = self.get("series/observations", series_id=series, observation_start=start,
                      realtime_start="1776-07-04", realtime_end="9999-12-31", output_type=4)
        rows = [(pd.Timestamp(o["date"]), pd.Timestamp(o["realtime_start"]), float(o["value"]))
                for o in js.get("observations", []) if o.get("value") not in (".", None, "")]
        df = pd.DataFrame(rows, columns=["period", "rel", "value"]).sort_values("period")
        return df.drop_duplicates("period", keep="first").reset_index(drop=True)

    def latest(self, series):
        js = self.get("series/observations", series_id=series, sort_order="desc", limit=10)
        for o in js.get("observations", []):
            if o.get("value") not in (".", None, ""):
                return _d(o["date"]), float(o["value"])
        return None, None


# ------------------------------------------------------------------ değerler ve yön
def metrics(ev: dict, fr: pd.DataFrame, extra: pd.DataFrame | None = None, core: pd.DataFrame | None = None):
    """Her açıklama için: gün, değer metni, yön (+1 öncekinden yüksek / −1 düşük)."""
    calc = ev.get("calc", "level")
    v = fr["value"].to_numpy()
    out = []
    for i in range(len(fr)):
        per, rel = fr["period"].iloc[i], fr["rel"].iloc[i].date()
        txt, m, prev_m = None, None, None
        if calc in ("mom_yoy", "mom"):
            if i < 2:
                continue
            m, prev_m = (v[i] / v[i - 1] - 1) * 100, (v[i - 1] / v[i - 2] - 1) * 100
            txt = f"aylık {_pct(m)}"
            if calc == "mom_yoy" and i >= 12:
                txt += f", yıllık {_pct((v[i] / v[i - 12] - 1) * 100)}"
            if core is not None:
                c = core[core["period"] == per]
                cp = core[core["period"] < per].tail(12)
                if len(c) and len(cp) == 12:
                    txt += f" (çekirdek yıllık {_pct((c['value'].iloc[0] / cp['value'].iloc[0] - 1) * 100)})"
        elif calc == "diff":
            if i < 2:
                continue
            m, prev_m = v[i] - v[i - 1], v[i - 1] - v[i - 2]
            txt = f"{'+' if m >= 0 else '−'}{abs(m):,.0f} {ev.get('unit', '')}".replace(",", ".")
            if extra is not None:
                e = extra[extra["period"] == per]
                if len(e):
                    txt += f", işsizlik %{_num(e['value'].iloc[0])}"
        else:
            if i < 1:
                continue
            m, prev_m = v[i], v[i - 1]
            unit, val = ev.get("unit", ""), m / float(ev.get("div", 1))
            if unit == "%":
                txt = _pct(val)
            elif unit == "bin":
                txt = f"{val:,.0f} bin".replace(",", ".")
            else:
                txt = _num(val)
        per_txt = per.strftime("%Y-%m-%d") if ev["id"] == "claims" else per.strftime("%Y-%m")
        out.append({"rel": rel, "per": per_txt, "txt": txt, "dir": int(np.sign(m - prev_m)) if m is not None else 0})
    return out


# ------------------------------------------------------------------ kurala göre tarihler
def us_holidays(y: int) -> set:
    def nth(month, wd, n):
        d = date(y, month, 1)
        d += timedelta(days=(wd - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    last_mon_may = date(y, 5, 31) - timedelta(days=(date(y, 5, 31).weekday()) % 7)
    h = {date(y, 1, 1), nth(1, 0, 3), nth(2, 0, 3), last_mon_may, date(y, 6, 19), date(y, 7, 4),
         nth(9, 0, 1), nth(11, 3, 4), date(y, 12, 25)}
    obs = set()
    for d in h:   # hafta sonuna gelen tatil cuma/pazartesiye kayar
        obs.add(d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d)
    return obs


def nth_bday(y: int, m: int, n: int) -> date:
    hol = us_holidays(y)
    d, k = date(y, m, 1), 0
    while True:
        if d.weekday() < 5 and d not in hol:
            k += 1
            if k == n:
                return d
        d += timedelta(days=1)


def tufe_day(y: int, m: int, day: int = 3) -> date:
    d = date(y, m, day)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def months(start: date, end: date):
    y, m = start.year, start.month
    while date(y, m, 1) <= end:
        yield y, m
        m += 1
        if m == 13:
            y, m = y + 1, 1


# ------------------------------------------------------------------ piyasa tepkisi
def daily_changes(px: dict) -> dict:
    out = {}
    for k, s in px.items():
        s = s.dropna()
        out[k] = (s.diff() * 100) if k in YIELD else (np.log(s).diff() * 100)
    return out


def reactions(chg: dict, events: list, assets: list) -> dict | None:
    """events: [(gün, yön)]. Her varlık için olay günü ort. |hareket|, normal gün ort. |hareket|,
    yukarı/aşağı yönlü olaylarda ort. hareket."""
    if not events:
        return None
    res = {}
    days = pd.DatetimeIndex([pd.Timestamp(d) for d, _ in events])
    dirs = {pd.Timestamp(d): s for d, s in events}
    for a in assets:
        c = chg.get(a)
        if c is None or not len(c):
            continue
        c = c.dropna()
        on = c[c.index.isin(days)]
        if len(on) < 5:
            continue
        off = c[~c.index.isin(days)]
        r = {"n": int(len(on)), "ev": _r(on.abs().mean()), "norm": _r(off.abs().mean())}
        r["x"] = _r(r["ev"] / r["norm"]) if r["norm"] else None
        for lbl, sgn in (("up", 1), ("dn", -1), ("hold", 0)):
            sel = [v for t, v in on.items() if dirs.get(t) == sgn]
            if len(sel) >= 3:
                r[lbl] = _r(np.mean(sel))
                r["n" + lbl] = len(sel)
        res[a] = r
    return res or None


# ------------------------------------------------------------------ ana
def at(d: date, hhmm: str, tz) -> str:
    h, m = map(int, hhmm.split(":"))
    return datetime.combine(d, dtime(h, m), tz).isoformat()


def build(cfg: dict, demo: bool = False) -> dict:
    cc = cfg["calendar"]
    now = datetime.now(UTC)
    today = now.astimezone(NY).date()
    horizon = today + timedelta(days=int(cc.get("days_ahead", 21)))
    hist_from = _d(cc.get("history_from", "2016-01-01"))
    assets = cc.get("assets", [])
    tr_assets = cc.get("tr_assets", [])
    key = os.environ.get("FRED_API_KEY")
    fred = Fred(key) if key and not demo else None
    px = demo_prices(assets + tr_assets) if demo else fetch_prices(assets + tr_assets)
    chg = daily_changes(px)
    upcoming, info = [], {}

    def add(eid, name, cc_, d, hhmm, tz, imp, approx=False):
        if today <= d <= horizon:
            upcoming.append({"id": eid, "name": name, "cc": cc_, "t": at(d, hhmm, tz), "imp": imp, "approx": approx})

    # --- ABD verileri (FRED)
    for ev in cc.get("us", []):
        rec = {"name": ev["name"], "cc": "US", "imp": ev["imp"], "effect": ev.get("effect"),
               "up": ev.get("up"), "dn": ev.get("dn"), "time": ev["time"], "tz": "ET"}
        if fred:
            try:
                rid = fred.release_id(ev["series"])
                for d in fred.release_dates(rid, today):
                    add(ev["id"], ev["name"], "US", d, ev["time"], NY, ev["imp"])
                fr = fred.first_releases(ev["series"], (hist_from - timedelta(days=500)).isoformat())
                core = fred.first_releases(ev["core"], (hist_from - timedelta(days=500)).isoformat()) if ev.get("core") else None
                extra = fred.first_releases(ev["extra"], (hist_from - timedelta(days=500)).isoformat()) if ev.get("extra") else None
                ms = metrics(ev, fr, extra, core)
                if ms:
                    last = ms[-1]
                    rec["last"] = {"rel": last["rel"].isoformat(), "per": last["per"], "txt": last["txt"],
                                   "dir": last["dir"], "prev": ms[-2]["txt"] if len(ms) > 1 else None}
                    rec["recent"] = [{"rel": x["rel"].isoformat(), "per": x["per"], "txt": x["txt"], "dir": x["dir"]}
                                     for x in ms[-6:]][::-1]
                rec["react"] = reactions(chg, [(x["rel"], x["dir"]) for x in ms if x["rel"] >= hist_from], assets)
            except Exception as e:
                log.warning("  %s alınamadı: %s", ev["name"], e)
        elif demo:
            rec.update(demo_event(ev, today, chg, assets, add))
        info[ev["id"]] = rec

    # --- FOMC
    fo = cc.get("fomc") or {}
    fdates = sorted(_d(x) for x in fo.get("dates", []))
    for d in fdates:
        add("fomc", fo["name"], "US", d, fo["time"], NY, fo["imp"])
    rec = {"name": fo.get("name"), "cc": "US", "imp": fo.get("imp", 3), "effect": fo.get("effect"), "time": fo.get("time"),
           "tz": "ET", "up": "faiz artırıldı", "dn": "faiz indirildi", "hold": "faiz sabit tutuldu"}
    past = [d for d in fdates if hist_from <= d < today]
    decisions = {}
    if fred:
        try:
            js = fred.get("series/observations", series_id="DFEDTARU", observation_start=(hist_from - timedelta(days=10)).isoformat())
            s = pd.Series({pd.Timestamp(o["date"]): float(o["value"]) for o in js["observations"] if o["value"] != "."})
            for d in past:
                # karar ertesi günden geçerli olur; kararın etkisini 5 gün içinde ara
                after = s[(s.index > pd.Timestamp(d)) & (s.index <= pd.Timestamp(d) + pd.Timedelta(days=5))]
                before = s[s.index <= pd.Timestamp(d)]
                if len(after) and len(before):
                    decisions[d] = int(np.sign(after.iloc[-1] - before.iloc[-1]))
            hist = [{"rel": d.isoformat(), "per": "", "txt": {1: "artış", -1: "indirim", 0: "sabit"}[decisions[d]],
                     "dir": decisions[d]} for d in past if d in decisions]
            rec["recent"] = hist[-6:][::-1]
        except Exception as e:
            log.warning("  Fed faiz geçmişi alınamadı: %s", e)
    elif demo:
        decisions = {d: int(np.random.default_rng(d.toordinal()).choice([0, 0, 0, -1, 1])) for d in past}
        rec["recent"] = [{"rel": d.isoformat(), "per": "", "txt": {1: "artış", -1: "indirim", 0: "sabit"}[decisions[d]],
                          "dir": decisions[d]} for d in past][-6:][::-1]
    rec["react"] = reactions(chg, [(d, decisions.get(d)) for d in past], assets)
    info["fomc"] = rec

    # --- ISM (kural)
    for ev in cc.get("ism", []):
        for y, m in months(hist_from, horizon):
            add(ev["id"], ev["name"], "US", nth_bday(y, m, ev["bday"]), ev["time"], NY, ev["imp"], approx=True)
        past = [nth_bday(y, m, ev["bday"]) for y, m in months(hist_from, today)]
        info[ev["id"]] = {"name": ev["name"], "cc": "US", "imp": ev["imp"], "effect": ev.get("effect"), "time": ev["time"],
                          "tz": "ET", "approx": True, "react": reactions(chg, [(d, None) for d in past if d < today], assets),
                          "noval": True}

    # --- Türkiye
    tr = cc.get("tr") or {}
    if tr.get("ppk"):
        p = tr["ppk"]
        for d in (_d(x) for x in p.get("dates", [])):
            add("ppk", p["name"], "TR", d, p["time"], IST, p["imp"])
        info["ppk"] = {"name": p["name"], "cc": "TR", "imp": p["imp"], "effect": p.get("effect"), "time": p["time"],
                       "tz": "TR", "noval": True}
    if tr.get("tufe"):
        t = tr["tufe"]
        for y, m in months(today, horizon):
            add("tufe", t["name"], "TR", tufe_day(y, m, t.get("day", 3)), t["time"], IST, t["imp"], approx=True)
        past = [tufe_day(y, m, t.get("day", 3)) for y, m in months(hist_from, today)]
        info["tufe"] = {"name": t["name"], "cc": "TR", "imp": t["imp"], "effect": t.get("effect"), "time": t["time"],
                        "tz": "TR", "approx": True, "noval": True,
                        "react": reactions(chg, [(d, None) for d in past if d < today], tr_assets)}

    upcoming.sort(key=lambda x: x["t"])
    out = {"generated": now.isoformat(timespec="seconds"), "fred": bool(fred) or demo, "upcoming": upcoming,
           "events": info, "assets": assets, "tr_assets": tr_assets, "hist_from": hist_from.isoformat()}
    out["fed"] = fed_panel(fred, px, demo)
    if cc.get("indicators", True):
        out["ind"] = indicators(fred, demo)
    if fred:
        log.info("  FRED: %d istek", fred.calls)
    return out


def fed_panel(fred, px, demo=False) -> dict | None:
    """Politika faizi ve piyasa faizleri: piyasa kabaca ne fiyatlıyor."""
    try:
        if demo:
            lo, hi, t3, y2, asof = 3.50, 3.75, 3.45, 3.20, date.today().isoformat()
        elif fred:
            _, lo = fred.latest("DFEDTARL")
            _, hi = fred.latest("DFEDTARU")
            d3, t3 = fred.latest("DTB3")
            d2, y2 = fred.latest("DGS2")
            asof = max(x for x in (d3, d2) if x).isoformat()
        else:
            return None
        mid = (lo + hi) / 2
        g3, g2 = (t3 - mid) * 100, (y2 - mid) * 100
        def read(g, horizon):
            if g <= -15:
                return f"politika faizinin {abs(g):.0f} bp altında: piyasa {horizon} faiz indirimi bekliyor gibi (kabaca {_num(abs(g) / 25)} adet 25 bp)."
            if g >= 15:
                return f"politika faizinin {g:.0f} bp üstünde: piyasa {horizon} faiz artışı ihtimali görüyor."
            return f"politika faizine yakın ({'+' if g >= 0 else '−'}{abs(g):.0f} bp): piyasa {horizon} belirgin bir değişiklik beklemiyor."
        return {"lo": lo, "hi": hi, "t3": t3, "y2": y2, "asof": asof,
                "txt3": "3 aylık hazine bonosu " + read(g3, "önümüzdeki 3 ayda"),
                "txt2": "2 yıllık tahvil faizi " + read(g2, "önümüzdeki 2 yılda"),
                "note": "Kaba bir okuma: piyasa faizleri vade primi ve likidite gibi başka etkenler de taşır. Kesin olasılıklar için CME FedWatch'a bakılır."}
    except Exception as e:
        log.warning("  Fed paneli hesaplanamadı: %s", e)
        return None


# ------------------------------------------------------------------ fiyatlar
def fetch_prices(ids: list) -> dict:
    try:
        from data import _yf_download
        raw = _yf_download(ids, "11y", 20)
        return {k: df["close"].astype(float) for k, df in raw.items()}
    except Exception as e:
        log.warning("  fiyat verisi alınamadı: %s", e)
        return {}


def demo_prices(ids: list) -> dict:
    rng = np.random.default_rng(5)
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=2600)
    out = {}
    for k in ids:
        if k in YIELD:
            out[k] = pd.Series(3 + np.cumsum(rng.normal(0, 0.05, len(idx))), index=idx)
        else:
            out[k] = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, len(idx)))), index=idx)
    return out


def demo_event(ev, today, chg, assets, add):
    """Demo: tarihler kurala göre, değerler kurgusal, tepki gerçek demo fiyatlarından."""
    rng = np.random.default_rng(abs(hash(ev["id"])) % 2**32)
    days = []
    for y, m in months(date(2016, 1, 1), today + timedelta(days=40)):
        d = nth_bday(y, m, 5 if ev["id"] in ("cpi", "ppi") else 1 if ev["id"] == "nfp" else 12)
        days.append(d)
        add(ev["id"], ev["name"], "US", d, ev["time"], NY, ev["imp"])
    past = [(d, int(rng.choice([-1, 1]))) for d in days if d < today]
    recent = [{"rel": d.isoformat(), "per": d.strftime("%Y-%m"), "txt": f"aylık %{_num(rng.normal(0.25, 0.1))}", "dir": s}
              for d, s in past[-6:]][::-1]
    return {"last": {**recent[0], "prev": recent[1]["txt"]}, "recent": recent, "react": reactions(chg, past, assets)}


def run(cfg: dict, state_dir: str, demo: bool = False) -> dict | None:
    cc = cfg.get("calendar") or {}
    if not cc.get("enabled", True):
        return None
    path = os.path.join(state_dir, "calendar.json")
    try:
        with open(path) as f:
            old = json.load(f)
        age = (datetime.now(UTC) - datetime.fromisoformat(old["generated"])).total_seconds() / 3600
        if age < float(cc.get("refresh_hours", 6)) and not demo:
            return old
    except Exception:
        old = None
    log.info("Ekonomik takvim güncelleniyor%s", "" if os.environ.get("FRED_API_KEY") or demo else " (FRED anahtarı yok: sadece kurala göre bilinen tarihler)")
    out = build(cfg, demo)
    with open(path, "w") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    log.info("  %d yaklaşan olay", len(out["upcoming"]))
    return out


def digest(cal: dict, now: datetime) -> str | None:
    """Bugünün (ve yarının önemli) olayları için kısa Telegram metni."""
    if not cal:
        return None
    ev = cal.get("events", {})
    today = now.astimezone(NY).date()
    rows = []
    for u in cal.get("upcoming", []):
        t = datetime.fromisoformat(u["t"])
        d = t.astimezone(NY).date()
        if d == today or (d == today + timedelta(days=1) and u["imp"] >= 3):
            info = ev.get(u["id"], {})
            r = (info.get("react") or {})
            spy = r.get("SPY") or r.get("XU100.IS")
            tnx = r.get("^TNX") or r.get("USDTRY=X")
            eff = ""
            if spy:
                eff = f" Bu günlerde {'S&P' if 'SPY' in r else 'BIST'} ort. ±%{_num(spy['ev'])} hareket etti (normal ±%{_num(spy['norm'])})"
                if tnx:
                    eff += f", 10Y faiz ±{_num(tnx['ev'])} bp" if "^TNX" in r else f", USD/TRY ±%{_num(tnx['ev'])}"
                eff += "."
            last = info.get("last")
            lv = f" Önceki: {last['txt']}." if last else ""
            when = "Bugün" if d == today else "Yarın"
            rows.append(f"• {when} {t.astimezone(NY).strftime('%H:%M')} ET ({t.astimezone(IST).strftime('%H:%M')} TR) "
                        f"{u['name']} · önem {'●' * u['imp']}{'○' * (3 - u['imp'])}{' (tahmini tarih)' if u.get('approx') else ''}.{lv}{eff}")
    if not rows:
        return None
    return "📅 Ekonomik takvim\n" + "\n".join(rows)


# ------------------------------------------------------------------ likidite, kredi, enflasyon beklentisi (FRED)
IND_SERIES = ["BAMLH0A0HYM2", "T10YIE", "T5YIE", "DFII10", "WALCL", "RRPONTSYD", "WTREGEN", "NFCI", "STLFSI4",
              "T10Y2Y", "SAHMREALTIME"]


def _series(fred, sid, start):
    js = fred.get("series/observations", series_id=sid, observation_start=start)
    return pd.Series({pd.Timestamp(o["date"]): float(o["value"]) for o in js.get("observations", [])
                      if o.get("value") not in (".", None, "")}).sort_index()


def _chg(s: pd.Series, days: int):
    if s is None or len(s) < 2:
        return None
    prev = s[s.index <= s.index[-1] - pd.Timedelta(days=days)]
    return None if not len(prev) else float(s.iloc[-1] - prev.iloc[-1])


def _pctile(s: pd.Series):
    return None if s is None or len(s) < 30 else round(float((s < s.iloc[-1]).mean() * 100))


def _hist(s: pd.Series, years=5):
    w = s[s.index >= s.index[-1] - pd.Timedelta(days=365 * years)].resample("W-FRI").last().dropna()
    return [[int(t.timestamp()), round(float(v), 4)] for t, v in w.items()]


def _yrs(s: pd.Series):
    return max(1, round((s.index[-1] - s.index[0]).days / 365))


def indicators(fred, demo=False) -> list | None:
    """FRED'den 'Şu an' paneli için ek göstergeler: kredi stresi, enflasyon beklentisi, reel faiz, likidite,
    finansal koşullar, getiri eğrisi, Sahm kuralı."""
    if not fred and not demo:
        return None
    start = (date.today() - timedelta(days=365 * 10 + 30)).isoformat()
    S = {}
    for sid in IND_SERIES:
        try:
            S[sid] = demo_series(sid) if demo else _series(fred, sid, start)
        except Exception as e:
            log.warning("  %s alınamadı: %s", sid, e)
    out = []
    def pp(v, nd=2):
        v = round(float(v), nd)
        return ("+" if v > 0 else "−" if v < 0 else "") + _num(abs(v), nd)

    s = S.get("BAMLH0A0HYM2")
    if s is not None and len(s):
        v, c3 = float(s.iloc[-1]), _chg(s, 91)
        if v < 3:
            t, tone = "Çok düşük: yatırımcılar riskli şirketlere de rahatça borç veriyor. Risk iştahı yüksek; tarihsel olarak bu seviyeler rehavet dönemlerinde görülür.", "mid"
        elif v < 4.5:
            t, tone = "Normal: kredi piyasasında belirgin bir stres yok.", "pos"
        elif v < 6:
            t, tone = "Gerginleşiyor: yatırımcılar riskli borçlular için daha yüksek faiz istiyor.", "mid"
        else:
            t, tone = "Stres: tarihsel olarak bu seviyeler hisse düşüşleri ve resesyon korkularıyla birlikte görüldü.", "neg"
        if c3 is not None and c3 >= 0.75:
            t += f" Son 3 ayda {pp(c3)} puan hızla açıldı; bu genelde hisselerden önce gelen bir uyarıdır."
            tone = "neg"
        out.append({"id": "hy", "lbl": "Yüksek getirili tahvil farkı", "val": f"%{_num(v)}",
                    "sub": f"3 ayda {pp(c3)} puan · son {_yrs(s)} yılın %{_pctile(s)} noktası" if c3 is not None else "",
                    "txt": "Riskli şirket tahvilleri ile hazine tahvilleri arasındaki faiz farkı. " + t, "tone": tone,
                    "unit": "%", "hist": _hist(s)})
    s, s5 = S.get("T10YIE"), S.get("T5YIE")
    if s is not None and len(s):
        v, c3 = float(s.iloc[-1]), _chg(s, 91)
        if v > 2.6:
            t, tone = "Fed'in %2 hedefinin belirgin üstünde: piyasa enflasyonun kalıcı olmasından endişe ediyor; bu, faiz indirimlerini zorlaştırır.", "neg"
        elif v < 1.9:
            t, tone = "Hedefin altında: piyasa ekonominin yavaşlamasını ya da enflasyonun düşmesini bekliyor.", "mid"
        else:
            t, tone = "Fed'in %2 hedefine yakın: enflasyon beklentileri kontrol altında görünüyor.", "pos"
        out.append({"id": "bei", "lbl": "Enflasyon beklentisi (10 yıl)", "val": f"%{_num(v)}",
                    "sub": (f"5 yıllık %{_num(float(s5.iloc[-1]))} · " if s5 is not None and len(s5) else "") + (f"3 ayda {pp(c3)} puan" if c3 is not None else ""),
                    "txt": "Normal tahvil ile enflasyona endeksli tahvil arasındaki farktan çıkan, piyasanın önümüzdeki 10 yıl için beklediği yıllık enflasyon. " + t,
                    "tone": tone, "unit": "%", "hist": _hist(s)})
    s = S.get("DFII10")
    if s is not None and len(s):
        v, c3 = float(s.iloc[-1]), _chg(s, 91)
        t, tone = (("Yüksek: enflasyondan arındırılmış getiri cazip. Bu, faiz getirmeyen altın ve gelecekteki kârına göre fiyatlanan büyüme hisseleri için zorlayıcıdır.", "neg") if v > 2
                   else ("Düşük: altın ve büyüme hisseleri için daha rahat bir ortam.", "pos") if v < 1
                   else ("Orta seviyede.", "mid"))
        out.append({"id": "real", "lbl": "10 yıllık reel faiz", "val": f"%{_num(v)}",
                    "sub": f"3 ayda {pp(c3)} puan" if c3 is not None else "",
                    "txt": "Enflasyona endeksli 10 yıllık tahvilin getirisi. " + t, "tone": tone, "unit": "%", "hist": _hist(s)})
    w, rrp, tga = S.get("WALCL"), S.get("RRPONTSYD"), S.get("WTREGEN")
    if w is not None and len(w):
        bs = w / 1e6                                            # trilyon $
        c1y = _chg(bs, 365)
        net = None
        if rrp is not None and tga is not None and len(rrp) and len(tga):
            idx = bs.index
            r = rrp.reindex(idx, method="ffill") / 1e3
            g = tga.reindex(idx, method="ffill") / 1e6
            net = (bs - r - g).dropna()
        t = f"Fed'in bilanço büyüklüğü. 1 yılda {pp(c1y)} trilyon $ " + ("(bilanço küçülüyor: parasal sıkılaştırma)." if (c1y or 0) < -0.05 else "(bilanço büyüyor: piyasaya likidite ekleniyor)." if (c1y or 0) > 0.05 else "(yatay).")
        tone = "mid"
        sub = ""
        if net is not None and len(net):
            n3 = _chg(net, 91)
            sub = f"net likidite {_num(float(net.iloc[-1]))} trilyon $, 3 ayda {pp((n3 or 0) * 1000, 0)} milyar $"
            t += (" Net likidite (bilanço − ters repo − Hazine hesabı) son 3 ayda arttı: piyasaya para giriyor; tarihsel olarak riskli varlıkları destekleyen bir ortam."
                  if (n3 or 0) > 0.05 else " Net likidite (bilanço − ters repo − Hazine hesabı) son 3 ayda azaldı: piyasadan para çekiliyor; riskli varlıklar için daha zor bir ortam."
                  if (n3 or 0) < -0.05 else " Net likidite son 3 ayda yatay.")
            tone = "pos" if (n3 or 0) > 0.05 else "neg" if (n3 or 0) < -0.05 else "mid"
        out.append({"id": "liq", "lbl": "Fed bilançosu ve likidite", "val": f"{_num(float(bs.iloc[-1]))} trilyon $",
                    "sub": sub, "txt": t, "tone": tone, "unit": "T$", "hist": _hist(net if net is not None and len(net) else bs)})
    s = S.get("NFCI")
    if s is not None and len(s):
        v, st = float(s.iloc[-1]), S.get("STLFSI4")
        t = ("Finansal koşullar ortalamadan gevşek: kredi bulmak kolay, piyasalar rahat." if v < -0.3
             else "Finansal koşullar ortalamadan sıkı: kredi zorlaşıyor." if v > 0 else "Finansal koşullar ortalamaya yakın.")
        sv = float(st.iloc[-1]) if st is not None and len(st) else None
        if sv is not None:
            t += f" St. Louis Fed stres endeksi {pp(sv)} ({'ortalamanın üstünde stres' if sv > 0 else 'ortalamanın altında stres'})."
        out.append({"id": "fci", "lbl": "Finansal koşullar (Chicago Fed)", "val": pp(v),
                    "sub": f"4 haftada {pp(_chg(s, 28) or 0)}", "txt": "0 = tarihsel ortalama; eksi gevşek, artı sıkı. " + t,
                    "tone": "pos" if v < 0 else "neg" if v > 0.3 else "mid", "unit": "", "hist": _hist(s)})
    s = S.get("T10Y2Y")
    if s is not None and len(s):
        v = float(s.iloc[-1])
        neg_days = s[s.index >= s.index[-1] - pd.Timedelta(days=730)]
        was_inv = bool((neg_days < 0).any())
        t = ("Ters eğri: kısa vade faizi uzun vadeden yüksek. Tarihsel olarak resesyonlardan önce görüldü." if v < 0
             else "Eğri son 2 yılda tersten normale döndü. Tarihsel olarak resesyonlar çoğu zaman bu dikleşme sırasında başladı, ama her seferinde değil." if was_inv
             else "Normal eğri.")
        out.append({"id": "curve2", "lbl": "Getiri eğrisi (10Y − 2Y)", "val": f"{pp(v)} puan",
                    "sub": f"3 ayda {pp(_chg(s, 91) or 0)} puan", "txt": t,
                    "tone": "neg" if v < 0 else "mid" if was_inv else "pos", "unit": "pp", "hist": _hist(s)})
    s = S.get("SAHMREALTIME")
    if s is not None and len(s):
        v = float(s.iloc[-1])
        out.append({"id": "sahm", "lbl": "Sahm kuralı (resesyon göstergesi)", "val": _num(v, 2),
                    "sub": "eşik 0,50", "tone": "neg" if v >= 0.5 else "mid" if v >= 0.3 else "pos", "unit": "", "hist": _hist(s, 10),
                    "txt": "İşsizlik oranının 3 aylık ortalaması, son 12 ayın en düşüğünün 0,5 puan üstüne çıkınca tetiklenir. "
                           + ("Tetiklendi: geçmişte genelde resesyonun başladığını gösterdi, ama her zaman doğru çalışmadı." if v >= 0.5
                              else "Eşiğe yaklaşıyor: işgücü piyasası zayıflıyor." if v >= 0.3 else "Eşiğin uzağında: işgücü piyasası sağlam.")})
    return out or None


def demo_series(sid):
    rng = np.random.default_rng(abs(hash(sid)) % 2**32)
    idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=2600)
    base = {"BAMLH0A0HYM2": 3.4, "T10YIE": 2.3, "T5YIE": 2.4, "DFII10": 1.9, "WALCL": 6.6e6, "RRPONTSYD": 80,
            "WTREGEN": 8.5e5, "NFCI": -0.45, "STLFSI4": -0.6, "T10Y2Y": 0.45, "SAHMREALTIME": 0.27}[sid]
    sc = abs(base) * 0.15 + 0.05
    walk = np.cumsum(rng.normal(0, sc / 25, len(idx)))
    return pd.Series(base + walk - walk[-1], index=idx)
