"""Veri katmanı. Her sağlayıcı sadece KAPANMIŞ barları döndürür.

Dönüş formatı: {symbol: {"tv": "NASDAQ:AAPL", "daily": df, "weekly": df}}
df kolonları: open, high, low, close, volume  (index = tarih)
"""
import io
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

log = logging.getLogger("wtscanner")
OHLCV = ["open", "high", "low", "close", "volume"]


# ------------------------------------------------------------------ yardımcılar
def _completed_daily(df: pd.DataFrame, tz: str, close_time: str) -> pd.DataFrame:
    """Bugünün barı henüz kapanmadıysa at."""
    if df.empty:
        return df
    now = datetime.now(ZoneInfo(tz))
    hh, mm = map(int, close_time.split(":"))
    close_dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(minutes=15)
    last = pd.Timestamp(df.index[-1]).date()
    if last >= now.date() and now < close_dt:
        df = df.iloc[:-1]
    return df


def _weekly_from_daily(df: pd.DataFrame, tz: str) -> pd.DataFrame:
    """Günlükten W-FRI haftalık bar. Bitmemiş haftayı at."""
    if df.empty:
        return df
    w = df.resample("W-FRI").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    ).dropna(subset=["close"])
    today = datetime.now(ZoneInfo(tz)).date()
    last_daily = pd.Timestamp(df.index[-1]).date()
    label = pd.Timestamp(w.index[-1]).date()
    # Hafta etiketi (Cuma) gelecekteyse veya bugün Cuma ama günlük bar henüz kapanmadıysa → bitmemiş
    if label > today or (label == today and last_daily < today):
        w = w.iloc[:-1]
    return w


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df[OHLCV].dropna(subset=["close"])
    df = df[df["close"] > 0]
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df


# ------------------------------------------------------------------ yfinance (US + BIST)
def _yf_download(tickers: list[str], period: str, chunk: int, min_len: int = 60) -> dict[str, pd.DataFrame]:
    import yfinance as yf
    out = {}
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        for attempt in range(3):
            try:
                raw = yf.download(part, period=period, interval="1d", group_by="ticker",
                                  auto_adjust=False, threads=True, progress=False)
                break
            except Exception as e:  # ağ hatası → tekrar dene
                log.warning("yfinance hata (%s), tekrar deneniyor: %s", attempt + 1, e)
                time.sleep(3 * (attempt + 1))
        else:
            continue
        for t in part:
            try:
                df = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                df = df.rename(columns=str.lower)
                df = _clean(df)
                if len(df) >= min_len:
                    out[t] = df
            except KeyError:
                pass
        log.info("  indirildi %d/%d", min(i + chunk, len(tickers)), len(tickers))
        time.sleep(1)
    missing = len(tickers) - len(out)
    if missing:
        log.info("  %d sembol için veri yok/eksik, atlandı", missing)
    return out


def fix_jumps(df: pd.DataFrame, lo: float = 0.05, hi: float = 20.0) -> pd.DataFrame:
    """Endekslerde birim değişikliği (ör. BIST 100'ün 2020'de iki sıfır atması) gibi tek günlük
    imkânsız sıçramaları geçmişi ölçekleyerek düzeltir. Hisse verisi Yahoo'da zaten bölünmeye göre düzeltilir."""
    if df is None or len(df) < 3 or "close" not in df:
        return df
    c = df["close"].astype(float)
    r = (c / c.shift(1)).to_numpy()
    bad = [i for i in range(1, len(r)) if pd.notna(r[i]) and (r[i] < lo or r[i] > hi)]
    if not bad:
        return df
    df = df.copy()
    cols = [k for k in ("open", "high", "low", "close") if k in df]
    for i in bad:
        f = r[i]
        df.iloc[:i, [df.columns.get_loc(k) for k in cols]] *= f
        log.info("  %s: %s tarihinde %.4g kat sıçrama düzeltildi", df.attrs.get("name", "seri"), df.index[i].date(), f)
    return df


