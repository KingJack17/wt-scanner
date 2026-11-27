"""Risk haberleri: izleme listesindeki ve sinyal veren sembollerin haberlerini tarar,
önemli olanları sınıflandırır ve Telegram'a gönderir. Al-sat sinyali üretmez.

Kaynaklar (anahtar gerekmez):
  US     : Yahoo Finance RSS + SEC EDGAR başvuruları (8-K maddeleri, hisse ihracı formları)
  BIST   : Google Haberler (Türkçe)
  Kripto : Google Haberler (İngilizce)
Sınıflandırma: anahtar kelime kuralları. ANTHROPIC_API_KEY varsa ayrıca Claude yorumlar.

Çalıştırma:  python news.py              (gerçek)
             python news.py --demo       (internetsiz örnek veri → state_demo/data/news.json)
"""
import argparse
import hashlib
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests
import yaml

import econcal

log = logging.getLogger("news")
UTC = timezone.utc

# ------------------------------------------------------------------ kurallar
# (anahtar, Türkçe etiket, etki, önem 1-3, desen)
RULES = [
    ("bankruptcy", "İflas / ödeme riski", "neg", 3,
     r"\bbankrupt|chapter 11|going concern|insolven|\bdefault(s|ed)? on\b|iflas|konkordato"),
    ("delisting", "Borsadan çıkarma riski", "neg", 3,
     r"delist|non-?compliance notice|deficiency notice|minimum bid price|kotasyondan|işlem sırası.{0,20}kapat"),
    ("restatement", "Muhasebe sorunu", "neg", 3,
     r"restate|accounting (irregularit|error|probe)|material weakness|auditor (resign|quit)"),
    ("fda_neg", "Ruhsat / klinik ret", "neg", 3,
     r"complete response letter|fda (rejects|declines|refuses)|clinical hold|trial (fail|halt)"),
    ("offering", "Hisse ihracı / sulandırma", "neg", 2,
     r"public offering|secondary offering|(stock|share|equity|common) offering|at-the-market|\batm program|"
     r"registered direct|private placement|convertible (senior )?notes|dilut|bedelli sermaye artırımı|"
     r"sermaye artırımı"),
    ("exec", "Yönetim değişikliği", "mix", 2,
     r"\b(ceo|cfo|chief executive|chief financial|chairman|founder)\b.{0,60}\b(resign|steps? down|stepping down|"
     r"depart|ousted|fired|terminated|leav|retir)|\b(resign|steps? down|ousted|fired)\w*.{0,40}\b(ceo|cfo|chief)\b|"
     r"(genel müdür|yönetim kurulu başkanı|ceo).{0,40}(istifa|görevden)"),
    ("guidance_cut", "Tahmin düşürme / beklenti altı", "neg", 2,
     r"(cut|lower|slash|reduc|withdr[ae]w|suspend)\w*\s.{0,30}(guidance|outlook|forecast)|"
     r"guidance cut|miss(es|ed)? (estimates|expectations)|below (estimates|expectations)|profit warning"),
    ("legal", "Hukuki risk / soruşturma", "neg", 2,
     r"\b(sec|doj|ftc|justice department)\b.{0,20}(probe|investigat|charge|subpoena|lawsuit|sue)|class action|"
     r"\bsubpoena|indicted|\bfraud\b|antitrust (suit|lawsuit|probe)|sued by|soruşturma|dava açıl|"
     r"idari para cezası|spk.{0,30}(ceza|tedbir)"),
    ("short_report", "Açığa satış raporu", "neg", 2,
     r"short[- ]seller|short report|hindenburg|muddy waters|citron research"),
    ("halt", "İşlem durdurma", "neg", 2, r"trading halt|halted|işlem(ler)?i? durdur"),
    ("acquired", "Satın alma teklifi", "pos", 2,
     r"to be acquired|agree[sd]? to be (bought|acquired)|takeover (bid|offer)|buyout offer|tender offer|"
     r"pay alım teklifi"),
    ("fda_pos", "Ruhsat onayı", "pos", 2, r"fda (approv|clear)"),
    ("downgrade", "Not düşürme", "neg", 1,
     r"\bdowngrade[sd]?\b|cut to (sell|underperform|neutral|hold)|(lower|cut)s? (its )?price target"),
    ("upgrade", "Not yükseltme", "pos", 1,
     r"\bupgrade[sd]?\b|raised to (buy|outperform)|raises? (its )?price target"),
    ("guidance_up", "Tahmin yükseltme / beklenti üstü", "pos", 1,
     r"(raise|lift|boost|hike)[sd]?\s.{0,30}(guidance|outlook|forecast)|beat(s)? (estimates|expectations)"),
    ("buyback", "Hisse geri alımı", "pos", 1, r"buyback|share repurchase|repurchase program|geri alım"),
    ("contract", "Önemli sözleşme", "pos", 1,
     r"(win|wins|won|awarded|secure[sd]?|sign[sd]?)\s.{0,30}(contract|order)|(ihale|sözleşme|sipariş).{0,30}(kazan|imzala)"),
    ("incident", "Operasyonel sorun", "neg", 1, r"\brecall\b|data breach|cyberattack|outage"),
]
RULES_RX = [(k, lbl, imp, sev, re.compile(rx, re.I)) for k, lbl, imp, sev, rx in RULES]

