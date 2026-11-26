"""Sinyallerin bağlamı: trend (50/200 ortalama), ATR stopu, zirveden uzaklık,
genel piyasa durumu (endeks + genişlik). Hepsi sadece kapanmış barlardan hesaplanır."""
import math

import numpy as np
import pandas as pd

from indicators import atr

TREND_DEFAULT = {"daily": [50, 200], "weekly": [10, 40], "4h": [50, 200]}
HIGH_BARS = {"daily": 252, "weekly": 52, "4h": 504}   # ≈ 52 hafta


def lens_for(cfg: dict, tf: str) -> tuple[int, int]:
    s, l = (cfg.get("trend") or {}).get(tf) or TREND_DEFAULT[tf]
    return int(s), int(l)


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def _f(x, nd=2):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) or pd.isna(x) else round(float(x), nd)


def symbol_ctx(df: pd.DataFrame, tf: str, cfg: dict) -> dict:
    """Uygulamaya giden kısa anahtarlı bağlam.
    t  = [uzun ortalamanın üstünde mi (1/0/None), uzun ortalamaya uzaklık %, kısa ort., uzun ort.,
          kesişim ('G' altın / 'D' ölüm / None), kesişimden bu yana bar]
    a  = ATR, hi = 52 haftalık zirveye uzaklık %"""
    ls, ll = lens_for(cfg, tf)
    c = df["close"]
    s_short, s_long = sma(c, ls), sma(c, ll)
    last = float(c.iloc[-1])
    lv, sv = s_long.iloc[-1], s_short.iloc[-1]
    above = None if pd.isna(lv) else int(last > lv)
    dist = None if pd.isna(lv) else (last / lv - 1) * 100
    cross, ago = None, None
    both = pd.concat([s_short, s_long], axis=1).dropna()
    if len(both):
        up = both.iloc[:, 0] > both.iloc[:, 1]
        cross = "G" if up.iloc[-1] else "D"
        flips = np.array((up != up.shift(1)).to_numpy(), dtype=bool)
        flips[0] = False
        idx = [i for i, f in enumerate(flips) if f]
        ago = int(len(up) - 1 - idx[-1]) if idx else None
    r = cfg.get("risk") or {}
    a = atr(df, int(r.get("atr_len", 14))).iloc[-1]
    hb = HIGH_BARS.get(tf, 252)
    hi = df["high"].tail(hb).max()
    return {
        "t": [above, _f(dist, 1), _f(sv, 4), _f(lv, 4), cross, ago],
        "a": _f(a, 6),
        "hi": _f((last / hi - 1) * 100, 1) if hi and hi > 0 else None,
    }


# ------------------------------------------------------------------ piyasa durumu
def breadth(universe: dict, frame: str, ls: int, ll: int) -> dict:
    """Taranan sembollerin yüzde kaçı kısa / uzun ortalamanın üstünde."""
    n50 = n200 = a50 = a200 = 0
    for d in universe.values():
        df = d.get(frame)
        if df is None or len(df) < ls:
            continue
        c = df["close"]
        last = c.iloc[-1]
        n50 += 1
        a50 += int(last > c.tail(ls).mean())
        if len(df) >= ll:
            n200 += 1
            a200 += int(last > c.tail(ll).mean())
    pct = lambda a, n: round(100 * a / n, 1) if n else None
    return {"p50": pct(a50, n50), "p200": pct(a200, n200), "n": n50}


def bench_state(name: str, df: pd.DataFrame, ll: int) -> dict | None:
    if df is None or len(df) < ll:
        return None
    c = df["close"]
    s = sma(c, ll)
    last, lv = float(c.iloc[-1]), float(s.iloc[-1])
    # 200 günlük ortalamanın hangi tarafında kaç gündür
    side = (c > s).dropna()
    run = 0
    for v in reversed(side.to_list()):
        if v != side.iloc[-1]:
            break
        run += 1
    return {"name": name, "close": _f(last, 2), "sma": _f(lv, 2), "above": int(last > lv),
            "dist": _f((last / lv - 1) * 100, 1), "days": run}


def regime(benches: list[dict], br: dict) -> dict:
    """Basit üç seviyeli durum: yükseliş / karışık / riskten kaçış."""
    b_up = [b["above"] for b in benches if b]
    p50 = br.get("p50")
    if not b_up and p50 is None:
        return {"state": "unknown"}
    up = all(b_up) if b_up else None
    down = not any(b_up) if b_up else None
    if up and (p50 is None or p50 >= 50):
        st = "risk_on"
    elif down and (p50 is None or p50 < 40):
        st = "risk_off"
    elif down or (p50 is not None and p50 < 30):
        st = "weak"
    else:
        st = "mixed"
    return {"state": st}


def bench_above_series(df: pd.DataFrame, ll: int) -> pd.Series:
    """Her gün için endeks uzun ortalamanın üstünde mi (geçmiş test için)."""
    c = df["close"]
    s = sma(c, ll)
    return (c > s).where(s.notna())