def us_universe(cfg) -> list[tuple[str, str]]:
    """NASDAQ Trader sembol dizininden (yf_symbol, tv_symbol) listesi."""
    base = "https://www.nasdaqtrader.com/dynamic/SymDir/"
    syms = []
    bad_words = ("warrant", "right", " unit", "preferred", "depositary", "notes", "% ")
    nas = pd.read_csv(io.StringIO(requests.get(base + "nasdaqlisted.txt", timeout=30).text), sep="|")
    nas = nas[(nas["Test Issue"] == "N") & (nas["ETF"] == "N")]
    for s, name in zip(nas["Symbol"], nas["Security Name"]):
        if isinstance(s, str) and s.isalpha() and not any(w in str(name).lower() for w in bad_words):
            syms.append((s, f"NASDAQ:{s}", "NASDAQ"))
    oth = pd.read_csv(io.StringIO(requests.get(base + "otherlisted.txt", timeout=30).text), sep="|")
    oth = oth[(oth["Test Issue"] == "N") & (oth["ETF"] == "N")]
    exmap = {"N": "NYSE", "A": "AMEX"}
    for s, name, ex in zip(oth["ACT Symbol"], oth["Security Name"], oth["Exchange"]):
        if ex not in exmap or not isinstance(s, str):
            continue
        if any(w in str(name).lower() for w in bad_words):
            continue
        clean = s.replace(".", "")
        if not clean.isalpha():
            continue
        syms.append((s.replace(".", "-"), f"{exmap[ex]}:{s}", exmap[ex]))
    allowed = set(cfg.get("exchanges", ["NASDAQ", "NYSE", "AMEX"]))
    return [(y, tv) for y, tv, ex in syms if ex in allowed]


def fetch_us(cfg, symbols: list[str] | None = None) -> dict:
    uni = us_universe(cfg)
    if symbols is not None:
        keep = set(symbols)
        uni = [u for u in uni if u[0] in keep]
    log.info("US evreni: %d sembol", len(uni))
    tvmap = dict(uni)
    tickers = [u[0] for u in uni]
    pre = cfg.get("prefilter_period")
    if symbols is None and pre:
        # Uzun geçmişi sadece fiyat/hacim filtresini geçecek hisseler için indir:
        # önce kısa dönem (ucuz) → filtre → sonra uzun dönem. Toplam indirme 3 yıllık tek aşamayla aşağı yukarı aynı.
        short = _yf_download(tickers, pre, cfg["chunk_size"], min_len=15)
        keep = []
        for s_, df in short.items():
            try:
                if (df["close"].iloc[-1] >= cfg["min_price"] * 0.8
                        and df["volume"].tail(20).mean() >= cfg["min_avg_volume"] * 0.8):
                    keep.append(s_)
            except Exception:
                pass
        if len(short) >= 0.3 * len(tickers) and keep:
            log.info("US ön filtre: %d / %d sembol uzun geçmiş (%s) için indirilecek", len(keep), len(tickers), cfg["history"])
            tickers = keep
        else:
            log.warning("US ön filtre başarısız (%d sonuç), bütün liste indirilecek", len(short))
    raw = _yf_download(tickers, cfg["history"], cfg["chunk_size"])
    out = {}
    for s, df in raw.items():
        df = _completed_daily(df, cfg["timezone"], cfg["close_time"])
        if symbols is None:  # likidite filtresi sadece tam taramada
            if df["close"].iloc[-1] < cfg["min_price"]:
                continue
            if df["volume"].tail(20).mean() < cfg["min_avg_volume"]:
                continue
        out[s] = {"tv": tvmap[s], "daily": df, "weekly": _weekly_from_daily(df, cfg["timezone"])}
    log.info("US filtre sonrası: %d sembol", len(out))
    return out


