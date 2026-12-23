# SSD Medya Kurtarıcı & Görüntüleyici (MacBook / Apple Silicon)

Harici SSD'nizi MacBook'a (Apple Silicon / A3250) taktığınızda **Finder'da görünmeyen**, **açılmayan**, **yanlış/eksik uzantılı** veya **format/codec uyumsuzluğu** yaşayan fotoğraf ve videoları otomatik tarayıp tespit eden ve tek tıkla **tüm programlarla uyumlu** şekilde dışarı çıkartan araç.

## MacBook'ta Tek Satırda Kurulum

MacBook'unuzda **Terminal**'i açıp şu tek satırı yapıştırın:

```zsh
git clone https://github.com/blgymtr/ssd-fixer.git ~/ssd-fixer && ~/ssd-fixer/MacBook_Kurulum.command
```

Bu komut:
1. Uygulamayı `~/ssd-fixer` klasörüne indirir.
2. **`SSD Medya Kurtarici.app`** uygulamasını MacBook'un **Uygulamalar (`/Applications`)** ve **Launchpad** menüsüne kurar.
3. Uygulamayı otomatik olarak başlatır.

Bundan sonra bir daha Terminal açmadan **Launchpad / Uygulamalar** üzerinden normal bir Mac uygulaması gibi açabilirsiniz.

## Güncelleme (İleride Yeni Sürüm Çıktığında)

```zsh
cd ~/ssd-fixer && git pull && ./MacBook_Kurulum.command
```

## Özellikler

- **Otomatik SSD Algılama:** Harici SSD'yi taktığınızda yeni takılan diski otomatik fark eder ve dosya sistemini (`exFAT`, `NTFS`, `APFS`, `HFS+`) gösterir.
- **Derin Sorun Tespiti:**
  - Finder'da görünmeyen gizli (`.` / `hidden` bayraklı / bozuk `FinderInfo` / kilitli) medya dosyaları
  - `.Trashes`, `$RECYCLE.BIN`, `FOUND.000` içinde kalmış dosyalar
  - Uzantısı kaybolmuş veya yanlış uzantılı (örn. `.jpg` görünüp içi `WEBP`/`HEIC` olan) dosyalar
  - Mac QuickTime/Önizleme'nin açamadığı video ve fotoğraf formatları (`.mkv`, `.avi`, `.wmv`, `.mts`, `.flv`, `.3gp`, RAW vb.)
  - `._*` AppleDouble çöp dosyalarını otomatik ayıklar.
- **Tüm Programlarla %100 Uyumlu Dışa Aktarma:**
  - **Evrensel (Önerilen):** `JPG` + `MP4 (H.264 yuv420p avc1 + AAC 48kHz + faststart)` — Apple Silicon GPU (`h264_videotoolbox`) hızlandırmalı. macOS Fotoğraflar, QuickTime, iPhone, Windows, Premiere Pro, DaVinci Resolve, Final Cut Pro, WhatsApp dahil her yerde açılır.
  - **Hızlı Paketle (0 Kayıp Remux):** Uygun videolarda yeniden kodlamadan saniyeler içinde MP4'e paketler.
  - **Kurgu / Pro:** `PNG` + `Apple ProRes 422 MOV`.
  - **Kayıpsız Fotoğraf:** `PNG` + Evrensel `MP4`.
- **Akıllı Arşivleme, Benzer Resim Tespiti & Tatil/Etkinlik Kategorileme:**
  - **Otomatik Benzer Resim & Tekrarlayan Dosya/Klasör Tespiti:** Tüm resimlerdeki görsel benzerleri (128-bit algısal dHash + renk doğrulaması), tüm dosya türlerindeki birebir kopyaları (SHA-256) ve tekrarlayan klasörleri otomatik tespit eder; en yüksek çözünürlüklü/kaliteli asıl dosyayı korur.
  - **`Silinecekler` Klasörü (Sıfır Risk):** Hiçbir dosyayı kalıcı silmez; birebir kopyaları, benzer resimleri ve kurtarılamaz 0-bayt/sıfırlanmış dosyaları `Silinecekler/` klasörüne ayırıp nedenleriyle birlikte `SILINECEKLER_RAPORU.txt` üretir.
  - **Yıl / Ay Arşivleme & Tatil / Etkinlik Gruplama:** EXIF, video metadata, dosya adı ve GPS (çevrimdışı Türkiye + dünya şehir/tatil beldesi rehberi) ile dosyaları `Yıl / Ay` ve aynı `Tatil` / `Etkinlik` klasörlerinde toplar; isimleri önizlemede düzenlenebilir.
  - **Video ve Resimler Aynı Klasörde:** Tüm dosya türleri için fotoğraflar ve videolar ayrı klasörlere bölünmeden aynı yıl/ay/etkinlik klasöründe birlikte arşivlenir.
  - **Otomatik Dosya Düzeltme:** Arşivleme sırasında gizli/kilitli/izin sorunlarını, eksik/yanlış uzantıları, uyumsuz/hasarlı foto ve videoları (JPG/MP4) ve EXIF çekim tarihlerini tek tıkla otomatik düzeltir (Taşıma modunda Geri Al destekli).
- **Güvenli:** Varsayılan **Güvenli Kopyala** modunda orijinal SSD'deki hiçbir dosyayı silmez; çıkartılan/arşivlenen dosyaları `~/Desktop/SSD_Arsiv` veya `~/Desktop/SSD_Kurtarilanlar` klasörüne kaydeder.
