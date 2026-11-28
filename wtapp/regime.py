"""Supertrend taraması (uygulamada "Supertrend" sekmesi; dosya/anahtar adı geriye uyumluluk için "regime").

  yukarı (yeşil) : Supertrend yükseliş yönünde
  aşağı (kırmızı): Supertrend düşüş yönünde
  yatay (gri)    : ADX < flat_adx — trend zayıf, Supertrend sık yön değiştirir
Sinyal: Supertrend aşağıdan yukarı döndüğü gün. Çıkış: aşağı döndüğü gün (ertesi açılış).
"""
import numpy as np
import pandas as pd

from indicators import supertrend

STATE = {1: "up", 0: "flat", -1: "down", 9: "none"}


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
    """Supertrend taraması.
    durum   : 1 = Supertrend yukarı (yeşil), -1 = aşağı (kırmızı),
              0 = yatay: ADX < flat_adx (trend zayıf, Supertrend sık yön değiştirir; gri)
    giriş   : Supertrend aşağıdan yukarı döndüğü gün (kapanış çizgiyi yukarı keser)
    çıkış   : Supertrend aşağı döndüğü gün → ertesi açılışta sat (+ işlem testinin ortak ATR stopları)"""
    n, mult = int(rc.get("st_atr", 10)), float(rc.get("st_mult", 3.0))
    line, d = supertrend(df, n, mult)
    d = d.astype(int)
    ad = adx(df, 14)
    fa = float(rc.get("flat_adx", 20))
    ok = line.notna() & (d != 0)
    st = pd.Series(np.where(~ok, 9, np.where(ad < fa, 0, d)), index=df.index)
    flip_up = ok & (d == 1) & (d.shift(1) == -1)
    sig = flip_up.fillna(False)
    if rc.get("min_adx"):
        sig = sig & (ad >= float(rc["min_adx"]))
    tip = pd.Series(1, index=df.index)
    x_dn = (ok & (d == -1)).to_numpy(bool)
    c = df["close"]
    return {"sig": sig, "tip": tip, "state": st, "line": line, "dir": d, "x": {1: x_dn},
            "det": {"ln": line, "dist": (c / line - 1) * 100, "adx": ad}}


def now_state(df: pd.DataFrame, rf: dict) -> list:
    """Bugün: [durum, Supertrend kaç gündür bu yönde, çizgiye uzaklık %, son dönüşten beri getiri %, ADX]"""
    d = rf["dir"].to_numpy()
    cur = int(d[-1])
    k = len(d) - 1
    while k > 0 and int(d[k - 1]) == cur:
        k -= 1
    c = df["close"]
    f = lambda v: None if v is None or pd.isna(v) else round(float(v), 1)
    return [int(rf["state"].iloc[-1]), len(d) - k, f((c.iloc[-1] / rf["line"].iloc[-1] - 1) * 100),
            f((c.iloc[-1] / c.iloc[k] - 1) * 100), f(rf["det"]["adx"].iloc[-1])]
