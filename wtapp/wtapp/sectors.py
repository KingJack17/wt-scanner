"""Sektör liderleriyle korelasyon.

Her hisse için (günlük getiri, son ~6 ay):
- sektör endeksi / ETF'i ile korelasyon ve beta (US: XLK, XLF…; BIST: XBANK, XUSIN, XUTEK, yoksa XU100)
- sektörün lider hisseleriyle korelasyon (config.yaml → sectors.leaders; listede yoksa aynı sektörün
  en yüksek işlem hacimli hisseleri)
- son ~3 ayda sektörüne göre göreli performans
Kripto için: kendi grubunun liderleri (Katman 1, DeFi, Meme…) ve BTC/ETH.
"""
import logging

import numpy as np
import pandas as pd

log = logging.getLogger("sectors")

# demo profilleri Türkçe sektör adı kullanıyor; gerçek veride Yahoo İngilizce verir
TR2EN = {"Teknoloji": "Technology", "Sağlık": "Healthcare", "Finans": "Financial Services", "Enerji": "Energy",
         "Sanayi": "Industrials", "Tüketim": "Consumer Cyclical"}


def _r(v, nd=2):
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else round(float(v), nd)


def _ret(close: pd.Series, n: int) -> pd.Series:
    return np.log(close.astype(float)).diff().tail(n + 1).iloc[1:]


def _corr_beta(a: pd.Series, b: pd.Series, minn: int):
    j = pd.concat([a, b], axis=1, join="inner").dropna()
    if len(j) < minn or j.iloc[:, 1].std() == 0 or j.iloc[:, 0].std() == 0:
        return None, None
    c = float(j.iloc[:, 0].corr(j.iloc[:, 1]))
    beta = float(j.iloc[:, 0].cov(j.iloc[:, 1]) / j.iloc[:, 1].var())
    return c, beta


def _perf(close: pd.Series, n: int):
    close = close.dropna()
    if len(close) <= n:
        return None
    return (float(close.iloc[-1]) / float(close.iloc[-1 - n]) - 1) * 100


def crypto_group(base: str, groups: dict) -> str | None:
    for g, bases in (groups or {}).items():
        if base in bases:
            return g
    return None