# ------------------------------------------------------------------ US 4 saatlik (gün içi)
def _h4_from_1h(df: pd.DataFrame) -> pd.DataFrame:
    """Saatlik barlardan seans hizalı 4 saatlik bar (09:30–13:30, 13:30–16:00 ET).
    Index: New York saatiyle, saat dilimi bilgisi olmadan."""
    if df.empty:
        return df
    idx = df.index
    if idx.tz is not None:
        idx = idx.tz_convert("America/New_York").tz_localize(None)
    df = df.copy()
    df.index = idx
    mins = (idx.hour * 60 + idx.minute) - (9 * 60 + 30)
    df = df[(mins >= 0) & (mins < 390)]
    grp = (mins[(mins >= 0) & (mins < 390)] // 240).astype(int)
    start = df.index.normalize() + pd.Timedelta(minutes=570) + pd.to_timedelta(grp * 240, unit="m")
    out = df.groupby(start).agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return out.dropna(subset=["close"])


def h4_live(df: pd.DataFrame) -> bool:
    """Son 4 saatlik bar henüz kapanmadı mı?"""
    if df is None or df.empty:
        return False
    now = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
    last = df.index[-1]
    end = last + (pd.Timedelta(hours=4) if last.hour == 9 else pd.Timedelta(minutes=150))
    return now < end


def fetch_us_4h(cfg, symbols: list[str] | None = None) -> dict:
    import yfinance as yf
    uni = us_universe(cfg)
    if symbols is not None:
        keep = set(symbols)
        uni = [u for u in uni if u[0] in keep]
    tvmap = dict(uni)
    tickers = [u[0] for u in uni]
    log.info("US 4S evreni: %d sembol", len(tickers))
    out = {}
    chunk = cfg.get("chunk_size", 200)
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        raw = None
        for attempt in range(3):
            try:
                raw = yf.download(part, period=cfg.get("intraday_history", "180d"), interval="1h",
                                  group_by="ticker", auto_adjust=False, threads=True, progress=False)
                break
            except Exception as e:
                log.warning("yfinance 1h hata (%s): %s", attempt + 1, e)
                time.sleep(3 * (attempt + 1))
        if raw is None:
            continue
        for t in part:
            try:
                df = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                df = df.rename(columns=str.lower)[OHLCV].dropna(subset=["close"])
                df = df[df["close"] > 0]
                if len(df) < 100:
                    continue
                if symbols is None:
                    daily_vol = df["volume"].groupby(df.index.date).sum().tail(20).mean()
                    if df["close"].iloc[-1] < cfg["min_price"] or daily_vol < cfg["min_avg_volume"]:
                        continue
                h4 = _h4_from_1h(df)
                if len(h4) >= 60:
                    out[t] = {"tv": tvmap[t], "h4": h4}
            except KeyError:
                pass
        log.info("  indirildi %d/%d", min(i + chunk, len(tickers)), len(tickers))
        time.sleep(1)
    log.info("US 4S filtre sonrası: %d sembol", len(out))
    return out


def fetch_bist(cfg, symbols: list[str] | None = None) -> dict:
    with open(cfg["symbols_file"]) as f:
        tickers = sorted({l.strip().upper() for l in f if l.strip() and not l.startswith("#")})
    if symbols is not None:
        tickers = [t for t in tickers if t in set(symbols)]
    log.info("BIST evreni: %d sembol", len(tickers))
    raw = _yf_download([t + ".IS" for t in tickers], cfg["history"], cfg["chunk_size"])
    out = {}
    for yt, df in raw.items():
        s = yt[:-3]
        df = _completed_daily(df, cfg["timezone"], cfg["close_time"])
        # BIST'te günlük fiyat sınırı ±%10: tek günde −%40 / +%60'tan büyük hareket bedelsiz sermaye
        # artırımı gibi Yahoo'nun düzeltmediği bir işlemdir → geçmişi ölçekle
        df.attrs["name"] = s
        df = fix_jumps(df, 0.6, 1.6)
        if cfg.get("min_avg_volume", 0) and df["volume"].tail(20).mean() < cfg["min_avg_volume"]:
            continue
        out[s] = {"tv": f"BIST:{s}", "daily": df, "weekly": _weekly_from_daily(df, cfg["timezone"])}
    return out


# ------------------------------------------------------------------ ccxt (kripto)
def _ccxt_closed(ex, sym, tf, limit, period_ms):
    rows = ex.fetch_ohlcv(sym, tf, limit=limit)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=["ts"] + OHLCV)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    df = df[df["ts"] + period_ms <= now_ms]  # açık mumu at
    df.index = pd.to_datetime(df["ts"], unit="ms")
    return df[OHLCV]


def fetch_crypto(cfg, symbols: list[str] | None = None) -> dict:
    import ccxt
    last_err = None
    for exc in cfg["exchanges"]:
        try:
            ex = getattr(ccxt, exc["id"])({"enableRateLimit": True})
            ex.load_markets()
            quote = exc["quote"]
            if symbols is None:
                tickers = ex.fetch_tickers()
                cands = []
                for m in ex.markets.values():
                    if not (m.get("spot") and m.get("active", True) and m["quote"] == quote):
                        continue
                    base = m["base"]
                    if base in cfg["exclude_bases"] or base.endswith(("UP", "DOWN", "BULL", "BEAR")):
                        continue
                    t = tickers.get(m["symbol"], {})
                    qv = t.get("quoteVolume") or ((t.get("baseVolume") or 0) * (t.get("last") or 0))
                    cands.append((qv or 0, m["symbol"]))
                cands.sort(reverse=True)
                pairs = [s for _, s in cands[: cfg["top_n"]]]
            else:
                pairs = []
                for s_ in symbols:
                    s_ = s_.upper()
                    p_ = s_ if "/" in s_ else f"{s_}/{quote}"
                    if p_ in ex.markets:
                        pairs.append(p_)
            log.info("Kripto: %s üzerinden %d parite", exc["id"], len(pairs))
            out = {}
            for i, p in enumerate(pairs, 1):
                try:
                    d = _ccxt_closed(ex, p, "1d", 500, 86_400_000)
                    w = _ccxt_closed(ex, p, "1w", 300, 7 * 86_400_000)
                    if len(d) >= 60:
                        out[p] = {"tv": f"{exc['tv_prefix']}:{p.replace('/', '')}", "daily": d, "weekly": w}
                except Exception as e:
                    log.debug("  %s atlandı: %s", p, e)
                if i % 25 == 0:
                    log.info("  indirildi %d/%d", i, len(pairs))
            return out
        except Exception as e:
            last_err = e
            log.warning("Kripto borsası %s kullanılamadı (%s), sıradaki deneniyor", exc["id"], e)
    raise RuntimeError(f"Hiçbir kripto borsasına erişilemedi: {last_err}")


