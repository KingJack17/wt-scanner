"""Sinyal performansı: config.yaml'daki kırılım kuralını her sembolün geçmişine uygular,
her sinyalden sonra fiyatın ne yaptığını ölçer.

Sinyal tanımı scan.py → check_breakout ile aynıdır, sadece her bar için hesaplanır:
  yükseliş: sembol oversold bölgesinde ya da çıkalı en fazla keep_after_exit bar olmuş
            ve son birkaç barda Supertrend / EMA / WT kesişimi tetiklenmiş
  güçlü   : RSI teyidi de var
Sayılan bar sinyalin BAŞLADIĞI bardır (bir önceki barda sinyal yoksa).
Getiri: sinyal barının kapanışından h bar sonraki kapanışa, düşüş sinyallerinde işareti ters.
"""
import logging

import numpy as np
import pandas as pd

import regime as RG
import sim as SM
from context import lens_for, sma, bench_above_series
from indicators import atr, ema, rsi, supertrend, wavetrend

log = logging.getLogger(__name__)


def _cross_up(a: pd.Series, b) -> pd.Series:
    b = b if isinstance(b, pd.Series) else pd.Series(b, index=a.index)
    above = a > b
    return above & ~above.shift(1, fill_value=True)


def _cross_dn(a: pd.Series, b) -> pd.Series:
    b = b if isinstance(b, pd.Series) else pd.Series(b, index=a.index)
    below = a < b
    return below & ~below.shift(1, fill_value=True)


def _win(ev: pd.Series, n: int) -> pd.Series:
    return ev.astype(int).rolling(max(1, int(n)), min_periods=1).max().astype(bool)


def _near(flag: pd.Series, keep: int) -> pd.Series:
    """Son keep+1 bar içinde flag doğru olmuş mu."""
    return flag.astype(int).rolling(int(keep) + 1, min_periods=1).max().astype(bool)


def signal_frame(df: pd.DataFrame, bc: dict, wc: dict) -> pd.DataFrame:
    """Her bar için: bull, bear (sinyal var mı), bull_s, bear_s (güçlü mü)."""
    lb, rlb = bc["lookback"], bc["rsi_lookback"]
    wt1, wt2 = wavetrend(df, wc["n1"], wc["n2"], wc["signal"])
    _, st_dir = supertrend(df, bc["supertrend_atr"], bc["supertrend_mult"])
    d = st_dir.astype(float)
    ef, es = ema(df["close"], bc["ema_fast"]), ema(df["close"], bc["ema_slow"])
    r = rsi(df["close"], bc["rsi_len"])
    out = {}
    for name, xu, xd in (("bull", _cross_up, _cross_dn), ("bear", _cross_dn, _cross_up)):
        a = _win(xu(d, 0), lb)
        b = _win(xu(ef, es), lb)
        if bc.get("wt_cross", True):
            above = wt1 > wt2
            prev = above.shift(1)
            valid = wt2.notna() & wt2.shift(1).notna()
            if name == "bull":
                ev = valid & above & (prev == False) & (wt1 < wc["os_level1"])  # noqa: E712
            else:
                ev = valid & ~above & (prev == True) & (wt1 > wc["ob_level1"])  # noqa: E712
            dd = _win(ev.fillna(False), bc.get("wt_cross_lookback", 3))
        else:
            dd = pd.Series(False, index=df.index)
        if bc["rsi_mode"] == "level":
            c = (r > 50) if name == "bull" else (r < 50)
        elif name == "bull":
            c = _win(_cross_up(r, 50), rlb) | _win(_cross_up(r, 30), rlb)
        else:
            c = _win(_cross_dn(r, 50), rlb) | _win(_cross_dn(r, 70), rlb)
        zone = (wt1 <= wc["os_level1"]) if name == "bull" else (wt1 >= wc["ob_level1"])
        sig = _near(zone.fillna(False), wc["keep_after_exit"]) & (a | b | dd)
        sig &= wt1.notna()
        out[name] = sig
        out[name + "_s"] = sig & c.fillna(False)
    return pd.DataFrame(out, index=df.index)


def _vstats(v) -> dict | None:
    v = np.asarray(v, dtype=float)
    v = v[~np.isnan(v)]
    if not len(v):
        return None
    return {"n": int(len(v)), "win": round(float((v > 0).mean() * 100), 1),
            "avg": round(float(v.mean()), 2), "med": round(float(np.median(v)), 2)}