# SEC formları: (etiket, etki, önem)
SEC_FORMS = {
    "424B1": ("offering", "Hisse/tahvil ihracı (izahname)", "neg", 2),
    "424B4": ("offering", "Hisse/tahvil ihracı (izahname)", "neg", 2),
    "424B5": ("offering", "Hisse/tahvil ihracı (izahname)", "neg", 2),
    "424B7": ("offering", "Hisse satışı (izahname)", "neg", 2),
    "S-1": ("offering", "Yeni hisse kaydı (S-1)", "neg", 1),
    "S-3": ("offering", "Raf kaydı (ileride ihraç yapabilir)", "neg", 1),
    "S-3ASR": ("offering", "Raf kaydı (ileride ihraç yapabilir)", "neg", 1),
    "F-3": ("offering", "Raf kaydı (ileride ihraç yapabilir)", "neg", 1),
    "NT 10-K": ("late", "Yıllık rapor gecikti", "neg", 2),
    "NT 10-Q": ("late", "Çeyrek raporu gecikti", "neg", 2),
    "SC 13D": ("activist", "Aktivist / büyük ortak bildirimi", "mix", 1),
    "25-NSE": ("delisting", "Borsadan çıkarma", "neg", 3),
}
SEC_ITEMS = {   # 8-K maddeleri
    "1.02": ("contract_end", "Önemli sözleşme sona erdi", "neg", 2),
    "1.03": ("bankruptcy", "İflas / kayyum", "neg", 3),
    "2.05": ("restructuring", "Yeniden yapılanma / işten çıkarma", "neg", 1),
    "2.06": ("impairment", "Varlık değer düşüklüğü", "neg", 2),
    "3.01": ("delisting", "Borsa kotasyon uyarısı", "neg", 3),
    "4.01": ("auditor", "Denetçi değişikliği", "neg", 2),
    "4.02": ("restatement", "Geçmiş tablolara güvenilmemeli", "neg", 3),
    "5.02": ("exec", "Yönetim değişikliği", "mix", 2),
    "1.01": ("contract", "Önemli sözleşme", "mix", 1),
    "2.02": ("results", "Finansal sonuçlar açıklandı", "mix", 1),
}


def classify(text: str):
    """En önemli eşleşen kural (yoksa None)."""
    best = None
    for k, lbl, imp, sev, rx in RULES_RX:
        if rx.search(text) and (best is None or sev > best[3]):
            best = (k, lbl, imp, sev)
    return best


# ------------------------------------------------------------------ yardımcılar
def _id(*parts) -> str:
    return hashlib.sha1("|".join(p or "" for p in parts).encode()).hexdigest()[:16]


def _norm_title(t: str) -> str:
    t = re.sub(r"\s+-\s+[^-]{2,40}$", "", t or "")      # Google: "Başlık - Kaynak"
    return re.sub(r"[^a-z0-9çğıöşü]+", " ", t.lower()).strip()


def _get(url: str, headers=None, timeout=20) -> str | None:
    try:
        r = requests.get(url, headers=headers or {"User-Agent": "Mozilla/5.0 wt-scanner"}, timeout=timeout)
        if r.status_code != 200:
            log.debug("HTTP %s %s", r.status_code, url)
            return None
        return r.text
    except Exception as e:
        log.debug("istek hatası %s: %s", url, e)
        return None


