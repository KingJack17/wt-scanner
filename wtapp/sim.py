"""İşlem simülasyonu: sinyali gerçekten uygulasaydık ne olurdu.

Kurallar (config.yaml → simulation):
  giriş   : sinyal barından sonraki barın AÇILIŞI
  ilk stop: giriş − stop_atr × ATR (ATR sinyal günündeki değer)
  iz süren: girişten beri en yüksek kapanış − trail_atr × ATR; stop sadece yukarı gider
  süre    : en fazla max_hold bar tutulur, sonra kapanıştan satılır
  boşluk  : fiyat stopun altında açılırsa satış açılıştan (daha kötü fiyattan)
  maliyet : alım + satım toplamı cost_pct (komisyon + makas)
  aynı sembolde açık işlem varken gelen yeni sinyaller atlanır

Portföy testi: aynı anda en fazla `slots` pozisyon, her biri portföyün 1/slots'u.
Aynı gün boş yerden fazla sinyal varsa işlem hacmi (fiyat × adet) yüksek olanlar önce alınır.
Boş yer nakitte bekler (faiz geliri yok). Temettüler dahil değil (endeks için de).
"""
import heapq

import numpy as np
import pandas as pd

WHY = {"s": "stop", "t": "iz süren stop", "z": "süre doldu", "k": "kural", "o": "açık"}


def sim_cfg(cfg: dict, market: str | None) -> dict:
    s = cfg.get("simulation") or {}
    cost = s.get("cost_pct", 0.2)
    if isinstance(cost, dict):
        cost = cost.get(market or "", cost.get("default", 0.2))
    return {"enabled": bool(s.get("enabled", True)), "stop_atr": float(s.get("stop_atr", 2.0)),
            "trail_atr": float(s.get("trail_atr", 3.0)), "max_hold": int(s.get("max_hold", 120)),
            "slots": int(s.get("slots", 10)), "cost": float(cost), "recent": int(s.get("recent", 30))}


def trades_for(sig_idx, o, h, l, c, a, sc: dict, types=None, exits=None) -> list[tuple]:
    """Bir sembolün sinyal barlarından işlemler.
    types/exits (opsiyonel): sinyal tipine göre çıkış koşulu (bool dizisi, kapanışta doğruysa ertesi açılışta sat).
    Döndürür: [(i sinyal barı, e giriş barı, x çıkış barı, giriş fiyatı, çıkış fiyatı, neden)]
    neden: s=ilk stop, t=iz süren stop, z=süre, k=kural (strateji çıkışı), o=açık"""
    L = len(c)
    out, busy = [], -1
    sa, ta, mh = sc["stop_atr"], sc["trail_atr"], sc["max_hold"]
    for i in sig_idx:
        i = int(i)
        if i < busy:          # bu sembolde hâlâ pozisyon var
            continue
        e = i + 1
        if e >= L:
            break
        A, px = a[i], o[e]
        if not (np.isfinite(A) and np.isfinite(px)) or px <= 0 or A <= 0:
            continue
        s0 = px - sa * A
        end = min(e + mh, L)
        cl = c[e:end]
        stop = np.empty(len(cl))
        stop[0] = s0
        if len(cl) > 1:
            # j günündeki stop: j'den ÖNCEKİ kapanışların en yükseği − trail × ATR
            stop[1:] = np.maximum(s0, np.fmax.accumulate(cl[:-1]) - ta * A)
        hit = np.flatnonzero(l[e:end] <= stop)
        xs = None
        if exits is not None and types is not None:
            xs = exits.get(int(types[i]))
        if xs is not None:
            # kural çıkışı: j kapanışında koşul doğru → j+1 açılışında sat (stop daha önce değmediyse)
            xj = np.flatnonzero(xs[e:end - 1])
            if len(xj):
                xk = int(xj[0]) + 1                      # çıkış barı (e'ye göre)
                if not len(hit) or hit[0] >= xk:
                    x = e + xk
                    out.append((i, e, x, float(px), float(o[x]), "k"))
                    busy = x
                    continue
        if len(hit):
            k = int(hit[0])
            x = e + k
            xp = float(np.fmin(o[x], stop[k])) if k > 0 else float(stop[k])
            why = "t" if stop[k] > s0 * (1 + 1e-9) else "s"
        elif end - e >= mh:
            x, xp, why = end - 1, float(c[end - 1]), "z"
        else:
            x, xp, why = L - 1, float(c[L - 1]), "o"
        out.append((i, e, x, float(px), xp, why))
        busy = x
    return out