def _stats(rows: list[dict], horizons: list[int]) -> dict:
    out = {"n": len(rows), "h": {}}
    for h in horizons:
        st = _vstats([np.nan if r.get(f"r{h}") is None else r[f"r{h}"] for r in rows])
        if st:
            x = np.array([np.nan if r.get(f"x{h}") is None else r[f"x{h}"] for r in rows], dtype=float)
            x = x[~np.isnan(x)]
            if len(x):   # aynı gün rastgele alıma göre fark
                st["exc"] = round(float(x.mean()), 2)
                st["beat"] = round(float((x > 0).mean() * 100), 1)
        out["h"][str(h)] = st
    sv = [r["stop"] for r in rows if r.get("stop") is not None]
    out["stop"] = None if not sv else {"n": len(sv), "pct": round(100 * sum(sv) / len(sv), 1)}
    return out


def _fut_min(x: np.ndarray, n: int) -> np.ndarray:
    """i noktasında x[i+1 .. i+n] aralığının en küçüğü (yetersizse NaN)."""
    rev = pd.Series(x[::-1]).rolling(n, min_periods=n).min().to_numpy()[::-1]
    return np.r_[rev[1:], np.nan]


def _fut_max(x: np.ndarray, n: int) -> np.ndarray:
    return -_fut_min(-x, n)


# ------------------------------------------------------------------ yükseliş piyasası stratejileri (günlük, sadece alım)
STRATS = {
    "regime": "Rejime göre (ADX + EMA)",
    "trend_wt": "Trendde WT dönüşü",
    "breakout": "52 haftalık zirve kırılımı",
    "rs": "Göreli güç (6 ay)",
}


def strat_signals(df: pd.DataFrame, wc: dict, sc: dict) -> dict:
    """{strateji: (sinyal bool Series, ayrıntı Series'leri)}. Göreli güç ayrıca hesaplanır (rs_matrix)."""
    c = df["close"]
    s50, s200 = sma(c, 50), sma(c, 200)
    up = (c > s200) & (s50 > s200)
    wt1, wt2 = wavetrend(df, wc["n1"], wc["n2"], wc["signal"])
    tw_cfg = sc.get("trend_wt") or {}
    cross = (wt1 > wt2) & (wt1.shift(1) <= wt2.shift(1))
    tw = up & cross & (wt1 < float(tw_cfg.get("wt_max", -20)))
    bo_cfg = sc.get("breakout") or {}
    lb, quiet = int(bo_cfg.get("lookback", 252)), int(bo_cfg.get("quiet", 20))
    hh = c >= c.shift(1).rolling(lb, min_periods=lb).max()
    fresh = hh.shift(1).astype(float).rolling(quiet, min_periods=1).max().fillna(0) == 0
    bo = hh & fresh
    vr = None
    if "volume" in df and df["volume"].fillna(0).sum() > 0:
        vol = df["volume"].astype(float)
        vr = vol / vol.shift(1).rolling(50, min_periods=20).mean()
        bo &= vr >= float(bo_cfg.get("vol_mult", 1.5))
    d50 = (c / s50 - 1) * 100
    out = {"trend_wt": (tw.fillna(False), {"w1": wt1, "d50": d50}),
           "breakout": (bo.fillna(False), {"vr": vr} if vr is not None else {})}
    rc = sc.get("regime") or {}
    if rc.get("enabled", True) and len(df) >= 220:
        rf = RG.regime_frame(df, rc)
        out["regime"] = (rf["sig"], rf["det"])
        out["_regime"] = rf
    return out


def rs_matrix(universe: dict, frame: str, sc: dict):
    """Göreli güç: ayın ilk işlem gününde, 200G üstündeki hisseler arasında son 6 ayın (son ay hariç)
    en güçlü %10'u. Döndürür: ({sembol: sinyal Series}, {sembol: (yüzdelik sıra, getiri %)} bugün için)."""
    rc = sc.get("rs") or {}
    look, skip = int(rc.get("lookback", 126)), int(rc.get("skip", 21))
    top = float(rc.get("top_pct", 10)) / 100
    closes = {s: d[frame]["close"] for s, d in universe.items()
              if d.get(frame) is not None and len(d[frame]) >= 200}
    if len(closes) < int(rc.get("min_names", 20)):
        return {}, {}
    C = pd.concat(closes, axis=1).sort_index()
    mom = C.shift(skip) / C.shift(look) - 1
    above = C > C.rolling(200, min_periods=200).mean()
    elig = mom.where(above)
    cnt = elig.notna().sum(axis=1)
    rank = elig.rank(axis=1, pct=True)
    pick = (rank >= 1 - top) & (cnt >= int(rc.get("min_names", 20))).to_numpy()[:, None]
    idx = C.index
    month_start = np.array(pd.Series(idx.month, index=idx).ne(pd.Series(idx.month, index=idx).shift(1)).to_numpy(), dtype=bool)
    month_start[0] = False
    sig = pick & month_start[:, None]
    out = {s: sig[s].reindex(universe[s][frame].index).fillna(False) for s in sig.columns}
    now = {}
    last = rank.iloc[-1]
    for s, v in last.items():
        if pd.notna(v) and v >= 1 - top and cnt.iloc[-1] >= int(rc.get("min_names", 20)):
            now[s] = (round(float(v) * 100, 1), round(float(mom[s].iloc[-1]) * 100, 1))
    return out, now