def _rss_items(xml: str):
    """RSS 2.0 → [(başlık, link, zaman, açıklama)]"""
    out = []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return out
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", it.findtext("description") or "").strip()
        try:
            t = parsedate_to_datetime(it.findtext("pubDate") or "").astimezone(UTC)
        except Exception:
            t = None
        if title:
            out.append((title, link, t, desc))
    return out


# ------------------------------------------------------------------ kaynaklar
def src_yahoo(sym: str):
    xml = _get(f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={quote_plus(sym)}&region=US&lang=en-US")
    return [dict(title=a, link=b, t=c, desc=d, src="Yahoo") for a, b, c, d in _rss_items(xml or "")]


def src_google(query: str, lang: str):
    if lang == "tr":
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=tr&gl=TR&ceid=TR:tr"
    else:
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    return [dict(title=a, link=b, t=c, desc=d, src="Google") for a, b, c, d in _rss_items(_get(url) or "")]


ATOM = "{http://www.w3.org/2005/Atom}"


def sec_ciks(state_dir: str, ua: str) -> dict:
    path = os.path.join(state_dir, "cik.json")
    try:
        with open(path) as f:
            c = json.load(f)
        if (datetime.now(UTC) - datetime.fromisoformat(c["t"])).days < 7:
            return c["map"]
    except Exception:
        pass
    txt = _get("https://www.sec.gov/files/company_tickers.json", {"User-Agent": ua})
    if not txt:
        return {}
    m = {v["ticker"].upper(): int(v["cik_str"]) for v in json.loads(txt).values()}
    with open(path, "w") as f:
        json.dump({"t": datetime.now(UTC).isoformat(), "map": m}, f)
    return m


def src_sec(cik: int, ua: str):
    url = (f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik:010d}"
           "&type=&dateb=&owner=exclude&count=20&output=atom")
    xml = _get(url, {"User-Agent": ua})
    out = []
    if not xml:
        return out
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return out
    for e in root.iter(ATOM + "entry"):
        cat = e.find(ATOM + "category")
        form = (cat.get("term") if cat is not None else "") or ""
        summ = e.findtext(ATOM + "summary") or ""
        link_el = e.find(ATOM + "link")
        link = link_el.get("href") if link_el is not None else ""
        try:
            t = datetime.fromisoformat((e.findtext(ATOM + "updated") or "").strip()).astimezone(UTC)
        except Exception:
            t = None
        hits = []
        if form in SEC_FORMS:
            hits.append(SEC_FORMS[form])
        if form.startswith("8-K"):
            for it in re.findall(r"Item (\d\.\d\d)", summ):
                if it in SEC_ITEMS:
                    hits.append(SEC_ITEMS[it])
        if not hits:
            continue
        k, lbl, imp, sev = max(hits, key=lambda h: h[3])
        items = ", ".join(sorted(set(re.findall(r"Item (\d\.\d\d)", summ))))
        out.append(dict(title=f"SEC {form}: {lbl}" + (f" (madde {items})" if items else ""), link=link, t=t,
                        desc="", src="SEC", rule=(k, lbl, imp, sev)))
    return out


# ------------------------------------------------------------------ Claude (opsiyonel)
PROMPT = """Sen bir hisse senedi risk analistisin. Aşağıdaki haber başlıklarının her biri bir şirket sembolüyle eşleştirildi.
Her başlık için, o şirketin hissedarları açısından önemini değerlendir. Fiyat tahmini yapma; sadece haberin ne anlama gelebileceğini söyle.

Kurallar:
- rel: Başlık gerçekten bu şirketle ilgili ve hissedar için önemli bir gelişme mi? Genel piyasa yorumu, "bu hisseyi almalı mı" tarzı içerik,
  fiyat hareketini anlatan ama yeni bilgi içermeyen haberler, reklam ve listeler için false.
- imp: "neg" (olumsuz), "pos" (olumlu), "mix" (karışık/belirsiz).
- sev: 1 = küçük, 2 = dikkat edilmeli (hisse ihracı, yönetim değişikliği, tahmin düşürme, soruşturma, satın alma teklifi),
  3 = ciddi (iflas, borsadan çıkarma, muhasebe skandalı, ruhsat reddi).
- cat: 2-4 kelimelik Türkçe kategori (ör. "Hisse ihracı", "CEO istifası").
- why: Neden önemli olabileceğini anlatan 1-2 kısa Türkçe cümle. Kesin konuşma ("düşecek" deme), olası etkiyi anlat.

Sadece JSON dizi döndür, başka metin yazma:
[{"i": 0, "rel": true, "imp": "neg", "sev": 2, "cat": "...", "why": "..."}, ...]

Haberler:
"""