def _path(e, x, px, xp, c, cost, closed=True):
    """İşlemin günlük getirileri (e..x), maliyet giriş ve çıkış gününe yarı yarıya."""
    prev = np.r_[px, c[e:x]]
    cur = np.array(c[e:x + 1], dtype=float)
    cur[-1] = xp
    r = cur / prev - 1
    r[0] -= cost / 200
    if closed:
        r[-1] -= cost / 200
    return np.nan_to_num(r)


def _pstats(ret: np.ndarray, used: np.ndarray | None, slots: int, n: int | None, ppy: float) -> dict:
    eq = np.cumprod(1 + ret)
    peak = np.maximum.accumulate(np.r_[1.0, eq])[1:]
    dd = float((eq / peak - 1).min()) if len(eq) else 0.0
    yrs = len(ret) / ppy if len(ret) else 0
    tot = float(eq[-1] - 1) if len(eq) else 0.0
    cagr = (1 + tot) ** (1 / yrs) - 1 if yrs > 0.5 and tot > -1 else None
    out = {"tot": round(tot * 100, 1), "cagr": None if cagr is None else round(cagr * 100, 1),
           "dd": round(dd * 100, 1)}
    if used is not None:
        out["exp"] = round(float(used.mean() / slots * 100), 0)
    if n is not None:
        out["n"] = int(n)
    return out


def _tstats(rows: list[dict]) -> dict | None:
    rows = [t for t in rows if t["why"] != "o"]
    if not rows:
        return None
    r = np.array([t["r"] for t in rows])
    w, ls = r[r > 0], r[r <= 0]
    ex = np.array([t["xb"] for t in rows if t.get("xb") is not None])
    why = {k: round(100 * sum(t["why"] == k for t in rows) / len(rows)) for k in ("s", "t", "z", "k")}
    return {"n": len(rows), "win": round(float((r > 0).mean() * 100), 1), "avg": round(float(r.mean()), 2),
            "med": round(float(np.median(r)), 2), "aw": round(float(w.mean()), 2) if len(w) else None,
            "al": round(float(ls.mean()), 2) if len(ls) else None,
            "pf": round(float(w.sum() / -ls.sum()), 2) if len(ls) and ls.sum() < 0 else None,
            "hb": round(float(np.mean([t["hb"] for t in rows])), 1),
            "xb": round(float(ex.mean()), 2) if len(ex) else None,
            "xbw": round(float((ex > 0).mean() * 100), 1) if len(ex) else None,
            "days": len({t["d"] for t in rows}), "mon": len({t["d"][:7] for t in rows}), "why": why}