def _f(v, nd=2):
    return None if v is None or pd.isna(v) else round(float(v), nd)


def backtest(universe: dict, frame: str, tf: str, cfg: dict, bench: pd.DataFrame | None,
             market: str | None = None) -> dict:
    bc, wc = cfg["breakout"], cfg["wavetrend"]
    pc = cfg.get("performance") or {}
    horizons = [int(h) for h in pc.get("horizons", [5, 20, 60])]
    sb = int(pc.get("stop_bars", 20))
    rk = cfg.get("risk") or {}
    am = float(rk.get("atr_mult", 2.0))
    sc = cfg.get("strategies") or {}
    do_strats = tf == "daily" and sc.get("enabled", True)
    live_bars, max_live = int(sc.get("live_bars", 3)), int(sc.get("max_live", 60))
    _, ll = lens_for(cfg, tf)
    b_above = None
    if bench is not None and len(bench):
        # haftalıkta da endeksin GÜNLÜK 200 ortalaması kullanılır
        _, bl = lens_for(cfg, "daily")
        b_above = bench_above_series(bench, bl).dropna()
    rs_sig, rs_now = rs_matrix(universe, frame, sc) if do_strats else ({}, {})
    rg_now = {}
    rg_hist = cfg.setdefault("_rg_hist", {}).setdefault(market or "", {}) if tf == "daily" else {}
    sim = None
    if tf == "daily" and SM.sim_cfg(cfg, market)["enabled"]:
        sim = SM.Sim(cfg, market, bench, b_above, crypto=market == "crypto")
    rows = {"BULL": [], "BEAR": []}
    srows = {k: [] for k in STRATS} if do_strats else {}
    live = {k: [] for k in STRATS} if do_strats else {}
    base_frames = []
    for sym, d in universe.items():
        df = d.get(frame)
        if df is None or len(df) < max(60, wc["n1"] + wc["n2"] + 10):
            continue
        try:
            sf = signal_frame(df, bc, wc)
        except Exception:
            continue
        c = df["close"].to_numpy(float)
        hi, lo = df["high"].to_numpy(float), df["low"].to_numpy(float)
        a = atr(df, int(rk.get("atr_len", 14))).to_numpy(float)
        s_long = sma(df["close"], ll).to_numpy(float)
        idx = df.index
        L = len(df)
        # rastgele alım: bu sembolü HER gün alsaydık (i >= 30)
        base = {}
        for h in horizons:
            f = np.full(L, np.nan)
            if L > h:
                f[:L - h] = (c[h:] / c[:L - h] - 1) * 100
            base[f"r{h}"] = f
        fmin, fmax = _fut_min(lo, sb), _fut_max(hi, sb)
        base["sb_bull"] = (fmin <= c - am * a).astype(float)
        base["sb_bear"] = (fmax >= c + am * a).astype(float)
        bad = np.isnan(fmin) | np.isnan(a)
        base["sb_bull"][bad] = np.nan
        base["sb_bear"][bad] = np.nan
        base_frames.append(pd.DataFrame(base, index=pd.DatetimeIndex(idx)).iloc[30:].astype("float32"))

        def rec_at(i, dr):
            sgn = 1.0 if dr == "BULL" else -1.0
            t = pd.Timestamp(idx[i])
            rec = {"s": sym, "d": str(t.date()), "c": round(float(c[i]), 6), "_t": t}
            if b_above is not None:
                pos = b_above.index.searchsorted(t, side="right") - 1
                rec["rg"] = int(bool(b_above.iloc[pos])) if pos >= 0 else None
            else:
                rec["rg"] = None
            for h in horizons:
                rec[f"r{h}"] = round(float((c[i + h] / c[i] - 1) * 100 * sgn), 2) if i + h < L else None
            if i + sb < L and not np.isnan(a[i]):
                rec["stop"] = int(fmin[i] <= c[i] - am * a[i]) if dr == "BULL" else int(fmax[i] >= c[i] + am * a[i])
            else:
                rec["stop"] = None
            return rec

        sim_sigs = {}
        for name, dr in (("bull", "BULL"), ("bear", "BEAR")):
            sig = sf[name].to_numpy(bool)
            strong = sf[name + "_s"].to_numpy(bool)
            starts = np.flatnonzero(sig & ~np.r_[False, sig[:-1]])
            if name == "bull":
                sim_sigs["wt"] = starts[starts >= 30]
            for i in starts:
                if i < 30:
                    continue
                rec = rec_at(i, dr)
                rec["st"] = "S" if strong[i] else "W"
                rec["tr"] = None if np.isnan(s_long[i]) else int((c[i] > s_long[i]) == (dr == "BULL"))
                rows[dr].append(rec)

        if do_strats:
            try:
                ss = strat_signals(df, wc, sc)
            except Exception:
                ss = {}
            if sym in rs_sig:
                ss["rs"] = (rs_sig[sym], {})
            rf = ss.pop("_regime", None)
            if rf is not None:
                try:
                    rg_hist[sym] = rf["state"].astype("int8")   # grafikte arka plan rengi için (export)
                    rg_now[sym] = RG.now_state(df, rf)
                except Exception:
                    pass
            for k, (sig, det) in ss.items():
                arr = np.asarray(sig, dtype=bool)
                fi = np.flatnonzero(arr)
                sim_sigs[k] = fi[fi >= 30]
                if k == "regime" and rf is not None:
                    sim_sigs[k] = {"i": sim_sigs[k], "t": rf["tip"].to_numpy(int), "x": rf["x"], "spec": rf["spec"]}
                tips = rf["tip"].to_numpy(int) if (k == "regime" and rf is not None) else None
                for i in fi:
                    if i >= 30 and (tips is None or tips[i] != 2):     # bar sonrası tabloda sadece alımlar
                        srows[k].append(rec_at(i, "BULL"))
                recent = [i for i in np.flatnonzero(arr) if i >= L - live_bars]
                if recent and k != "rs":
                    i = recent[-1]
                    live[k].append({"s": sym, "tv": d.get("tv", sym), "c": _f(c[-1], 6), "age": int(L - 1 - i),
                                    "det": {dk: _f(dv.iloc[i], 2) for dk, dv in det.items()}})
            if sym in rs_now:
                live["rs"].append({"s": sym, "tv": d.get("tv", sym), "c": _f(c[-1], 6), "age": 0,
                                   "det": {"rk": rs_now[sym][0], "m": rs_now[sym][1]}})
        if sim is not None:
            try:
                sim.add(sym, df, a, sim_sigs)
            except Exception as e:
                log.debug("simülasyon %s atlandı: %s", sym, e)

    # ---- rastgele alım, aynı gün karşılaştırması, ilk/ikinci yarı
    big = pd.concat(base_frames) if base_frames else pd.DataFrame()
    rcols = [f"r{h}" for h in horizons]
    day = big.groupby(level=0)[rcols].mean() if len(big) else pd.DataFrame()
    mid = None
    if len(big):
        t0, t1 = big.index.min(), big.index.max()
        mid = t0 + (t1 - t0) / 2
    reg = None
    if b_above is not None and len(big):
        pos = b_above.index.searchsorted(big.index, side="right") - 1
        reg = np.where(pos >= 0, b_above.to_numpy(float)[np.clip(pos, 0, None)], np.nan)

    def finish(recs, sgn):
        # ilk/ikinci yarı: sinyallerin kendi tarihlerinin ortancasına göre (iki yarıda eşit sayıda sinyal)
        ts = sorted(r["_t"] for r in recs)
        cut = ts[len(ts) // 2] if ts else None
        for r in recs:
            t = r.pop("_t")
            r["hf"] = None if cut is None else (1 if t < cut else 2)
            for h in horizons:
                v = r.get(f"r{h}")
                m = day[f"r{h}"].get(t, np.nan) if len(day) else np.nan
                r[f"x{h}"] = None if v is None or pd.isna(m) else round(float(v - sgn * m), 2)

    for dr, rs in rows.items():
        finish(rs, 1.0 if dr == "BULL" else -1.0)
    for rs in srows.values():
        finish(rs, 1.0)

    def rnd_groups(sgn, stop_col):
        rnd = {}
        if not len(big):
            return rnd
        masks = {"rnd": np.ones(len(big), bool)}
        if reg is not None:
            masks["rnd_up"], masks["rnd_dn"] = reg == 1, reg == 0
        stp = big[stop_col].to_numpy(float)
        for k, mk in masks.items():
            st = {"n": int(mk.sum()), "h": {}}
            for h in horizons:
                st["h"][str(h)] = _vstats(sgn * big[f"r{h}"].to_numpy(float)[mk])
            sv = stp[mk]
            sv = sv[~np.isnan(sv)]
            st["stop"] = {"n": int(len(sv)), "pct": round(float(sv.mean() * 100), 1)} if len(sv) else None
            rnd[k] = st
        return rnd

    def block(rs, g, rnd):
        recent = sorted(rs, key=lambda r: r["d"], reverse=True)[: int(pc.get("recent", 40))]
        h2 = [r["d"] for r in rs if r.get("hf") == 2]
        return {"groups": {**{k: _stats(v, horizons) for k, v in g.items()}, **rnd}, "recent": recent,
                "first": min((r["d"] for r in rs), default=None), "last": max((r["d"] for r in rs), default=None),
                "split": min(h2) if h2 else None}

    out = {}
    rnd_bull = None
    for dr, rs in rows.items():
        rnd = rnd_groups(1.0 if dr == "BULL" else -1.0, "sb_bull" if dr == "BULL" else "sb_bear")
        if dr == "BULL":
            rnd_bull = rnd
        g = {
            "all": rs,
            "strong": [r for r in rs if r["st"] == "S"],
            "weak": [r for r in rs if r["st"] == "W"],
            "with": [r for r in rs if r["tr"] == 1],
            "against": [r for r in rs if r["tr"] == 0],
            "mkt_up": [r for r in rs if r["rg"] == 1],
            "mkt_dn": [r for r in rs if r["rg"] == 0],
            "best": [r for r in rs if r["st"] == "S" and r["tr"] == 1],
            "h1": [r for r in rs if r["hf"] == 1],
            "h2": [r for r in rs if r["hf"] == 2],
            "dn_h1": [r for r in rs if r["rg"] == 0 and r["hf"] == 1],
            "dn_h2": [r for r in rs if r["rg"] == 0 and r["hf"] == 2],
            "up_h1": [r for r in rs if r["rg"] == 1 and r["hf"] == 1],
            "up_h2": [r for r in rs if r["rg"] == 1 and r["hf"] == 2],
        }
        out[dr] = block(rs, g, rnd)
    strats = {}
    for k, rs in srows.items():
        g = {
            "all": rs,
            "mkt_up": [r for r in rs if r["rg"] == 1],
            "mkt_dn": [r for r in rs if r["rg"] == 0],
            "h1": [r for r in rs if r["hf"] == 1],
            "h2": [r for r in rs if r["hf"] == 2],
            "up_h1": [r for r in rs if r["rg"] == 1 and r["hf"] == 1],
            "up_h2": [r for r in rs if r["rg"] == 1 and r["hf"] == 2],
            "dn_h1": [r for r in rs if r["rg"] == 0 and r["hf"] == 1],
            "dn_h2": [r for r in rs if r["rg"] == 0 and r["hf"] == 2],
        }
        strats[k] = {"name": STRATS[k], **block(rs, g, rnd_bull or {})}
    for k, lst in live.items():
        key = {"breakout": lambda r: -(r["det"].get("vr") or 0), "rs": lambda r: -(r["det"].get("rk") or 0),
               "regime": lambda r: (r["age"], -(r["det"].get("adx") or 0)),
               "trend_wt": lambda r: (r["age"], r["det"].get("w1") or 0)}[k]
        live[k] = sorted(lst, key=key)[:max_live]
    res = {"horizons": horizons, "stop_bars": sb, "atr_mult": am, "trend_len": ll,
           "symbols": len(universe), "mid": str(mid.date()) if mid is not None else None, **out}
    if strats:
        res["strats"] = strats
        res["live"] = live
    if rg_now:
        res["rgnow"] = rg_now
    if sim is not None:
        try:
            res["sim"] = sim.result()
        except Exception as e:
            log.exception("işlem simülasyonu hesaplanamadı: %s", e)
    return res