# ------------------------------------------------------------------ endeksler (piyasa durumu)
def fetch_benchmarks(market: str, mcfg: dict, names: list[str], universe: dict, demo: bool = False) -> dict:
    """{ad: günlük df}. US/BIST Yahoo'dan, kripto evrendeki BTC paritesinden."""
    out = {}
    if demo:
        keys = sorted(universe)[:len(names)]
        return {f"{n.replace('.IS', '')} (demo)": universe[k]["daily"] for n, k in zip(names, keys)}
    if market == "crypto":
        for n in names:
            k = next((k for k in universe if k.split("/")[0] == n), None)
            if k:
                out[n] = universe[k]["daily"]
        return out
    try:
        raw = _yf_download(names, mcfg.get("history", "3y"), 10)
    except Exception as e:
        log.warning("Endeks verisi alınamadı: %s", e)
        return out
    for n, df in raw.items():
        out[n.replace(".IS", "")] = fix_jumps(_completed_daily(df, mcfg["timezone"], mcfg["close_time"]))
    return out


# ------------------------------------------------------------------ sektör + bilanço tarihi
def _to_date(v):
    try:
        if v is None:
            return None
        if isinstance(v, (int, float)):
            if v <= 0:
                return None
            return datetime.fromtimestamp(v, timezone.utc).date()
        return pd.Timestamp(v).date()
    except Exception:
        return None


def _next_earnings(t, info: dict):
    """Gelecekteki ilk bilanço tarihi (bilinmiyorsa None)."""
    today = datetime.now(timezone.utc).date()
    cands = [_to_date(info.get(k)) for k in ("earningsTimestampStart", "earningsTimestamp", "earningsTimestampEnd")]
    cands = [d for d in cands if d and d >= today]
    if cands:
        return min(cands)
    try:
        cal = t.calendar
        v = None
        if isinstance(cal, dict):
            v = cal.get("Earnings Date")
        elif isinstance(cal, pd.DataFrame) and "Earnings Date" in cal.index:
            v = cal.loc["Earnings Date"].tolist()
        vals = v if isinstance(v, (list, tuple)) else [v]
        ds = [d for d in (_to_date(x) for x in vals) if d and d >= today]
        return min(ds) if ds else None
    except Exception:
        return None


