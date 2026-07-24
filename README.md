# QRadar · Offense Daily Brief

Her gün **09:00**'da bir önceki günün IBM QRadar offense'lerini çeken, her biri için
**analiz + çözüm önerisi** üreten ve sonucu **grafikli bir web panelinde** gösteren
küçük bir platform.

```
QRadar REST API ──> collector.py ──> SQLite (reports.db) ──> app.py (Flask) ──> dashboard.html
   (offense+event)     (analiz/öneri)       (rapor deposu)        (JSON API)        (grafikler)
```

## 📸 Önizleme

![Panel — genel görünüm](assets/dashboard.png)

Offense satırına tıklayınca o offense için üretilen analiz, kök neden, çözüm adımları ve yanlış-pozitif olasılığı açılır:

![Offense detayı — analiz & öneri](assets/offense-detail.png)

<p align="center"><img src="assets/dashboard-mobile.png" alt="Mobil görünüm" width="320"></p>

## ⚡ En kolay yol — hazır site, kurulum yok

Hiçbir paket kurmadan (sadece Python 3.9+ ile) tek dosya çalışır:

- **Windows:** `start.bat`'a çift tıkla
- **Linux/macOS:** `./start.sh` (ya da `python3 qradar_brief.py`)

Tarayıcı otomatik açılır → `http://localhost:8050`. İlk açılışta **örnek veriyle** gelir,
böylece nasıl göründüğünü hemen görürsün. `.env` dosyasına QRadar host + token girince
gerçek offense'lere geçer ve her gün 09:00'da kendi kendine toplar. Başka hiçbir şey gerekmez.

> `qradar_brief.py` tek başına yeterlidir (web sunucusu + zamanlayıcı + QRadar istemcisi bir arada,
> yalnızca standart kütüphane). Aşağıdaki modüler dosyalar ise Docker/systemd ile "kurumsal" dağıtım içindir.

---

## 📥 Veri kaynağı: Outlook "IBM QRadar" klasörü

Bu kurulumda offense'ler QRadar REST API'den değil, SOC (Barikat) tarafından
Outlook'a düşen **olay bildirim formu** e-postalarından okunur. `.env` içinde:

```
SOURCE=outlook
MS_MAILBOX=secops@olka.com.tr
OUTLOOK_FOLDER=IBM QRadar
```

