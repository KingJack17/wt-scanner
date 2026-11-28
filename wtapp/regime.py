"""Rejim stratejisi (ADX 14 + EMA 20/50): her hisse yükselen / düşen / yatay / geçiş olarak sınıflanır,
her rejimin kendi giriş, stop ve çıkış kuralı var (ayrıntı regime_frame içinde). Uygulamada "Rejim" sekmesi.
"""
import numpy as np
import pandas as pd

from indicators import atr, rsi

STATE = {1: "up", 0: "flat", -1: "down", 9: "mixed"}


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """Wilder ADX: trendin gücü (yön değil). 20 altı trend yok, 25 üstü trend var."""
    h, l, c = df["high"], df["low"], df["close"]
    up, dn = h.diff(), -l.diff()
    pdm = up.where((up > dn) & (up > 0), 0.0)
    ndm = dn.where((dn > up) & (dn > 0), 0.0)
    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    a = lambda x: x.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    atr_ = a(tr)
    pdi, ndi = 100 * a(pdm) / atr_, 100 * a(ndm) / atr_
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    return a(dx)


def regime_frame(df: pd.DataFrame, rc: dict) -> dict:
    """Rejime göre strateji (ADX 14 + EMA 20/50). Bütün kararlar günlük KAPANIŞA göre.

    Güvenlik filtreleri (hepsi için): sinyal mumunda hacim ≥ son 20 mum ortalamasının 1,2 katı;
    stop ve hedef ATR(14) ile.
    Rejim: yükselen  ADX > 25, fiyat > EMA50, EMA20 > EMA50
           düşen     ADX > 25, fiyat < EMA50, EMA20 < EMA50
           yatay     ADX ≤ 25
           geçiş     ADX > 25 ama EMA'lar uyumsuz (işlem yok)
    A (tip 1, alım)       : yükselende son 3 mumda EMA20'ye dokunmuş, kapanış EMA20 üstünde yeşil mum,
                            RSI 40–65 ve yukarı dönmüş, hacimli. Stop 2 ATR altı, hedef 3,5 ATR,
                            çıkış: EMA20 altında art arda 2 kapanış.
    B (tip 2, açığa satış): düşende son 3 mumda EMA20'ye yükselmiş, kapanış EMA20 altında kırmızı mum,
                            RSI 35–60 ve aşağı dönmüş, hacimli. Stop 2 ATR üstü, hedef 3 ATR aşağı,
                            çıkış: EMA20 üstünde kapanış.
    C (tip 3, alım)       : yatayda son 2 mumda alt Bollinger'e (20, 2) dokunmuş, RSI 35 altından yukarı
                            dönmüş, hacimli; üst banda uzaklık / 1,5 ATR ≥ 1,5 (risk/ödül). Stop 1,5 ATR altı,
                            hedef üst Bollinger, çıkış: RSI > 68 ya da rejim düşene döner."""
    c, o, h, l = df["close"], df["open"], df["high"], df["low"]
    v = df["volume"] if "volume" in df else pd.Series(np.nan, index=df.index)
    e20 = c.ewm(span=20, adjust=False, min_periods=20).mean()
    e50 = c.ewm(span=50, adjust=False, min_periods=50).mean()
    ad, r, A = adx(df, 14), rsi(c, 14), atr(df, 14)
    mid, sd = c.rolling(20).mean(), c.rolling(20).std(ddof=0)
    ub, lb = mid + 2 * sd, mid - 2 * sd
    vm = float(rc.get("vol_mult", 1.2))
    vavg = v.rolling(20, min_periods=20).mean().shift(1)
    vol_ok = (v >= vm * vavg) if v.notna().any() else pd.Series(True, index=df.index)
    at = float(rc.get("adx_trend", 25))
    trend = ad > at
    up = trend & (c > e50) & (e20 > e50)
    dn = trend & (c < e50) & (e20 < e50)
    side = ad <= at
    ready = ad.notna() & e50.notna()
    st = pd.Series(np.select([~ready, up, dn, side], [9, 1, -1, 0], 9), index=df.index)
    r1, r2 = r.shift(1), r.shift(2)
    r_up = (r > r1) & (r1 <= r2)
    r_dn = (r < r1) & (r1 >= r2)
    touch_lo = (l <= e20) | (l.shift(1) <= e20.shift(1)) | (l.shift(2) <= e20.shift(2))
    touch_hi = (h >= e20) | (h.shift(1) >= e20.shift(1)) | (h.shift(2) >= e20.shift(2))
    eA = up & touch_lo & (c > e20) & (c > o) & r.between(40, 65) & r_up & vol_ok
    eB = dn & touch_hi & (c < e20) & (c < o) & r.between(35, 60) & r_dn & vol_ok
    touch_bb = (l <= lb) | (l.shift(1) <= lb.shift(1))
    rr = (ub - c) / (1.5 * A)
    eC = side & touch_bb & (r1 < 35) & (r > r1) & vol_ok & (rr >= float(rc.get("min_rr", 1.5)))
    if not rc.get("short", True):
        eB = eB & False
    eA, eB, eC = eA.fillna(False), eB.fillna(False), eC.fillna(False)
    sig = eA | eB | eC
    tip = pd.Series(np.select([eA, eB, eC], [1, 2, 3], 0), index=df.index)
    x1 = ((c < e20) & (c.shift(1) < e20.shift(1))).fillna(False).to_numpy(bool)
    x2 = (c > e20).fillna(False).to_numpy(bool)
    x3 = ((r > 68) | (st == -1)).fillna(False).to_numpy(bool)
    spec = {1: {"side": 1, "stop": 2.0, "tgt": 3.5},
            2: {"side": -1, "stop": 2.0, "tgt": 3.0},
            3: {"side": 1, "stop": 1.5, "tgt_arr": ub.shift(1).to_numpy(float)}}   # hedef: bir önceki günün üst bandı
    stp = pd.Series(np.select([eA, eB, eC], [c - 2 * A, c + 2 * A, c - 1.5 * A], np.nan), index=df.index)
    tgt = pd.Series(np.select([eA, eB, eC], [c + 3.5 * A, c - 3 * A, ub], np.nan), index=df.index)
    return {"sig": sig, "tip": tip, "state": st, "e50": e50, "x": {1: x1, 2: x2, 3: x3}, "spec": spec,
            "det": {"tip": tip.where(sig), "rsi": r, "adx": ad, "stp": stp, "tgt": tgt}}


def now_state(df: pd.DataFrame, rf: dict) -> list:
    """Bugün: [durum, kaç gündür bu durumda, EMA50'ye uzaklık %, bu durum başladığından beri getiri %, ADX]"""
    st = rf["state"].to_numpy()
    cur = int(st[-1])
    k = len(st) - 1
    while k > 0 and int(st[k - 1]) == cur:
        k -= 1
    c = df["close"]
    f = lambda v: None if v is None or pd.isna(v) else round(float(v), 1)
    return [cur, len(st) - k, f((c.iloc[-1] / rf["e50"].iloc[-1] - 1) * 100),
            f((c.iloc[-1] / c.iloc[max(k - 1, 0)] - 1) * 100), f(rf["det"]["adx"].iloc[-1])]