def claude_review(items: list[dict], ccfg: dict) -> int:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not items:
        return 0
    batch = items[: int(ccfg.get("max_items", 40))]
    lines = [f'{i}. [{x["s"]}] {x["title"]}' + (f' — {x["desc"][:200]}' if x.get("desc") else "")
             for i, x in enumerate(batch)]
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=90, headers={
            "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": ccfg.get("model", "claude-haiku-5-5"), "max_tokens": 4000,
                  "messages": [{"role": "user", "content": PROMPT + "\n".join(lines)}]})
        r.raise_for_status()
        txt = "".join(c.get("text", "") for c in r.json().get("content", []))
        arr = json.loads(txt[txt.index("["): txt.rindex("]") + 1])
    except Exception as e:
        log.warning("Claude yorumu alınamadı: %s", e)
        return 0
    n = 0
    for a in arr:
        try:
            x = batch[int(a["i"])]
        except Exception:
            continue
        x["ai"] = 1
        if not a.get("rel"):
            x["drop"] = True
            continue
        x["imp"] = a.get("imp") if a.get("imp") in ("neg", "pos", "mix") else x.get("imp", "mix")
        x["sev"] = max(1, min(3, int(a.get("sev", x.get("sev", 1)))))
        x["label"] = str(a.get("cat") or x.get("label") or "Haber")[:40]
        x["why"] = str(a.get("why") or "")[:300]
        x["drop"] = False
        n += 1
    return n


# ------------------------------------------------------------------ semboller
def load_symbols(cfg: dict, site: str | None) -> dict:
    """{piyasa: {sembol: {"w": izlemede mi, "sig": sinyal açıklaması}}}"""
    out = {"us": {}, "bist": {}, "crypto": {}}
    for p in ("../my_symbols.json", "my_symbols.json"):
        if os.path.exists(p):
            try:
                with open(p) as f:
                    w = json.load(f)
                for m in out:
                    for s in w.get(m, []) or []:
                        out[m][norm_sym(m, s)] = {"w": True}
                break
            except Exception:
                pass
    lim = int((cfg.get("news") or {}).get("signal_symbols", 40))
    if site:
        for m in out:
            txt = _get(f"{site}/data/signals_{m}.json")
            if not txt:
                continue
            try:
                d = json.loads(txt)
            except Exception:
                continue
            rows = [r for tf in ("daily", "weekly", "4h", "strat") for r in (d.get("tf") or {}).get(tf, [])]
            rows.sort(key=lambda r: r.get("st") != "STRONG")
            for r in rows:
                s = norm_sym(m, r["s"])
                if s in out[m]:
                    out[m][s].setdefault("sig", r.get("d"))
                    continue
                if sum(1 for v in out[m].values() if v.get("sig")) >= lim:
                    break
                out[m][s] = {"w": False, "sig": r.get("d")}
    return out


def norm_sym(m: str, s: str) -> str:
    s = s.strip().upper()
    if m == "crypto":
        s = s.split("/")[0]
        for q in ("USDT", "USD"):
            if s.endswith(q) and len(s) > len(q):
                s = s[: -len(q)]
    elif m == "us":
        s = s.replace(".", "-")
    elif m == "bist":
        s = s.replace(".IS", "")
    return s


