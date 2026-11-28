# WT Tarayıcı

WaveTrend (WT alpha) ile listeleri kurar, bu listelerdeki sembollerde kırılım arar. Sonuçları iPhone'da uygulama gibi çalışan bir web sayfasında gösterir. Her şey ücretsiz: tarama GitHub Actions'ta çalışır, uygulama GitHub Pages'ta yayınlanır.

```
GitHub Actions (her gün otomatik)          iPhone (ana ekrandaki uygulama)
 ├─ US / BIST / Kripto verisini indir       ├─ 4 liste: Kısa/Uzun × Oversold/Overbought
 ├─ WT alpha → 4 liste (Aşama 1)            ├─ Kırılım taraması (Aşama 2): göstergeleri
 ├─ SQLite + JSON kaydet                    │   ve parametreleri uygulamadan seç
 └─ GitHub Pages'a yayınla  ───────────►    ├─ Grafik: mumlar, Supertrend/EMA, WT, RSI, MACD
                                            │   ve sinyal okları
                                            └─ WT alpha parametrelerini değiştir → yeniden tarama
```

## Kurulum (bir kere, yaklaşık 10 dk)

1. **Repo oluştur.** github.com'da **New repository** → isim ver (ör. `wt-scanner`) → **Public** seç. Ücretsiz GitHub Pages için repo public olmalı.
2. **Dosyaları yükle.** Mac'te Terminal ile:
   ```bash
   cd wtapp
   git init && git add . && git commit -m "ilk kurulum"
   git branch -M main
   git remote add origin https://github.com/KULLANICI/wt-scanner.git
   git push -u origin main
   ```
   Web arayüzünden yükleyeceksen `.github` klasörünü unutma. Finder'da gizli klasörleri göstermek için Cmd+Shift+. kısayolunu kullan.
3. **Pages'i aç.** Repo → Settings → Pages → Source: **GitHub Actions**.
4. **İlk taramayı başlat.** Repo → Actions → **scan** → **Run workflow** (market: all). İlk tarama 15–30 dk sürer.
5. **iPhone'a ekle.** Safari'de `https://KULLANICI.github.io/wt-scanner/` adresini aç → Paylaş → **Ana Ekrana Ekle**.

### WT alpha parametrelerini uygulamadan değiştirmek için (opsiyonel)
GitHub → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token:
- Repository access: **Only select repositories** → `wt-scanner`
- Permissions: **Contents: Read and write**, **Actions: Read and write**

Token'ı uygulamada Ayarlar → WT alpha bölümüne yapıştır. Token sadece telefonunda saklanır, repoya yazılmaz.

### Telegram bildirimi (opsiyonel)
Repo → Settings → Secrets and variables → Actions → `TELEGRAM_TOKEN` ve `TELEGRAM_CHAT_ID` ekle. Güçlü sinyaller her taramadan sonra Telegram'a gelir.

## Zamanlama
| Piyasa | Saat | Tarar |
|---|---|---|
| US | Hafta içi 21:40 UTC (NY kapanışından sonra) | günlük + haftalık + 4 saatlik |
| US gün içi | Hafta içi NY 11:05 ve 15:05 | 4 saatlik (son bar canlı, henüz kapanmamış) |
| BIST | Hafta içi 16:00 UTC (TR 19:00) | günlük + haftalık |
| Kripto | Her gün 00:15 UTC | günlük + haftalık |

Haftalık listeler sadece hafta kapandığında değişir, çünkü bitmemiş barlar hiçbir zaman kullanılmaz.

## Uygulama
- **Sinyaller:** Seçili piyasadaki tüm zaman dilimlerinin kırılımları tek listede ve puana göre sıralı. **YENİ** = sinyal son barda başladı. Puan (0–100): RSI teyidi, tetikleyici sayısı, WT kesişimi, ±53 derinliği, tazelik.
- **WT Listeleri:** 4S / Günlük / Haftalık × Oversold / Overbought listeleri. WT kesişimi filtresi.
- **İzleme:** Kendi sembollerin. WT bölgesinde olmasalar da taranır. Kaydetmek için GitHub token gerekir (Ayarlar). Liste reponun en üstündeki `my_symbols.json` dosyasına yazılır.
- **Performans:** Sinyal kuralının son 3 yıldaki sonuçları (aşağıya bak).
- **Grafik:** Parmağını gezdirince açılış, yüksek, düşük, kapanış ve WT/RSI değerleri görünür. 50/200 günlük ortalamalar (haftalıkta 10/40 hafta) çizilir. Sinyal kartından açıldıysa ATR stop seviyesi kırmızı çizgiyle gösterilir.