def fetch_profiles(market: str, symbols: list[str], cache: dict, pcfg: dict, demo: bool = False) -> dict:
    """Sektör ve bir sonraki bilanço tarihi. Önbellek (cache) yerinde güncellenir ve döndürülür.
    Kayıt: {"sec": str|None, "sec_t": "YYYY-MM-DD", "er": "YYYY-MM-DD"|None, "er_t": "YYYY-MM-DD"}"""
    today = datetime.now(timezone.utc).date()
    iso = today.isoformat()
    if market == "crypto":
        for s in symbols:
            cache[s] = {"sec": "Kripto", "sec_t": iso, "er": None, "er_t": iso}
        return cache
    if demo:
        rng = np.random.default_rng(7)
        secs = ["Teknoloji", "Teknoloji", "Teknoloji", "Sağlık", "Finans", "Enerji", "Sanayi", "Tüketim"]
        for s in symbols:
            k = int(rng.integers(0, len(secs)))
            er = today + timedelta(days=int(rng.integers(-5, 60)))
            cache[s] = {"sec": secs[k], "sec_t": iso, "er": er.isoformat() if er >= today else None, "er_t": iso}
        return cache

    def stale(s):
        c = cache.get(s)
        if not c:
            return True
        age = lambda k: (today - _to_date(c.get(k) or "1970-01-01")).days
        er_passed = c.get("er") and _to_date(c["er"]) < today
        return age("sec_t") >= pcfg.get("sector_days", 30) or age("er_t") >= pcfg.get("earnings_days", 3) or er_passed

    todo = [s for s in symbols if stale(s)][: pcfg.get("max_per_run", 400)]
    if not todo:
        return cache
    log.info("  sektör/bilanço bilgisi: %d sembol (önbellekte %d)", len(todo), len(symbols) - len(todo))
    import yfinance as yf
    from concurrent.futures import ThreadPoolExecutor
    suffix = ".IS" if market == "bist" else ""

    def one(s):
        t = yf.Ticker(s + suffix)
        try:
            info = t.info or {}
        except Exception:
            info = {}
        sec = info.get("sector") or info.get("sectorDisp")
        er = _next_earnings(t, info)
        if not info and er is None:
            raise RuntimeError("boş yanıt")
        return s, {"sec": sec, "sec_t": iso, "er": er.isoformat() if er else None, "er_t": iso}

    ok = fail = 0
    with ThreadPoolExecutor(max_workers=int(pcfg.get("threads", 6))) as ex:
        for fut in [ex.submit(one, s) for s in todo]:
            try:
                s, rec = fut.result(timeout=60)
                old = cache.get(s) or {}
                if rec["sec"] is None and old.get("sec"):   # sektör gelmediyse eskisini koru
                    rec["sec"] = old["sec"]
                cache[s] = rec
                ok += 1
            except Exception:
                fail += 1
    log.info("  sektör/bilanço: %d güncellendi, %d alınamadı (sonraki taramada tekrar denenir)", ok, fail)
    return cache


# ------------------------------------------------------------------ demo (sentetik)
def fetch_demo(market: str, n_symbols=150, seed=42) -> dict:
    """İnternet gerektirmeyen rastgele-yürüyüş verisi (sistemi test etmek için)."""
    rng = np.random.default_rng(seed + sum(map(ord, market)))
    end = pd.Timestamp.today().normalize() - pd.Timedelta(days=1)
    idx = pd.bdate_range(end=end, periods=750)
    out = {}
    prefix = {"us": "NASDAQ", "bist": "BIST", "crypto": "BINANCE"}[market]
    for k in range(n_symbols):
        vol = rng.uniform(0.01, 0.04)
        drift = rng.normal(0, 0.0008)
        # rejimler: arada sert trendler ekle ki bölgeler oluşsun
        rets = rng.normal(drift, vol, len(idx))
        for _ in range(4):
            a = rng.integers(0, len(idx) - 40)
            rets[a:a + rng.integers(10, 40)] += rng.choice([-1, 1]) * vol * 0.6
        close = 50 * np.exp(np.cumsum(rets))
        high = close * (1 + np.abs(rng.normal(0, vol / 2, len(idx))))
        low = close * (1 - np.abs(rng.normal(0, vol / 2, len(idx))))
        opn = np.r_[close[0], close[:-1]]
        df = pd.DataFrame({"open": opn, "high": np.maximum(high, np.maximum(opn, close)),
                           "low": np.minimum(low, np.minimum(opn, close)), "close": close,
                           "volume": rng.integers(5e5, 5e6, len(idx))}, index=idx)
        sym = f"DEMO{k:03d}"
        w = df.resample("W-FRI").agg({"open": "first", "high": "max", "low": "min",
                                      "close": "last", "volume": "sum"}).dropna()
        out[sym] = {"tv": f"{prefix}:{sym}", "daily": df, "weekly": w}
        if market == "us":  # günde iki 4 saatlik bar (09:30, 13:30)
            d2 = df.tail(200)
            rows, times = [], []
            for ts, r in d2.iterrows():
                mid = (r.open + r.close) / 2 * (1 + rng.normal(0, vol / 3))
                hi1, lo1 = max(r.open, mid) * (1 + abs(rng.normal(0, vol / 4))), min(r.open, mid) * (1 - abs(rng.normal(0, vol / 4)))
                hi2, lo2 = max(mid, r.close) * (1 + abs(rng.normal(0, vol / 4))), min(mid, r.close) * (1 - abs(rng.normal(0, vol / 4)))
                rows += [(r.open, hi1, lo1, mid, r.volume / 2), (mid, hi2, lo2, r.close, r.volume / 2)]
                times += [ts + pd.Timedelta(minutes=570), ts + pd.Timedelta(minutes=810)]
            out[sym]["h4"] = pd.DataFrame(rows, columns=OHLCV, index=pd.DatetimeIndex(times))
    return out
