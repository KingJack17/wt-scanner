"""Rejim stratejisi (WaveTrend'den bağımsız): hissenin kendi durumuna göre işlem.

  yükseliş: fiyat > 200G, 50G > 200G, 200G yukarı eğimli
  düşüş   : fiyat < 200G, 50G < 200G, 200G aşağı eğimli
  yatay   : ikisi de değil, ADX < adx_max ve 200G neredeyse düz
  karışık : hiçbiri (geçiş dönemi) — işlem yok

Geçmiş testi ve işlem simülasyonu perf.py / sim.py içinden çalışır; uygulamada ayrı "Rejim" sekmesinde gösterilir.
"""
import numpy as np
import pandas as pd

from context import sma
from indicators import rsi

STATE = {1: "up", 0: "side", -1: "down", 9: "mixed"}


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
    """Hissenin kendi rejimi + rejime göre giriş/çıkış.
    yükseliş: fiyat > 200G, 50G > 200G, 200G yukarı eğimli
    düşüş   : fiyat < 200G, 50G < 200G, 200G aşağı eğimli
    yatay   : ikisi de değil, ADX < adx_max ve 200G neredeyse düz
    Giriş  — yükselişte: RSI(2) ilk kez 10'un altına iner (trend içinde kısa geri çekilme)
             yatayda  : fiyat 60 günlük bandın alt %20'sinde, RSI(14) < 40 ve gün yükselişle kapanır (destekten dönüş)
             düşüşte  : giriş yok
    Çıkış  — yükseliş girişleri: kapanış 200G altına inerse (+ ortak ATR stopları)
             yatay girişleri    : fiyat bandın üst %20'sine ulaşırsa ya da rejim düşüşe dönerse"""
    c = df["close"]
    s50, s200 = sma(c, 50), sma(c, 200)
    slope = s200 / s200.shift(int(rc.get("slope_bars", 20))) - 1
    flat = float(rc.get("flat_slope", 0.02))
    up = (c > s200) & (s50 > s200) & (slope > 0)
    dn = (c < s200) & (s50 < s200) & (slope < 0)
    ad = adx(df, 14)
    side = ~up & ~dn & (ad < float(rc.get("adx_max", 20))) & (slope.abs() < flat)
    r2, r14 = rsi(c, 2), rsi(c, 14)
    band = int(rc.get("band", 60))
    hi, lo = df["high"].rolling(band, min_periods=band).max(), df["low"].rolling(band, min_periods=band).min()
    pos = (c - lo) / (hi - lo).replace(0, np.nan)
    lvl = float(rc.get("rsi2_max", 10))
    e_up = up & (r2 < lvl) & ~(r2.shift(1) < lvl)
    e_sd = side & (pos < 0.2) & (r14 < 40) & (c > c.shift(1))
    e_sd = e_sd & ~e_sd.shift(1, fill_value=False)
    st = pd.Series(np.select([up.fillna(False), dn.fillna(False), side.fillna(False)], [1, -1, 0], 9), index=df.index)
    sig = (e_up | e_sd).fillna(False)
    tip = pd.Series(np.where(e_up.fillna(False), 1, 2), index=df.index)
    x_up = (c < s200).fillna(False)
    x_sd = ((pos > 0.8) | dn).fillna(False)
    return {"sig": sig, "tip": tip, "state": st, "slope": slope, "x": {1: x_up.to_numpy(bool), 2: x_sd.to_numpy(bool)},
            "det": {"tip": tip.where(sig), "r2": r2, "pos": pos * 100, "adx": ad}}



def now_state(df: pd.DataFrame, rf: dict) -> list:
    """Bugünkü durum: [durum, kaç gündür, 200G'ye uzaklık %, 200G eğimi % (20 gün), ADX]"""
    st = rf["state"].to_numpy()
    cur = int(st[-1])
    days = 1
    for v in st[-2::-1]:
        if int(v) != cur:
            break
        days += 1
    c = df["close"]
    s200 = sma(c, 200)
    f = lambda v: None if v is None or pd.isna(v) else round(float(v), 1)
    return [cur, days, f((c.iloc[-1] / s200.iloc[-1] - 1) * 100), f(rf["slope"].iloc[-1] * 100), f(rf["det"]["adx"].iloc[-1])]
