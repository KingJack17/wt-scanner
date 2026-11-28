"""Web uygulaması için JSON çıktısı.

state/data/meta.json                     → genel bilgi (tarama zamanı, WT parametreleri, varsayılanlar)
state/data/{market}_{tf}.json            → 2 liste + listedeki her sembol için son N bar (kırılım hesabı)
state/data/bars/{market}_{tf}/{SYM}.json → grafik için uzun geçmiş
"""
import json
import os
import re
import shutil
from datetime import datetime, timezone

import pandas as pd

from context import lens_for, symbol_ctx
from macro import diversification, symbol_fx
from sectors import SectorRef

EPOCH = pd.Timestamp("1970-01-01")


def _safe(sym: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", sym)


def _r(x: float) -> float:
    """4-5 anlamlı basamak: dosya boyutunu küçük tutar."""
    if x == 0 or pd.isna(x):
        return 0
    a = abs(x)
    nd = 3 if a >= 100 else 4 if a >= 10 else 5 if a >= 1 else 7 if a >= 0.01 else 10
    return round(float(x), nd)


def _pack(df: pd.DataFrame, n: int, intraday: bool = False, rg: pd.Series | None = None) -> dict:
    df = df.tail(n)
    idx = pd.to_datetime(df.index)
    if intraday:  # New York duvar saati, saniye (grafik saatleri ET gösterir)
        t = ((idx - EPOCH).total_seconds()).astype("int64").tolist()
    else:
        t = ((idx - EPOCH).days).astype(int).tolist()
    out = {
        "t": t,
        "o": [_r(v) for v in df["open"]],
        "h": [_r(v) for v in df["high"]],
        "l": [_r(v) for v in df["low"]],
        "c": [_r(v) for v in df["close"]],
    }
    if intraday:
        out["u"] = "s"
    if rg is not None:
        # rejim geçmişi: 1 yükseliş, 0 yatay, -1 düşüş, 9 geçiş (tarihe göre hizalı)
        out["rg"] = [int(v) for v in rg.reindex(df.index).fillna(9).astype(int)]
    return out


SHORT_KEYS = {  # satırları kısaltılmış anahtarlarla yaz
    "symbol": "s", "tv_symbol": "tv", "zone_level": "zl", "current_level": "cl", "wt1": "w1",
    "wt2": "w2", "peak_wt1": "pk", "close": "c", "first_seen_date": "fs", "last_seen_date": "ls",
    "bar_date": "bd", "bars_in_zone": "biz", "bars_since_exit": "bse", "status": "st",
}


FRAMES = {"daily": ("daily", "short"), "weekly": ("weekly", "long"), "4h": ("h4", "intraday")}


def export_market_tf(market: str, tf: str, universe: dict, lists: dict, cfg: dict,
                     watch=([], []), live: bool = False, profiles: dict | None = None,
                     strats: dict | None = None):
    frame, horizon = FRAMES[tf]
    intra = tf == "4h"
    ddir = cfg["data_dir"]
    ex = cfg.get("export", {})
    nc, nchart = ex.get("compact_bars", 150), ex.get("chart_bars", 400)
    bars_dir = os.path.join(ddir, "bars", f"{market}_{tf}")
    shutil.rmtree(bars_dir, ignore_errors=True)
    os.makedirs(bars_dir, exist_ok=True)

    out_lists, bars, syms = {}, {}, set()
    rgh = (cfg.get("_rg_hist") or {}).get(market, {}) if tf == "daily" else {}
    bar_date = None
    for side in ("oversold", "overbought"):
        rows = lists.get(f"{horizon}_{side}", [])
        out_lists[side] = [{SHORT_KEYS[k]: v for k, v in r.items() if k in SHORT_KEYS} for r in rows]
        for r in rows:
            syms.add(r["symbol"])
            bar_date = max(bar_date or r["bar_date"], r["bar_date"])
    wfound, wmissing = watch
    out_lists["watch"] = [{"s": s, "tv": universe[s]["tv"], "c": _r(float(universe[s][frame]["close"].iloc[-1]))}
                          for s in wfound if universe.get(s, {}).get(frame) is not None and len(universe[s][frame])]
    syms |= {r["s"] for r in out_lists["watch"]}
    strats = strats or {}
    syms |= {r["s"] for lst in strats.values() for r in lst if universe.get(r["s"], {}).get(frame) is not None}
    ctx = {}
    profiles = profiles or {}
    sref = None
    if tf != "4h" and (cfg.get("sectors") or {}).get("enabled", True):
        cache = cfg.setdefault("_sector_ref", {})
        try:
            sref = cache.get(market) or SectorRef(market, cfg, universe, profiles, cfg.get("_demo", False))
            sref.profiles = profiles
            cache[market] = sref
        except Exception:
            sref = None
    for s in syms:
        df = universe[s][frame]
        bars[s] = _pack(df, nc, intra)
        try:
            cx = symbol_ctx(df, tf, cfg)
        except Exception:
            cx = {}
        F = cfg.get("_fx")
        dd = universe[s].get("daily")
        if F is not None and dd is not None and len(dd) > 60:
            try:
                fx = symbol_fx(dd["close"], F)
                if fx:
                    cx["fx"] = fx
            except Exception:
                pass
        if sref is not None:
            try:
                sl = sref.ctx(s)
                if sl:
                    cx["sl"] = sl
            except Exception:
                pass
        p = profiles.get(s) or {}
        if p.get("sec"):
            cx["sec"] = p["sec"]
        if market != "crypto":
            cx["er"] = p.get("er")            # None = bilinmiyor
            cx["erk"] = bool(p.get("er_t"))   # bilgi hiç çekildi mi
        ctx[s] = cx
        with open(os.path.join(bars_dir, _safe(s) + ".json"), "w") as f:
            json.dump(_pack(df, nchart, intra, rgh.get(s)), f, separators=(",", ":"))

    # Rejim sekmesi: günlükte bütün semboller grafikte açılabilsin + sektör/TradingView adı
    allmap = {}
    if tf == "daily" and ex.get("all_bars", True):
        for s, d in universe.items():
            df = d.get(frame)
            if df is None or not len(df):
                continue
            sec = (profiles.get(s) or {}).get("sec")
            if market == "crypto" and sref is not None and not sec:
                try:
                    sec = (sref.ctx(s) or {}).get("sec")
                except Exception:
                    sec = None
            allmap[s] = [d.get("tv", s), sec]
            if s not in syms:
                with open(os.path.join(bars_dir, _safe(s) + ".json"), "w") as f:
                    json.dump(_pack(df, nchart, intra, rgh.get(s)), f, separators=(",", ":"))

    payload = {
        "market": market, "tf": tf, "bar_date": bar_date, "all": allmap,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe_size": len(universe), "wt": cfg["wavetrend"],
        "lists": out_lists, "bars": bars, "watch_missing": wmissing, "live": bool(live),
        "ctx": ctx, "trend_len": list(lens_for(cfg, tf)), "strats": strats,
        "wdiv": _wdiv(universe, wfound),
    }
    with open(os.path.join(ddir, f"{market}_{tf}.json"), "w") as f:
        json.dump(payload, f, separators=(",", ":"))
    _update_meta(market, tf, payload, cfg)


def _update_meta(market, tf, payload, cfg):
    path = os.path.join(cfg["data_dir"], "meta.json")
    try:
        with open(path) as f:
            meta = json.load(f)
    except Exception:
        meta = {"markets": {}}
    meta["wt"] = cfg["wavetrend"]
    meta["breakout_defaults"] = cfg["breakout"]
    meta["risk_defaults"] = {**(cfg.get("risk") or {}),
                             "warn_days": (cfg.get("profiles") or {}).get("warn_days", 7)}
    meta["updated"] = payload["generated"]
    m = meta["markets"].setdefault(market, {})
    m[tf] = {
        "generated": payload["generated"], "bar_date": payload["bar_date"],
        "universe_size": payload["universe_size"],
        "oversold": len(payload["lists"]["oversold"]),
        "overbought": len(payload["lists"]["overbought"]), "live": payload["live"],
    }
    try:
        with open("my_symbols.json") as f:
            meta["watch"] = json.load(f)
    except Exception:
        meta.setdefault("watch", {})
    with open(path, "w") as f:
        json.dump(meta, f, indent=1)


def _load_meta(cfg):
    path = os.path.join(cfg["data_dir"], "meta.json")
    try:
        with open(path) as f:
            return path, json.load(f)
    except Exception:
        return path, {"markets": {}}


def update_regime(market: str, reg: dict, cfg: dict):
    """Genel piyasa durumunu meta.json'a yaz, günlük geçmişi tut."""
    path, meta = _load_meta(cfg)
    m = meta.setdefault("markets", {}).setdefault(market, {})
    old = m.get("regime") or {}
    hist = [h for h in old.get("hist", []) if h.get("d") != reg.get("date")]
    hist.append({"d": reg.get("date"), "p50": reg.get("p50"), "p200": reg.get("p200"), "s": reg.get("state")})
    reg["hist"] = hist[-int((cfg.get("regime") or {}).get("history", 120)):]
    m["regime"] = reg
    with open(path, "w") as f:
        json.dump(meta, f, indent=1)


def write_perf(market: str, perf: dict, cfg: dict):
    payload = {"market": market, "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "breakout": cfg["breakout"], "wt": cfg["wavetrend"], "tf": perf}
    with open(os.path.join(cfg["data_dir"], f"perf_{market}.json"), "w") as f:
        json.dump(payload, f, separators=(",", ":"))
    path, meta = _load_meta(cfg)
    meta.setdefault("markets", {}).setdefault(market, {})["perf"] = {
        "generated": payload["generated"], "tfs": sorted(perf)}
    with open(path, "w") as f:
        json.dump(meta, f, indent=1)


def write_signal_syms(market: str, sig_syms: dict, cfg: dict):
    """Sunucudaki (varsayılan kurallı) güncel sinyallerin sembolleri. Haber taraması bunları da izler."""
    path = os.path.join(cfg["data_dir"], f"signals_{market}.json")
    try:
        with open(path) as f:
            old = json.load(f)
    except Exception:
        old = {"tf": {}}
    old.setdefault("tf", {}).update(sig_syms)
    old["market"] = market
    old["generated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(path, "w") as f:
        json.dump(old, f, separators=(",", ":"))


def _wdiv(universe: dict, wfound) -> dict | None:
    try:
        cl = {s: universe[s]["daily"]["close"] for s in wfound
              if universe.get(s, {}).get("daily") is not None and len(universe[s]["daily"]) > 60}
        return diversification(cl) if len(cl) >= 2 else None
    except Exception:
        return None
