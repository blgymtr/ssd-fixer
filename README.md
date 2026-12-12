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
- **Güvenli:** Orijinal SSD'deki hiçbir dosyayı silmez; çıkartılan dosyaları `~/Desktop/SSD_Kurtarilanlar/Cikartilan_Medyalar` klasörüne kaydeder.
