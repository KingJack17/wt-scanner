"""Sinyal performansı: config.yaml'daki kırılım kuralını her sembolün geçmişine uygular,
her sinyalden sonra fiyatın ne yaptığını ölçer.

Sinyal tanımı scan.py → check_breakout ile aynıdır, sadece her bar için hesaplanır:
  yükseliş: sembol oversold bölgesinde ya da çıkalı en fazla keep_after_exit bar olmuş
            ve son birkaç barda Supertrend / EMA / WT kesişimi tetiklenmiş
  güçlü   : RSI teyidi de var
Sayılan bar sinyalin BAŞLADIĞI bardır (bir önceki barda sinyal yoksa).
Getiri: sinyal barının kapanışından h bar sonraki kapanışa, düşüş sinyallerinde işareti ters.
"""
import numpy as np
import pandas as pd

from context import lens_for, sma, bench_above_series
from indicators import atr, ema, rsi, supertrend, wavetrend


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


def _stats(rows: list[dict], horizons: list[int]) -> dict:
    out = {"n": len(rows), "h": {}}
    for h in horizons:
        v = np.array([r[f"r{h}"] for r in rows if r.get(f"r{h}") is not None], dtype=float)
        out["h"][str(h)] = None if not len(v) else {
            "n": int(len(v)), "win": round(float((v > 0).mean() * 100), 1),
            "avg": round(float(v.mean()), 2), "med": round(float(np.median(v)), 2),
        }
    sv = [r["stop"] for r in rows if r.get("stop") is not None]
    out["stop"] = None if not sv else {"n": len(sv), "pct": round(100 * sum(sv) / len(sv), 1)}
    return out


def backtest(universe: dict, frame: str, tf: str, cfg: dict, bench: pd.DataFrame | None) -> dict:
    bc, wc = cfg["breakout"], cfg["wavetrend"]
    pc = cfg.get("performance") or {}
    horizons = [int(h) for h in pc.get("horizons", [5, 20, 60])]
    sb = int(pc.get("stop_bars", 20))
    rk = cfg.get("risk") or {}
    am = float(rk.get("atr_mult", 2.0))
    _, ll = lens_for(cfg, tf)
    b_above = None
    if bench is not None and len(bench):
        # haftalıkta da endeksin GÜNLÜK 200 ortalaması kullanılır
        _, bl = lens_for(cfg, "daily")
        b_above = bench_above_series(bench, bl).dropna()
    rows = {"BULL": [], "BEAR": []}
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
        for name, dr in (("bull", "BULL"), ("bear", "BEAR")):
            sig = sf[name].to_numpy(bool)
            strong = sf[name + "_s"].to_numpy(bool)
            starts = np.flatnonzero(sig & ~np.r_[False, sig[:-1]])
            sgn = 1.0 if dr == "BULL" else -1.0
            for i in starts:
                if i < 30:
                    continue
                rec = {"s": sym, "d": str(pd.Timestamp(idx[i]).date()), "st": "S" if strong[i] else "W",
                       "c": round(float(c[i]), 6)}
                rec["tr"] = None if np.isnan(s_long[i]) else int((c[i] > s_long[i]) == (dr == "BULL"))
                if b_above is not None:
                    pos = b_above.index.searchsorted(pd.Timestamp(idx[i]), side="right") - 1
                    rec["rg"] = int(bool(b_above.iloc[pos])) if pos >= 0 else None
                else:
                    rec["rg"] = None
                for h in horizons:
                    rec[f"r{h}"] = round(float((c[i + h] / c[i] - 1) * 100 * sgn), 2) if i + h < L else None
                if i + sb < L and not np.isnan(a[i]):
                    if dr == "BULL":
                        rec["stop"] = int(lo[i + 1:i + sb + 1].min() <= c[i] - am * a[i])
                    else:
                        rec["stop"] = int(hi[i + 1:i + sb + 1].max() >= c[i] + am * a[i])
                else:
                    rec["stop"] = None
                rows[dr].append(rec)
    out = {}
    for dr, rs in rows.items():
        g = {
            "all": rs,
            "strong": [r for r in rs if r["st"] == "S"],
            "weak": [r for r in rs if r["st"] == "W"],
            "with": [r for r in rs if r["tr"] == 1],
            "against": [r for r in rs if r["tr"] == 0],
            "mkt_up": [r for r in rs if r["rg"] == 1],
            "mkt_dn": [r for r in rs if r["rg"] == 0],
            "best": [r for r in rs if r["st"] == "S" and r["tr"] == 1],
        }
        recent = sorted(rs, key=lambda r: r["d"], reverse=True)[: int(pc.get("recent", 40))]
        out[dr] = {"groups": {k: _stats(v, horizons) for k, v in g.items()}, "recent": recent,
                   "first": min((r["d"] for r in rs), default=None), "last": max((r["d"] for r in rs), default=None)}
    return {"horizons": horizons, "stop_bars": sb, "atr_mult": am, "trend_len": ll,
            "symbols": len(universe), **out}