## Risk filtreleri (v5)
Sinyalleri değiştirmezler. Düşüş trendindeki bir hisseye "ucuzladı" diye girmeyi zorlaştırırlar.
- **Trend filtresi:** Fiyat 200 günlük ortalamanın (haftalıkta 40 hafta, 4S'te 200 bar) ters tarafındaysa kartta turuncu etiket çıkar. Ayarlardan: sadece etiket (varsayılan), puanı 15 düşür ya da gizle. US günlük geçmiş testinde trend filtresi sonucu iyileştirmediği için varsayılan sadece etiket. Sinyaller ekranında **Trend yönünde** filtresi de var. İzleme kartlarında altın/ölüm kesişimi (50/200) gösterilir.
- **Piyasa durumu:** Sinyaller ekranının üstündeki bant. US'te SPY ve QQQ, BIST'te XU100, kriptoda BTC'nin 200 günlük ortalamaya göre durumu ve taranan sembollerin yüzde kaçının 50/200 günlük ortalamanın üstünde olduğu. Dört durum: Yükseliş, Karışık, Zayıf, Riskten kaçış. Bandın altında, geçmiş testte bu piyasa durumunda sinyallerin ve rastgele alımın 20 bar sonraki sonucu yazar. İstenirse ayarlardan "piyasa durumunu puana kat" açılabilir (varsayılan kapalı).
- **Bilanço uyarısı:** Önümüzdeki 7 gün içinde bilanço açıklayacak hisselerde etiket. Puan 10 düşer ya da gizlenir (ayarlanabilir). Tarihler Yahoo'dan gelir; bazı hisselerde (özellikle BIST) tarih bulunamayabilir. O zaman "bilinmiyor" yazar, yanlış tarih gösterilmez.
- **Sektör:** Her kartta sektör etiketi. Sinyallerin ya da izleme listenin %40'tan fazlası tek sektördeyse uyarı çıkar. İzleme sekmesinde sektör dağılımı çubuğu var.
- **Stop:** Yükselişte `kapanış − 2×ATR(14)`, düşüşte `kapanış + 2×ATR(14)`. Çarpan ayarlardan değişir. Kartta 52 haftalık zirveden uzaklık da yazar.

Sektör ve bilanço bilgisi her sembol için Yahoo'dan ayrı çekilir ve `state/profiles_{piyasa}.json` dosyasında önbelleğe alınır (sektör 30 günde, bilanço tarihi 3 günde bir yenilenir; bir taramada en fazla 400 sembol). İlk taramalar bu yüzden birkaç dakika uzun sürebilir.

## Ekonomik takvim (Piyasalar sekmesinin başı)
Haber workflow'u (`news.yml`) her 6 saatte bir `econcal.py` ile takvimi yeniler ve `news-data` dalına `calendar.json` olarak yazar.

- **ABD verileri (FRED):** TÜFE, tarım dışı istihdam (+ işsizlik oranı), PCE, ÜFE, GSYH, perakende satışlar, haftalık işsizlik başvuruları, JOLTS, Michigan tüketici güveni. Gelecek açıklama tarihleri, son açıklanan değer ve önceki değer FRED'den gelir. Her verinin **ilk açıklanan** değeri kullanılır (sonradan yapılan revizyonlar değil).
- **Fed faiz kararları:** `config.yaml` → `calendar.fomc.dates` (Fed'in resmî takviminden; 2027 takvimi Kasım 2026'da revize edildi: Ekim 2027 toplantısında faiz kararı yok, Aralık toplantısı 16–17 Kasım'a alındı). Geçmiş kararların yönü (artış / indirim / sabit) FRED'deki politika faizi serisinden çıkarılır.
- **ISM imalat ve hizmet PMI:** Kurala göre (ayın 1. ve 3. iş günü, 10:00 ET), "tahmini" olarak işaretli. Değerleri ücretsiz kaynakta yok.
- **Türkiye:** TCMB PPK tarihleri (config, TCMB takviminden) ve TÜİK TÜFE (ayın 3'ü, hafta sonuysa sonraki iş günü, 10:00).
- **Fed beklentisi:** Politika faizi bandı, 3 aylık hazine bonosu ve 2 yıllık tahvil faizi karşılaştırılarak piyasanın kabaca indirim mi artış mı fiyatladığı yazılır. Kesin olasılıklar (CME FedWatch) lisanslı veri olduğu için yok.
- **Piyasaya etkisi:** 2016'dan beri her açıklama gününde S&P 500, Nasdaq 100, 10Y faiz, dolar, altın ve Bitcoin'in (Türkiye verilerinde BIST 100 ve USD/TRY) kapanış-kapanış hareketi; normal günlere göre kaç kat; veri önceki dönemden yüksek ve düşük geldiğinde ortalama yönlü hareket; Fed'de artış / indirim / sabit kararlarına göre. Analist beklentisi (konsensüs) ücretsiz olmadığı için "önceki döneme göre" karşılaştırılır; bu gerçek sürpriz ölçüsü değildir.
- **Uyarılar:** Önümüzdeki 36 saatte önemli (●●●) bir veri varsa Sinyaller ekranının üstünde uyarı çıkar. Telegram'a her sabah (NY 06:00 sonrası ilk çalışmada) o günün ve yarının önemli olayları gönderilir.

- **Likidite, kredi ve beklentiler (Piyasalar sekmesi, "Şu an" panelinin altında):** FRED'den yüksek getirili tahvil farkı (kredi stresi, BAMLH0A0HYM2), 10 ve 5 yıllık başabaş enflasyon (piyasanın enflasyon beklentisi, T10YIE / T5YIE), 10 yıllık reel faiz (DFII10), Fed bilançosu ve net likidite (bilanço − ters repo − Hazine genel hesabı; WALCL, RRPONTSYD, WTREGEN), Chicago Fed finansal koşullar endeksi (NFCI) ve St. Louis Fed stres endeksi (STLFSI4), 10Y − 2Y getiri eğrisi (T10Y2Y) ve Sahm kuralı (SAHMREALTIME). Her biri tek cümlelik yorumla gelir, dokununca son 5 yılın grafiği açılır. ICE BofA tahvil farkı serisinde FRED lisans nedeniyle sadece son birkaç yılı veriyor olabilir; yüzdelik dilim mevcut geçmişe göre hesaplanır.

**FRED anahtarı (ücretsiz):** fredaccount.stlouisfed.org adresinde hesap aç → **API Keys** → **Request API Key**. Çıkan 32 karakterlik anahtarı repo ayarlarında **Secrets and variables → Actions → New repository secret** ile `FRED_API_KEY` adıyla ekle. Anahtar olmadan da takvim çalışır, ama sadece kurala göre bilinen tarihlerle (Fed, TCMB, TÜİK, ISM); değerler ve geçmiş etki analizi olmaz.

## Piyasalar arası analiz (Piyasalar sekmesi)
`macro.py`, her tam taramanın başında (gün içi 4S taraması hariç) 22 varlığın 10 yıllık verisini Yahoo'dan çeker: S&P 500, Nasdaq 100, Russell 2000, gelişmiş ve gelişmekte olan piyasalar, BIST 100 (TL ve dolar bazında), ABD 10Y ve 3 aylık faiz, uzun vadeli tahvil (TLT), yüksek getirili şirket tahvili (HYG), dolar endeksi, EUR/USD, USD/TRY, altın, gümüş, petrol, bakır, doğalgaz, Bitcoin, Ethereum ve VIX. Liste `config.yaml` → `macro.assets`.

- **Haftalık getiriler** kullanılır (farklı saat dilimleri ve tatil günleri günlük veride yanlış eşleşir). Faizlerde baz puan değişimi, diğerlerinde yüzde getiri.
- **Şu an paneli:** 10Y faiz eğilimi, getiri eğrisi (10Y − 3A, ters eğri uyarısı), dolar, VIX bölgesi, kredi piyasası (HYG 200G), bakır/altın oranı ve hisse–tahvil ilişkisi (hisse ve tahvil birlikte mi düşüyor, yoksa tahvil hisseyi dengeliyor mu).
- **İlişkiler zamanla değişir:** Seçili çiftler için 52 haftalık kayan korelasyon grafiği (ör. S&P 500 – 10Y faiz). Faiz–hisse ilişkisinin döneme göre yön değiştirdiğini burada görürsün.
- **Her varlık için:** 1 hafta / 1 ay / 3 ay / yılbaşından beri değişim, 200G durumu, en çok birlikte ve ters hareket ettiği varlıklar, ana etkenlerle (S&P 500, 10Y faiz, dolar, petrol, altın, Bitcoin, VIX) 1 ve 5 yıllık korelasyon, duyarlılık ("faiz 10 bp artınca ≈ −%1,2"), ilişkisi son yılda değişen etkenler ve son 4 haftadaki etken hareketlerinin olası destek/baskısı.
- **Korelasyon matrisi:** 6 ay, 1 yıl, 2 yıl, 5 yıl.
- **Hisseler için:** Grafik ekranında hissenin S&P 500 (beta ile), 10Y faiz, dolar, petrol, altın ve Bitcoin ile 1 yıllık korelasyonu. İzleme sekmesinde listenin kendi içindeki ortalama korelasyonu ve "etkin bağımsız hisse sayısı" (n / (1 + (n−1)·ortalama korelasyon)), ortalama etken duyarlılığı.

Korelasyon nedensellik değildir ve zamanla değişir; uygulamadaki yorumlar bu yüzden "son dönemde böyle hareket etti" diye yazılır.

## Sektör liderleriyle korelasyon
`sectors.py`, her hisse ve kripto için günlük getirilerle (son ~6 ay) şunları hesaplar:
- **US:** hissenin sektör ETF'i (Teknoloji XLK, Finans XLF, Sağlık XLV …) ile korelasyon ve beta, sektörün lider hisseleriyle (ör. Teknoloji: NVDA, MSFT, AAPL, AVGO) korelasyon ve son 3 ayda sektörüne göre göreli performans.
- **BIST:** sektör endeksi (banka XBANK, sanayi XUSIN, teknoloji XUTEK; diğerlerinde BIST 100) ve lider hisseler (ör. bankalar: GARAN, AKBNK, YKBNK, ISCTR).
- **Kripto:** coinin grubu (Katman 1, Katman 2, DeFi, Meme, Yapay zekâ, Ödeme, Oyun) ve grubun liderleri, ayrıca BTC ve ETH ile korelasyon ve beta.

Liderler `config.yaml` → `sectors.leaders` ve `sectors.crypto_groups` altında; istediğin gibi değiştirebilirsin. Listede olmayan bir sektörde liderler, aynı sektördeki en yüksek işlem hacimli hisselerden otomatik seçilir. Sonuçlar grafik ekranında, İzleme kartlarında ve sinyal kartlarında (sektörüne göre 3 aylık performans) görünür. **Piyasalar** sekmesinde ayrıca **ABD sektörleri** grubu var: 11 sektör ETF'i ve yarı iletkenler, 3 aylık performansa göre sıralı, S&P 500, 10Y faiz, dolar ve petrolle 1 yıllık korelasyonlarıyla (hangi sektör faiz yükselişinden nasıl etkileniyor).

## Yükseliş piyasası stratejileri
WT dipten dönüş stratejisi geçmiş testte en iyi, endeks 200 günlük ortalamanın altındayken çalıştı. Piyasa yükselişteyken denemek için üç alım stratejisi var (sadece günlük, `perf.py`):
- **Trendde WT dönüşü:** Fiyat 200G'nin, 50G de 200G'nin üstünde (yükseliş trendi). WT1 −20'nin altındayken WT2'yi yukarı keser (trend içinde geri çekilmeden dönüş).
- **52 haftalık zirve kırılımı:** Kapanış son 252 barın en yükseği, önceki 20 barda yeni zirve yok, hacim 50 günlük ortalamanın en az 1,5 katı.
- **Göreli güç:** Ayın ilk işlem gününde, 200G üstündeki hisseler arasında son 6 ayda (son ay hariç) en çok yükselen %10. Uygulamada bugünkü en güçlü %10 listelenir.

Uygulamada **Sinyaller** sekmesinin üstündeki seçiciden strateji değiştirilir. Bu listeler her akşamki tam taramada sunucuda hesaplanır (cihazdaki kırılım ayarları etkilemez). **Performans** sekmesinin başındaki **Strateji karşılaştırması** tablosu, her stratejinin endeks 200G üstünde ve altındayken rastgele alıma göre farkını gösterir. ✓ işareti, sonucun dönemin iki yarısında da pozitif olduğu anlamına gelir. Birden fazla strateji deneyip en iyisini seçmek geçmiş sonucu olduğundan iyi gösterir; bu yüzden tek bir sayıya değil, iki yarıda da tutarlı olup olmadığına bak. Parametreler `config.yaml` → `strategies`.

## Rejim stratejisi (ADX + EMA) — ayrı sekme
Kendi modülü (`regime.py`) ve uygulamada kendi sekmesi (**Rejim**) var. Kararlar günlük kapanışa göre; her sinyalde hacim son 20 mum ortalamasının en az %20 üstünde olmalı; stop ve hedefler ATR(14) ile.

| Rejim | Koşul | Giriş | Çıkış | Stop |
|---|---|---|---|---|
| Yükselen | ADX > 25, fiyat > EMA50, EMA20 > EMA50 | EMA20'ye geri çekilme, RSI 40–65'ten yukarı dönüş, hacimli yeşil mum | 3,5 ATR hedef ya da EMA20 altında 2 kapanış | 2 ATR altı |
| Düşen | ADX > 25, fiyat < EMA50, EMA20 < EMA50 | Alım yok. EMA20 direncinden hacimli kırmızı mumla red, RSI 35–60'tan aşağı → açığa satış | 3 ATR aşağı hedef ya da EMA20 üstünde kapanış | 2 ATR üstü |
| Yatay | ADX ≤ 25 | Alt Bollinger (20, 2) teması, RSI 35 altından yukarı dönüş, hacim; risk/ödül ≥ 1,5 | Üst Bollinger ya da RSI > 68 | 1,5 ATR altı |
| Geçiş | ADX > 25 ama EMA'lar uyumsuz | İşlem yok | | |

Sekmede: bugünkü sinyaller (alım ve açığa satış), her hissenin durumu (arama bütün durumlarda, satıra dokununca grafik; grafik arka planı yeşil/kırmızı/gri/renksiz) ve geçmiş test (alım+short, sadece alım, kural bazında sonuçlar). Ayarlar `config.yaml` → `strategies.regime`.

## Risk haberleri (opsiyonel, ayrı workflow)
İzleme listendeki ve sinyal veren sembollerin haberlerini 30 dakikada bir tarar (hafta içi NY 06:00–19:00 arası, hafta sonu 4 saatte bir). Önemli olanları Telegram'a gönderir, uygulamada da kartlarda 📰 etiketi, İzleme sekmesinin başında liste ve grafik ekranında haber olarak gösterir. **Al-sat sinyali üretmez.** Amaç hisse ihracı, yönetim değişikliği, tahmin düşürme, soruşturma, iflas riski gibi gelişmeleri kaçırmamak.

- **Kaynaklar:** US için Yahoo Finance RSS ve SEC EDGAR başvuruları (hisse ihracı izahnameleri 424B, 8-K maddeleri: 5.02 yönetim değişikliği, 4.02 tablolara güvenilmemesi, 3.01 kotasyon uyarısı vb.). BIST için Türkçe, kripto için İngilizce Google Haberler. Hiçbiri anahtar istemez, ama resmî API olmadıkları için zaman zaman değişebilir veya geçici olarak yanıt vermeyebilirler.
- **Sınıflandırma:** Anahtar kelime kuralları (İngilizce ve Türkçe). Repo secret'larına `ANTHROPIC_API_KEY` eklersen her çalışmada en fazla 40 haber Claude'a da yorumlatılır: ilgisiz haberler elenir, her habere 1-2 cümlelik Türkçe açıklama eklenir. Bu, API kullanımı kadar ücretlendirilir.
- **Önem:** 1 düşük, 2 orta, 3 yüksek. Telegram'a 2 ve üstü gider. İzleme listendeki hisseler için olumsuz haberlerde 1 de gider (`config.yaml` → `news.alert_min_severity`).
- **İlk çalışma** son 48 saatin haberlerini kaydeder ama Telegram'a göndermez, böylece bir anda yığılma olmaz.
- Sonuçlar `news-data` adlı ayrı bir dala yazılır (her seferinde tek commit, geçmiş birikmez). Uygulama haberleri oradan okur. Pages ayarına dokunmana gerek yok.

**Kurulum:** GitHub'da **Add file → Create new file**, dosya adı `.github/workflows/news.yml`. İçeriğe `wtapp/tools/news.yml` dosyasının içeriğini yapıştır ve **Commit changes**. Sonra **Actions → news → Run workflow** ile ilk çalışmayı başlat. Telegram secret'ları zaten varsa ek bir şey gerekmez.

## Sinyal performansı
Her tam taramada `perf.py`, `config.yaml`'daki kırılım kuralını evrendeki her sembolün 10 yıllık geçmişine uygular (US ve BIST; kripto borsaları daha kısa geçmiş veriyor). Kural canlı taramayla birebir aynıdır. Her sinyal için 5, 20 ve 60 bar sonraki getiri ve ATR stopuna 20 bar içinde değip değmediği ölçülür. Sonuçlar gruplara ayrılır: güçlü/zayıf, trend yönünde/tersine, endeks 200G üstünde/altındayken.

**Rastgele alım karşılaştırması:** Taranan her hisse her gün alınıp aynı süre tutulsaydı ne olurdu, o da hesaplanır (tüm günler, endeks 200G üstü, altı). **Fark** sütunu, her sinyalin getirisinden aynı gün bütün hisselerin ortalama getirisini çıkarır. Böylece piyasanın genel hareketi ayıklanır ve sinyalin kendi katkısı görünür. Fark sıfıra yakınsa sinyal, o gün rastgele bir hisse almaktan daha iyi değildir.

Bilmen gerekenler:
- Hesap, uygulamadaki kırılım ayarlarına göre değil, sunucudaki varsayılanlara göre yapılır.
- Bugün işlem gören semboller kullanılır. Borsadan çıkmış veya batmış şirketler yok, bu yüzden sonuçlar gerçekte olduğundan biraz iyi görünebilir. Bu tabloda işlem maliyeti dahil değil (İşlem testinde dahil).
- Az örnekli gruplar (30'dan az) "az" olarak işaretlenir.

## İşlem testi (Performans → İşlem testi)
"Sinyalden 20 bar sonra" tablosu sinyalin kalitesini ölçer, stratejinin kendisini değil. Trend stratejileri kazananı uzun tutup kaybedeni erken keserek para kazandırır; bunu görmek için `sim.py` sinyalleri gerçekten uygular:

- **Giriş:** sinyalden sonraki gün açılışta.
- **İlk stop:** giriş − 2×ATR. **İz süren stop:** girişten beri en yüksek kapanış − 3×ATR, sadece yukarı gider.
- **Süre:** en fazla 120 gün. Fiyat stopun altında açılırsa satış açılıştan.
- **Maliyet:** alım+satım US %0,1, BIST %0,3, kripto %0,3.
- **Portföy:** aynı anda en fazla 10 hisse, her biri paranın 1/10'u; boş yer nakitte bekler. Aynı gün fazla sinyal varsa işlem hacmi yüksek olanlar önce.

Ekranda:
- **Portföy tablosu:** her strateji için yıllık getiri, zirveden en büyük düşüş ve paranın ortalama ne kadarının hissede olduğu. Karşılaştırma satırları: endeksi al-tut ve "endeks 200G üstündeyse tut, altındaysa nakit" kuralı. Her stratejinin altında "yalnız 200G üstünde giriş" versiyonu var.
- **Grafik:** 100 birimin zaman içinde nereye gittiği (logaritmik ölçek).
- **Yıllara göre:** endeks ve strateji yıl yıl.
- **İşlem başına · endekse göre:** her işlemin net getirisi eksi aynı günlerdeki endeks getirisi, endeks 200G üstü/altı ayrı; ✓ = dönemin iki yarısında da pozitif.
- **Son işlemler:** giriş/çıkış tarihi, çıkış nedeni (stop, iz süren stop, süre doldu, açık).

Ayarlar `config.yaml` → `simulation`. Temettüler (endeks dahil) ve nakdin faizi hesaba katılmaz. Bugün işlem gören hisseler kullanıldığı için batan şirketler yok.

**Veri dönemi:** US ve BIST için 10 yıl (`markets.us.history`, `markets.bist.history`). US'de önce 3 aylık veriyle fiyat/hacim filtresi yapılır, 10 yıllık geçmiş sadece filtreyi geçen hisseler için indirilir; tarama süresi birkaç dakika uzayabilir. Endekslerdeki birim değişiklikleri (BIST 100'ün 2020'de iki sıfır atması) ve BIST hisselerinde Yahoo'nun düzeltmediği bedelsiz sermaye artırımları otomatik düzeltilir.

## Uygulamadaki ayarlar
- **WT alpha (ana gösterge):** n1, n2, sinyal SMA, OS1/OS2/OB1/OB2 bantları, çıkıştan sonra listede tutma süresi. Kaydedince `wt_params.json` güncellenir ve tüm piyasalar yeniden taranır.
- **Kırılım tetikleyicileri:** Supertrend (ATR, çarpan), EMA kesişimi (hızlı/yavaş), MACD kesişimi (12/26/9). "Herhangi biri" veya "hepsi birlikte" seçilebilir. Bir de tetikleyicinin son kaç bar içinde olması gerektiği ayarlanır.
- **RSI teyidi:** Ayırıcı (güçlü/zayıf), zorunlu veya kapalı. Kesişim ya da 50 seviyesi.
- **Yön:** OS listelerinde yükseliş, OB listelerinde düşüş aranır. Devam sinyalleri ayrıca açılabilir.

Kırılım ayarları cihazda anında uygulanır, sunucuya gitmez.

## Grafik
- Büyük ok: güçlü sinyal (tetikleyici + RSI teyidi). Sarı nokta: zayıf sinyal.
- Sinyaller sadece sembol WT bölgesindeyken veya bölgeden çıktıktan sonraki N bar içinde işaretlenir.
- WT panelinde ±45/±55 bantları ve bölgeye giriş noktaları gösterilir.
- Grafik altyapısı TradingView Lightweight Charts™ (Apache 2.0).

## Yerelde çalıştırma
```bash
pip install -r requirements.txt
python scan.py --market us            # gerçek veri
python scan.py --market all --demo    # internetsiz sentetik veri
python tools/build_preview.py         # demo verisiyle tek dosyalık preview.html
```

## Dosyalar
| | |
|---|---|
| `scan.py` | Aşama 1 + Aşama 2 + çıktı |
| `context.py` | Trend (50/200), ATR, zirveden uzaklık, piyasa durumu |
| `perf.py` | Sinyal performansı (geçmiş test) ve yükseliş piyasası stratejileri |
| `regime.py` | Rejim stratejisi (ADX + EMA): yükselen / düşen / yatay / geçiş, giriş, stop ve çıkış kuralları |
| `sim.py` | İşlem testi: stop ve çıkışlarla gerçek işlem, portföy ve endeksle karşılaştırma |
| `macro.py` | Piyasalar arası analiz (korelasyonlar, etkenler, hisse duyarlılıkları) |
| `sectors.py` | Sektör endeksi / ETF ve sektör liderleriyle korelasyon (hisse ve kripto) |
| `news.py` | Risk haberleri (ayrı workflow: `.github/workflows/news.yml`, kopyası `tools/news.yml`) |
| `econcal.py` | Ekonomik takvim, Fed beklentisi, veri günlerindeki piyasa tepkisi (news.yml içinde çalışır) |
| `indicators.py` | WaveTrend, Supertrend, EMA, RSI |
| `data.py` | yfinance (US, BIST), ccxt (kripto) |
| `db.py`, `export.py` | SQLite ve uygulama JSON'ları |
| `config.yaml` | Likidite filtreleri, varsayılan kırılım ayarları |
| `wt_params.json` | WT alpha parametreleri (uygulama bu dosyayı günceller) |
| `bist_symbols.txt` | BIST sembol listesi |
| `docs/` | Web uygulaması |
| `tools/scan.yml` | Reponun en üstündeki `.github/workflows/scan.yml` dosyasının güncel hali |
| `my_symbols.json` | İzleme listesi (uygulama reponun en üstündeki kopyayı günceller) |

## Bilinmesi gerekenler
- Veriler Yahoo Finance'ten (resmî olmayan API) ve borsaların açık API'lerinden geliyor. Yahoo zaman zaman GitHub sunucularından gelen istekleri sınırlayabilir. Bir tarama başarısız olursa bir sonraki zamanlanmış çalışma tekrar dener.
- Binance ABD'deki sunuculardan gelen istekleri engeller. Bu durumda kripto verisi otomatik olarak Kraken'den çekilir.
- GitHub, public repolarda 60 gün boyunca hiçbir değişiklik olmazsa zamanlanmış görevleri durdurur. Durursa Actions sekmesinden tek tıkla yeniden açabilirsin.