class SectorRef:
    """Bir piyasa taraması için referans seriler ve lider seçimi."""

    def __init__(self, market: str, cfg: dict, universe: dict, profiles: dict, demo: bool = False):
        self.market, self.cfg, self.universe, self.profiles = market, cfg, universe, profiles or {}
        sc = cfg.get("sectors") or {}
        self.sc = sc
        self.win = int(sc.get("window", 126))
        self.rel = int(sc.get("rel_days", 63))
        self.ref = {}           # id → günlük kapanış
        self.demo = demo
        px = cfg.get("_macro_px") or {}
        if market == "us":
            ids = sorted(set((sc.get("us_etf") or {}).values()))
            for i in ids:
                if i in px:
                    self.ref[i] = px[i]
            miss = [i for i in ids if i not in self.ref]
            if miss and not demo:
                self._download(miss)
        elif market == "bist":
            ids = sorted(set((sc.get("bist_index") or {}).values()))
            for i in ids:
                if i in px:
                    self.ref[i] = px[i]
            miss = [i for i in ids if i not in self.ref]
            if miss and not demo:
                self._download(miss)
            if demo and "XU100.IS" in px:
                self.ref["XU100.IS"] = px["XU100.IS"]
        self._leader_cache = {}

    def _download(self, ids):
        try:
            from data import _yf_download
            raw = _yf_download(ids, "2y", 20)
            for k, df in raw.items():
                self.ref[k] = df["close"].astype(float)
        except Exception as e:
            log.warning("  sektör endeksleri alınamadı: %s", e)

    # ------------------------------------------------------------ yardımcılar
    def close(self, sym):
        d = self.universe.get(sym) or {}
        df = d.get("daily")
        return None if df is None or not len(df) else df["close"]

    def sector_of(self, sym):
        if self.market == "crypto":
            return crypto_group(sym.split("/")[0], self.sc.get("crypto_groups"))
        sec = (self.profiles.get(sym) or {}).get("sec")
        return TR2EN.get(sec, sec)

    def ref_for(self, sec):
        if self.market == "us":
            i = (self.sc.get("us_etf") or {}).get(sec)
        elif self.market == "bist":
            m = self.sc.get("bist_index") or {}
            i = m.get(sec) if m.get(sec) in self.ref else m.get("default")
        else:
            return None
        if self.demo and i not in self.ref and self.market == "us":
            # demo: ETF yok → aynı sektörün eşit ağırlıklı ortalaması
            return None
        return i if i in self.ref else None

    def _by_name(self, base):
        """Evrendeki sembol adı (kripto: BTC → BTC/USDT)."""
        if self.market != "crypto":
            return base if base in self.universe else None
        return next((k for k in self.universe if k.split("/")[0] == base), None)

    def leaders(self, sec):
        if sec in self._leader_cache:
            return self._leader_cache[sec]
        out = []
        if self.market == "crypto":
            mk = set(self.sc.get("crypto_market", ["BTC", "ETH"]))
            bases = [b for b in (self.sc.get("crypto_groups") or {}).get(sec, []) if b not in mk]
            bases = [b for b in bases if self._by_name(b)][:3]
        else:
            bases = ((self.sc.get("leaders") or {}).get(self.market) or {}).get(sec, [])
        out = [s for s in (self._by_name(b) for b in bases) if s]
        if len(out) < 2 and self.market != "crypto" and sec:
            # yedek: aynı sektördeki en yüksek ortalama işlem hacimli hisseler (profil bilgisi olanlar arasından)
            cands = []
            for s, p in self.profiles.items():
                if TR2EN.get(p.get("sec"), p.get("sec")) != sec or s in out:
                    continue
                df = (self.universe.get(s) or {}).get("daily")
                if df is None or len(df) < 60:
                    continue
                dv = float((df["close"] * df["volume"]).tail(50).mean())
                cands.append((dv, s))
            out += [s for _, s in sorted(cands, reverse=True)[: 3 - len(out)]]
        self._leader_cache[sec] = out
        return out

    # ------------------------------------------------------------ sembol başına
    def ctx(self, sym) -> dict | None:
        c = self.close(sym)
        if c is None or len(c) < 60:
            return None
        r = _ret(c, self.win)
        minn = int(min(self.win, len(r)) * 0.7)
        sec = self.sector_of(sym)
        out = {"sec": sec}
        ref = self.ref_for(sec) if sec else None
        if ref:
            rr = _ret(self.ref[ref], self.win + 5)
            cc, bb = _corr_beta(r, rr, minn)
            if cc is not None:
                p1, p2 = _perf(c, self.rel), _perf(self.ref[ref], self.rel)
                out["ref"] = [ref, _r(cc), _r(bb), _r(p1 - p2, 1) if p1 is not None and p2 is not None else None]
        lead = []
        for L in self.leaders(sec) if sec else []:
            if L == sym:
                continue
            lc = self.close(L)
            if lc is None:
                continue
            cc, _ = _corr_beta(r, _ret(lc, self.win + 5), minn)
            if cc is not None:
                lead.append([L.split("/")[0] if self.market == "crypto" else L, _r(cc)])
        if lead:
            out["lead"] = lead
            out["avg"] = _r(np.mean([x[1] for x in lead]))
        if self.market == "crypto":
            mk = []
            for b in self.sc.get("crypto_market", ["BTC", "ETH"]):
                s2 = self._by_name(b)
                if not s2 or s2 == sym:
                    continue
                cc, bb = _corr_beta(r, _ret(self.close(s2), self.win + 5), minn)
                if cc is not None:
                    mk.append([b, _r(cc), _r(bb)])
            if mk:
                out["mkt"] = mk
            if not sec:
                out["sec"] = None
        if not out.get("ref") and not out.get("lead") and not out.get("mkt"):
            return None
        out["win"] = self.win
        return out