# ------------------------------------------------------------------ ana akış
def collect(market: str, syms: dict, cik: dict, ua: str) -> list[dict]:
    raw = []

    def one(s):
        r = []
        if market == "us":
            r += src_yahoo(s)
        elif market == "bist":
            r += src_google(f"{s} hisse", "tr")
        else:
            r += src_google(f"{s} crypto", "en")
        return s, r

    with ThreadPoolExecutor(max_workers=4) as ex:
        for s, r in ex.map(one, list(syms)):
            for x in r:
                x["s"] = s
            raw += r
    if market == "us" and cik:
        for s in syms:
            c = cik.get(s) or cik.get(s.replace("-", "."))
            if not c:
                continue
            for x in src_sec(c, ua):
                x["s"] = s
                raw.append(x)
            time.sleep(0.15)   # SEC: saniyede en fazla 10 istek
    return raw


def run(cfg: dict, state_dir: str, demo: bool = False):
    ncfg = cfg.get("news") or {}
    os.makedirs(state_dir, exist_ok=True)
    now = datetime.now(UTC)
    seen_path, news_path = os.path.join(state_dir, "seen.json"), os.path.join(state_dir, "news.json")
    try:
        with open(seen_path) as f:
            seen = json.load(f)
    except Exception:
        seen = {}
    try:
        with open(news_path) as f:
            stored = json.load(f).get("items", [])
    except Exception:
        stored = []
    bootstrap = not seen and not demo
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    site = None
    if "/" in repo:
        owner, name = repo.split("/", 1)
        site = f"https://{owner}.github.io/{name}"
    ua = f"wt-scanner news ({ncfg.get('sec_contact') or ('github.com/' + repo if repo else 'wt-scanner')})"

    if demo:
        new = demo_items(now)
    else:
        symbols = load_symbols(cfg, site)
        cik = sec_ciks(state_dir, ua) if symbols["us"] else {}
        new = []
        for m, syms in symbols.items():
            if not syms:
                continue
            log.info("%s: %d sembol (%d izlemede)", m.upper(), len(syms), sum(v["w"] for v in syms.values()))
            for x in collect(m, syms, cik, ua):
                x["m"], x["w"], x["sig"] = m, syms[x["s"]]["w"], syms[x["s"]].get("sig")
                new.append(x)

    # yeni mi, yeterince taze mi, tekrar mı
    cutoff = now - timedelta(hours=int(ncfg.get("lookback_hours", 48)))
    fresh, keys = [], set()
    for x in new:
        if x.get("t") and x["t"] < cutoff:
            continue
        x["id"] = _id(x["s"], x.get("link") if x["src"] == "SEC" else _norm_title(x["title"]))
        dk = (x["s"], _norm_title(x["title"]))
        if x["id"] in seen or dk in keys:
            continue
        keys.add(dk)
        seen[x["id"]] = now.isoformat(timespec="seconds")
        rule = x.pop("rule", None) or classify(f'{x["title"]} {x.get("desc", "")}')
        if rule:
            x["cat"], x["label"], x["imp"], x["sev"] = rule
            x["drop"] = False
        else:
            x["drop"] = True      # kural yakalamadı; Claude varsa o karar verir
        fresh.append(x)
    ai = 0
    if not demo:
        cand = sorted(fresh, key=lambda x: (not x["w"], x["drop"], -x.get("sev", 0)))
        ai = claude_review([x for x in cand if x["src"] != "SEC"], ncfg.get("claude") or {})
    kept = [x for x in fresh if not x["drop"]]
    log.info("%d yeni haber, %d tanesi önemli%s", len(fresh), len(kept), f" (Claude {ai} haberi yorumladı)" if ai else "")

    # kaydet
    for x in kept:
        x["t"] = (x.get("t") or now).isoformat(timespec="seconds")
        x["seen"] = now.isoformat(timespec="seconds")
        for k in ("drop", "desc"):
            x.pop(k, None)
    keep_from = (now - timedelta(days=int(ncfg.get("keep_days", 7)))).isoformat()
    items = sorted([x for x in stored if x.get("seen", x["t"]) >= keep_from] + kept,
                   key=lambda x: x["t"], reverse=True)[: int(ncfg.get("max_items", 400))]
    with open(news_path, "w") as f:
        json.dump({"generated": now.isoformat(timespec="seconds"), "items": items}, f, ensure_ascii=False,
                  separators=(",", ":"))
    # ekonomik takvim (6 saatte bir yenilenir) ve sabah özeti
    try:
        cal = econcal.run(cfg, state_dir, demo)
        dkey = f"cal:{now.astimezone(econcal.NY).date().isoformat()}"
        if cal and dkey not in seen and (demo or now.astimezone(econcal.NY).hour >= 6):
            txt = econcal.digest(cal, now)
            if txt:
                telegram(txt)
            seen[dkey] = now.isoformat(timespec="seconds")
    except Exception as e:
        log.warning("Ekonomik takvim güncellenemedi: %s", e)
    old = (now - timedelta(days=14)).isoformat()
    with open(seen_path, "w") as f:
        json.dump({k: v for k, v in seen.items() if v >= old}, f)

    # Telegram
    minsev = int(ncfg.get("alert_min_severity", 2))
    alerts = [x for x in kept if x["sev"] >= minsev or (x["w"] and x["sev"] >= minsev - 1 and x["imp"] == "neg")]
    if bootstrap:
        log.info("İlk çalışma: %d haber kaydedildi, Telegram'a gönderilmedi", len(kept))
    elif alerts:
        telegram(format_alerts(alerts))
    return items