class Sim:
    """perf.backtest içindeki sembol döngüsünden beslenir, sonunda result() ile özet verir."""

    def __init__(self, cfg: dict, market: str | None, bench: pd.DataFrame | None, b_above: pd.Series | None,
                 crypto: bool = False):
        self.sc = sim_cfg(cfg, market)
        self.trades: dict[str, list[dict]] = {}
        self.arrs: dict[str, tuple] = {}
        self.ppy = 365.0 if crypto else 252.0
        self.bench = bench
        self.bname = (bench.attrs.get("name") if bench is not None else None) or "Endeks"
        self.ba = b_above.astype(float) if b_above is not None and len(b_above) else None
        if bench is not None and len(bench):
            self.cal = pd.DatetimeIndex(bench.index)
        else:
            self.cal = None
        self._dates = set()

    def add(self, sym: str, df: pd.DataFrame, a: np.ndarray, sigs: dict):
        """sigs: {strateji: sinyal bar indeksleri}"""
        if not self.sc["enabled"] or not sigs:
            return
        o = df["open"].to_numpy(float) if "open" in df else df["close"].to_numpy(float)
        h, l, c = df["high"].to_numpy(float), df["low"].to_numpy(float), df["close"].to_numpy(float)
        o = np.where(np.isfinite(o) & (o > 0), o, c)
        idx = pd.DatetimeIndex(df.index)
        dv = None
        if "volume" in df:
            dv = (df["close"] * df["volume"]).rolling(20, min_periods=5).mean().to_numpy(float)
        rg = None
        if self.ba is not None:
            pos = self.ba.index.searchsorted(idx, side="right") - 1
            rg = np.where(pos >= 0, self.ba.to_numpy(float)[np.clip(pos, 0, None)], np.nan)
        bx = None
        if self.bench is not None and len(self.bench):
            bc = self.bench["close"]
            pos = bc.index.searchsorted(idx, side="right") - 1
            bv = bc.to_numpy(float)
            bx = np.where(pos >= 0, bv[np.clip(pos, 0, None)], np.nan)
        used = False
        for k, si in sigs.items():
            types = exits = None
            if isinstance(si, dict):
                si, types, exits = si["i"], si.get("t"), si.get("x")
            if si is None or not len(si):
                continue
            for (i, e, x, px, xp, why) in trades_for(si, o, h, l, c, a, self.sc, types, exits):
                r = (xp / px - 1) * 100 - (self.sc["cost"] if why != "o" else self.sc["cost"] / 2)
                xb = None
                if bx is not None and np.isfinite(bx[i]) and np.isfinite(bx[x]) and bx[i] > 0:
                    xb = round(r - (bx[x] / bx[i] - 1) * 100, 2)
                self.trades.setdefault(k, []).append({
                    "s": sym, "d": str(idx[i].date()), "ed": str(idx[e].date()), "xd": str(idx[x].date()),
                    "r": round(float(r), 2), "why": why, "hb": int(x - e + 1), "xb": xb,
                    "rg": None if rg is None or not np.isfinite(rg[i]) else int(rg[i]),
                    "_e": e, "_x": x, "_px": px, "_xp": xp,
                    "_p": float(dv[i]) if dv is not None and np.isfinite(dv[i]) else 0.0})
                used = True
        if used:
            self.arrs[sym] = (idx, c)
            if self.cal is None:
                self._dates.update(idx)

    # ------------------------------------------------------------ portföy
    def _portfolio(self, rows: list[dict], cal: pd.DatetimeIndex, t0: int, maps: dict):
        slots, cost = self.sc["slots"], self.sc["cost"]
        cands = []
        for t in rows:
            m = maps[t["s"]]
            ei, xi = m[t["_e"]], m[t["_x"]]
            if ei < t0:
                continue
            cands.append((ei, -t["_p"], t["s"], xi, t))
        cands.sort(key=lambda z: (z[0], z[1], z[2]))
        heap, taken = [], []
        for ei, _, _, xi, t in cands:
            while heap and heap[0] < ei:
                heapq.heappop(heap)
            if len(heap) < slots:
                heapq.heappush(heap, xi)
                taken.append(t)
        ret = np.zeros(len(cal))
        used = np.zeros(len(cal))
        for t in taken:
            idx, c = self.arrs[t["s"]]
            p = _path(t["_e"], t["_x"], t["_px"], t["_xp"], c, cost, t["why"] != "o")
            ci = maps[t["s"]][t["_e"]:t["_x"] + 1]
            ok = ci >= 0
            np.add.at(ret, ci[ok], p[ok])
            np.add.at(used, ci[ok], 1)
        return ret / slots, used, len(taken)

    def result(self) -> dict | None:
        if not self.trades:
            return None
        sc = self.sc
        cal = self.cal if self.cal is not None else pd.DatetimeIndex(sorted(self._dates))
        if not len(cal):
            return None
        # başlangıç: endeksin 200G ortalaması belli olduğu ilk gün (bütün stratejiler aynı dönemde)
        t0 = 0
        if self.ba is not None and len(self.ba.dropna()):
            t0 = int(cal.searchsorted(self.ba.dropna().index[0]))
        if t0 >= len(cal) - 20:
            return None
        maps = {}
        for s, (idx, _) in self.arrs.items():
            m = cal.get_indexer(idx)
            # takvimde olmayan günler (nadir): bir sonraki takvim gününe
            miss = m < 0
            if miss.any():
                m[miss] = np.clip(cal.searchsorted(idx[miss]), 0, len(cal) - 1)
            maps[s] = m
        cal_p = cal[t0:]
        out = {"rules": {k: sc[k] for k in ("stop_atr", "trail_atr", "max_hold", "slots", "cost")},
               "bench": self.bname, "start": str(cal_p[0].date()), "end": str(cal_p[-1].date()),
               "strats": {}, "base": {}}
        curves, yrs = {}, {}

        # endeks: al-tut ve "endeks 200G üstündeyse tut, altındaysa nakit"
        if self.bench is not None and len(self.bench):
            bc = self.bench["close"].reindex(cal).ffill().to_numpy(float)
            br = np.r_[0.0, bc[1:] / bc[:-1] - 1][t0:]
            br = np.nan_to_num(br)
            br[0] = 0.0                                                   # başlangıç: ilk günün kapanışı
            out["base"]["bh"] = _pstats(br, None, 1, None, self.ppy)
            curves["bh"] = br
            if self.ba is not None:
                ab = self.ba.reindex(cal).ffill().to_numpy(float)
                hold = np.r_[0.0, np.nan_to_num(ab[:-1])][t0:]          # dünkü kapanışa göre karar
                mr = br * hold
                sw = np.abs(np.diff(np.r_[0.0, hold]))
                mr = mr - sw * sc["cost"] / 200
                out["base"]["ma"] = _pstats(mr, hold, 1, int(sw.sum()), self.ppy)
                curves["ma"] = mr

        for k, rows in self.trades.items():
            rows.sort(key=lambda t: (t["d"], t["s"]))
            closed = [t for t in rows if t["why"] != "o"]
            ds = sorted(t["d"] for t in closed)
            cut = ds[len(ds) // 2] if ds else None
            for t in closed:
                t["hf"] = 1 if cut and t["d"] < cut else 2
            g = {"all": closed, "up": [t for t in closed if t["rg"] == 1], "dn": [t for t in closed if t["rg"] == 0],
                 "h1": [t for t in closed if t["hf"] == 1], "h2": [t for t in closed if t["hf"] == 2]}
            for r_, nm in ((1, "up"), (0, "dn")):
                for hf in (1, 2):
                    g[f"{nm}_h{hf}"] = [t for t in closed if t["rg"] == r_ and t["hf"] == hf]
            pf = {}
            r_all, u_all, n_all = self._portfolio(rows, cal, t0, maps)
            pf["all"] = _pstats(r_all[t0:], u_all[t0:], sc["slots"], n_all, self.ppy)
            curves[k] = r_all[t0:]
            if self.ba is not None:
                r_up, u_up, n_up = self._portfolio([t for t in rows if t["rg"] == 1], cal, t0, maps)
                pf["up"] = _pstats(r_up[t0:], u_up[t0:], sc["slots"], n_up, self.ppy)
                curves[k + "_up"] = r_up[t0:]
            rec = sorted(rows, key=lambda t: (t["ed"], t["s"]), reverse=True)[: sc["recent"]]
            out["strats"][k] = {
                "groups": {gk: _tstats(v) for gk, v in g.items()}, "pf": pf, "split": cut,
                "open": sum(t["why"] == "o" for t in rows),
                "recent": [{kk: t[kk] for kk in ("s", "ed", "xd", "r", "why", "hb", "xb")} for t in rec]}

        # haftalık eğri (100'den başlar) ve yıllık getiriler
        if curves:
            df = pd.DataFrame({k: np.cumprod(1 + v) for k, v in curves.items()}, index=cal_p)
            wk = df.resample("W-FRI").last().dropna(how="all")
            out["curve"] = {"t": [int(pd.Timestamp(t).timestamp()) for t in wk.index],
                            **{k: [round(float(v) * 100, 2) for v in wk[k].to_numpy()] for k in wk.columns}}
            ye = df.groupby(df.index.year).last()
            prev = np.vstack([np.ones((1, ye.shape[1])), ye.to_numpy()[:-1]])
            yr = (ye.to_numpy() / prev - 1) * 100
            out["yr"] = {"t": [str(t) for t in ye.index],
                         "first": str(cal_p[0].date()),
                         **{k: [round(float(v), 1) for v in yr[:, j]] for j, k in enumerate(ye.columns)}}
        return out