Araç, klasördeki maillerden şu alanları ayrıştırır: Olay Kayıt No, SIEM Alarm No,
Olay Adı (DT#### use-case), Olay Tipi, Kaynak/Hedef IP, Kaynak Kullanıcı, Analist,
serbest açıklama ve olayın **açık/kapalı (RESOLVED)** durumu. Aynı olayın açılış +
kapanış maili birleştirilir (en güncel durum korunur). Önem derecesi, e-postadaki
"Kritiklik Derecesi" varsa ondan; yoksa yapay zekâ analizinin değerlendirmesinden gelir.

### Azure AD uygulama kaydı (sunucunun mailbox'ı okuyabilmesi için)
Sunucu, 09:00'da kimse oturum açmadan mailbox'ı okuyacağı için **uygulama izni**
(client credentials) gerekir:

1. **Azure Portal → Microsoft Entra ID → App registrations → New registration** (isim: `qradar-daily-brief`).
2. **Certificates & secrets → New client secret** → değeri `MS_CLIENT_SECRET`'e yaz.
3. **API permissions → Microsoft Graph → Application permissions → `Mail.Read`** ekle → **Grant admin consent**.
4. Overview'daki **Application (client) ID** → `MS_CLIENT_ID`, **Directory (tenant) ID** → `MS_TENANT_ID`.
5. (Önerilen, en dar yetki) Yalnızca ilgili mailbox'a erişim: Exchange Online'da
   **Application Access Policy** ile uygulamayı sadece `secops@olka.com.tr` kutusuna kısıtla.

Bunlar tamamlanınca `python3 qradar_brief.py --once` dünün maillerini çeker.
İzinleri IT/Exchange yöneticiniz vermelidir; bu adımlar yetki gerektirir.

> Alternatif (uygulama kaydı yapılamıyorsa): `SOURCE=api` ile klasik QRadar REST API yolu da hazırdır.

---

## 🐙 GitHub'da yayınlama

### 🔒 Önce güvenlik (önemli)
- **`.env` dosyasını ASLA commit'leme.** İçinde QRadar token'ın var. `.gitignore` bunu zaten engelliyor; sadece `.env.example` paylaşılır.
- Repo **public** olacaksa, hiçbir gerçek IP / hostname / token repoda bulunmasın. Örnek dosyalardaki `sirket.local` gibi yer tutucuları kullan.
- Yanlışlıkla token push edersen: token'ı QRadar'da **hemen iptal et** (Admin → Authorized Services) ve yenisini üret. Git geçmişinden silmek tek başına yeterli değildir.

### Repoyu oluşturma
```bash
cd qradar-daily
git init
git add .
git commit -m "QRadar Offense Daily Brief - ilk surum"
git branch -M main
git remote add origin https://github.com/<kullanici>/<repo>.git
git push -u origin main
```
`.gitignore` sayesinde `.env`, `reports.db`, `__pycache__` ve loglar dışarıda kalır.

### GitHub Pages (yalnızca DEMO)
GitHub Pages **statik** dosya sunar; Python arka ucu orada çalışmaz. Bu yüzden `docs/`
klasöründe örnek veriyle çalışan bir **demo vitrini** hazır. Yayınlamak için:

1. GitHub'da repo → **Settings → Pages**
2. **Source:** `Deploy from a branch` → **Branch:** `main` → **Folder:** `/docs` → Save
3. Birkaç dakika sonra: `https://<kullanici>.github.io/<repo>/`

Bu demo herkese açık ve **sahte veri** gösterir (üstte uyarı bandı var). Gerçek QRadar
verisini gösteren sürüm **iç ağdaki sunucunda** çalışmalı (aşağıdaki dağıtım bölümlerine bak),
`siem.olka.com.tr` gibi bir iç adresle.

### Repo yapısı
```
qradar-daily/
├── qradar_brief.py         # tek dosya / kurulumsuz surum (server+scheduler+client)
├── app.py collector.py qradar_client.py analyzer.py   # moduler surum
├── templates/dashboard.html
├── static/chart.min.js
├── docs/                   # GitHub Pages demo (statik, ornek veri)
├── deploy/                 # nginx + systemd (siem.olka.com.tr)
├── Dockerfile docker-compose.yml
├── .github/workflows/ci.yml
├── .gitignore .env.example requirements.txt LICENSE README.md
```

---

## Bileşenler

| Dosya | Görev |
|---|---|
| `qradar_client.py` | REST API istemcisi: offense listesi + Ariel/AQL ile event çekme |
| `analyzer.py` | Offense başına analiz & çözüm önerisi (LLM ya da kural tabanlı) |
| `collector.py` | Günlük toplama, SQLite'a yazma, zamanlayıcı (APScheduler) |
| `app.py` | Flask: dashboard'u ve JSON API'yi sunar |
| `templates/dashboard.html` | Grafikli panel (Chart.js) |

## Kurulum

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # sonra .env içini doldur
```

### 1) QRadar token
Console > **Admin > Authorized Services** altından bir servis ekleyip
üretilen **SEC token**'ı `.env` içindeki `QRADAR_TOKEN` alanına yaz. Rol olarak
en az *offenses* ve *Ariel* okuma yetkisi yeterli.

### 2) Denemek (QRadar olmadan)
```bash
python collector.py --demo    # örnek veriyle reports.db doldurur
python app.py                 # http://localhost:8050
```

### 3) Gerçek çalıştırma
```bash
python collector.py --once        # dün için hemen bir rapor üret
python app.py                     # paneli aç
```

## Zamanlama (her gün 09:00)

**Seçenek A — uygulama içi zamanlayıcı** (tek komut, sürekli çalışır):
```bash
python collector.py --schedule
```

**Seçenek B — sistem cron** (önerilen, prod için):
```cron
0 9 * * *  cd /opt/qradar-daily && /opt/qradar-daily/venv/bin/python collector.py --once >> run.log 2>&1
```

**Seçenek C — systemd** (`collector` + `dashboard` iki servis):
```ini
# /etc/systemd/system/qradar-dashboard.service
[Service]
WorkingDirectory=/opt/qradar-daily
ExecStart=/opt/qradar-daily/venv/bin/python app.py
Restart=always
[Install]
WantedBy=multi-user.target
```
Zamanlama için ayrıca bir `.timer` (09:00) ile `collector.py --once` tetiklenir.

## Analiz modu

- `ANTHROPIC_API_KEY` **tanımlıysa**: her offense, event örnekleriyle birlikte modele
  gönderilir; özet, kök neden, yanlış-pozitif olasılığı ve remediation adımları JSON olarak döner.
- **Tanımlı değilse**: magnitude/kategori bazlı deterministik bir öneri üretilir (fallback),
  yani sistem yine de çalışır.

## API uçları

| Uç | Açıklama |
|---|---|
| `GET /` | Dashboard |
| `GET /api/summary` | En son rapor (JSON) |
| `GET /api/summary/2026-07-22` | Belirli gün |
| `GET /api/dates` | Mevcut rapor tarihleri |

## Notlar
- `QRADAR_API_VERSION` kurulumunuzun desteklediği sürüm olmalı (Console'da
  `/api/help/versions` ile görebilirsiniz).
- Offense filtresi hem `start_time` hem `last_updated_time` üzerinden dünü kapsar;
  ihtiyaca göre `qradar_client.get_offenses_for_day` içinde daraltılabilir.
- Ariel sorguları büyük ortamlarda yavaş olabilir; `LIMIT` ve `LAST 24 HOURS` ile sınırlandı.