ICON = {"neg": "🔴", "pos": "🟢", "mix": "🟡"}
SEV = {1: "düşük", 2: "orta", 3: "yüksek"}


def format_alerts(alerts: list[dict]) -> str:
    alerts = sorted(alerts, key=lambda x: (-x["sev"], not x["w"]))
    parts = [f"📰 Risk haberleri ({len(alerts)})"]
    for x in alerts[:15]:
        who = "izleme listende" if x["w"] else ("sinyal veriyor" if x.get("sig") else "")
        head = f'{ICON.get(x["imp"], "⚪")} {x["s"]} · {x["label"]} · önem {SEV.get(x["sev"], "?")}' + (f" · {who}" if who else "")
        body = [head, x["title"]]
        if x.get("why"):
            body.append(x["why"])
        if x.get("link"):
            body.append(x["link"])
        parts.append("\n".join(body))
    if len(alerts) > 15:
        parts.append(f"…ve {len(alerts) - 15} haber daha (uygulamada İzleme sekmesinde)")
    return "\n\n".join(parts)


def telegram(text: str):
    tok, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        log.info("Telegram ayarlı değil; mesaj:\n%s", text)
        return
    try:
        requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                      data={"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"}, timeout=15)
    except Exception as e:
        log.warning("Telegram gönderilemedi: %s", e)


def demo_items(now):
    """İnternetsiz örnek: demo sembolleri için kurgusal başlıklar."""
    samples = [
        ("DEMO032", "Demo Corp announces $500 million public offering of common stock", "Yahoo", 3),
        ("DEMO032", "SEC 424B5: Hisse/tahvil ihracı (izahname)", "SEC", 4),
        ("DEMO030", "Demo Energy CEO steps down effective immediately", "Yahoo", 7),
        ("DEMO110", "Analyst upgrades Demo Holdings to Buy, raises price target", "Yahoo", 20),
        ("DEMO053", "Demo Retail cuts full-year guidance on weak demand", "Yahoo", 30),
        ("DEMO001", "Demo Bio receives FDA approval for lead drug", "Yahoo", 40),
        ("DEMO060", "Shares of Demo Tech: 5 things to watch this week", "Yahoo", 2),
        ("DEMO010", "Demo Industrial faces class action lawsuit over disclosures", "Yahoo", 50),
    ]
    out = []
    for s, title, src, hrs in samples:
        x = dict(s=s, m="us", title=title, link="https://example.com/" + _id(s, title), t=now - timedelta(hours=hrs),
                 desc="", src=src, w=s in ("DEMO030", "DEMO053", "DEMO001", "DEMO010"), sig="BULL" if s in ("DEMO032", "DEMO110") else None)
        if src == "SEC":
            x["rule"] = SEC_FORMS["424B5"]
        out.append(x)
    return out


def main():
    ap = argparse.ArgumentParser(description="Risk haberleri")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--state", default=None, help="haber durum klasörü (varsayılan news_state veya demoda state_demo/data)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    with open("config.yaml") as f:
        cfg = yaml.safe_load(f)
    state = a.state or ("state_demo/data" if a.demo else "news_state")
    run(cfg, state, demo=a.demo)


if __name__ == "__main__":
    main()
