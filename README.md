# SSD Medya Kurtarıcı & Görüntüleyici (MacBook / Apple Silicon)

Harici SSD'nizi MacBook'a (Apple Silicon / A3250) taktığınızda **Finder'da görünmeyen**, **açılmayan**, **yanlış/eksik uzantılı** veya **format/codec uyumsuzluğu** yaşayan fotoğraf ve videoları otomatik tarayıp tespit eden ve tek tıkla **tüm programlarla uyumlu** şekilde dışarı çıkartan araç.

## ⚡ MacBook'ta Tek Satırda Güncelleme & Başlatma (Kopyala - Yapıştır)

Uygulama MacBook'ta zaten kuruluysa **Terminal**'e şu tek satırı yapıştırın (eski sürümü kapatır, son sürümü çeker, `/Applications` içine günceller ve otomatik açar):

```zsh
cd ~/ssd-fixer && git fetch origin && git reset --hard origin/main && chmod +x MacBook_Kurulum.command && ./MacBook_Kurulum.command
```

## 🆕 MacBook'ta İlk Kez Tek Satırda Kurulum (Veya Sıfırdan Kur / Güncelle)

MacBook'unuzda henüz `~/ssd-fixer` yoksa (veya hem ilk kurulum hem güncelleme tek komutla olsun isterseniz) **Terminal**'e şunu yapıştırın:

```zsh
([ -d ~/ssd-fixer/.git ] && cd ~/ssd-fixer && git fetch origin && git reset --hard origin/main || (rm -rf ~/ssd-fixer && git clone https://github.com/blgymtr/ssd-fixer.git ~/ssd-fixer)) && chmod +x ~/ssd-fixer/MacBook_Kurulum.command && ~/ssd-fixer/MacBook_Kurulum.command
```

Bu komut:
1. Uygulamayı `~/ssd-fixer` klasörüne indirir veya son sürüme günceller.
2. **`SSD Medya Kurtarici.app`** uygulamasını MacBook'un **Uygulamalar (`/Applications`)** ve **Launchpad** menüsüne kurar.
3. Uygulamayı otomatik olarak başlatır.

Bundan sonra bir daha Terminal açmadan **Launchpad / Uygulamalar** üzerinden normal bir Mac uygulaması gibi açabilirsiniz.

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
- **Tek Tuşla Bozmadan Ayırt, Onar ve Otomatik Masaüstüne Düzenli Klasörle (Büyük SSD Modu):**
  - **Orijinal SSD'ye Dokunmadan Ayırtma & Onarım:** Sağlam dosyaları korur; onarılabilir bozuk/hasarlı foto (başlık kazıma + `sips` + kesik JPEG kurtarma + `ffmpeg`), video (`moov`/konteyner onarımı + GPU yeniden kodlama), PDF ve ZIP/Office belgelerini otomatik düzeltir; açılmayan ağır hasarlıları ve `0x00` sıfırlanmış dosyaları ayrı `Bozuk_ve_Hasarlilar/` klasörüne ve raporuna ayırır.
  - **Resim & Videoları Yer / Yıl / Zamana Göre Klasörleme:** Fotoğraf ve videoları birlikte seçilen düzende (`Yıl / Yer / Ay`, `Yer / Yıl / Ay`, `Yıl / Ay / Tarih+Yer` vb.) klasörler ve galeri ekranında Tarih, Yıl, Yer, Boyut, Hasar durumuna göre anında sıralar.
  - **Belge & Metinleri Konularına Göre Otomatik Ayırma:** PDF, DOCX/XLSX/PPTX/ODT, TXT/MD/CSV/HTML/RTF dosyalarının başlığını ve iç metnini çevrimdışı analiz ederek `Finans & Fatura`, `Resmi & Hukuk`, `İş & Projeler`, `Eğitim & Akademik`, `Sağlık & Spor`, `Seyahat & Bilet`, `Yazılım & Teknik`, `Ev & Araç`, `Alışveriş & Garanti`, `Kişisel Notlar`, `Tablo & Veriler` konularına göre otomatik klasörler ve tümünü Masaüstünde tek bir ana klasöre koyar.
- **Akıllı Arşivleme, Benzer Foto/Video Tespiti & Tatil/Etkinlik Kategorileme:**
  - **Benzer Resim, Benzer Video & Tekrarlayan Klasör Tespiti:** Tüm resimlerde (128-bit algısal dHash + renk doğrulaması + seri çekim/burst en net kare seçici), tüm videolarda (3 kare algısal hash + süre eşleşmesi) ve tüm dosya türlerinde (SHA-256) kopya/benzer dosyalar ile tekrarlayan ve boş klasörleri otomatik tespit eder.
  - **Bulanık / Kazara Çekim & Ekran Görüntüsü Ayıklama:** Aşırı bulanık, karanlık/cep içi kazara çekimleri `Silinecekler/Bulanik_ve_Hatali_Cekimler/` içine ayırır; ekran görüntülerini isteğe bağlı olarak `Ekran_Goruntuleri/Yıl/Ay/` klasörüne veya `Silinecekler`'e yönlendirir.
  - **Live Photo & RAW+JPG Çift Koruması:** iPhone Live Photo (`.HEIC/.JPG + .MOV`) ve kamera `RAW + JPG` çiftlerini otomatik eşleştirip birbirinden koparmadan aynı klasörde korur (veya isteğe bağlı RAW/JPG sadeleştirme sunar).
  - **`Silinecekler` Klasörü (Sıfır Risk):** Hiçbir dosyayı kalıcı silmez; birebir kopyaları, benzer foto/videoları, bulanık kareleri ve 0-bayt/sıfırlanmış dosyaları `Silinecekler/` klasörüne ayırıp nedenleriyle birlikte `SILINECEKLER_RAPORU.txt` üretir.
  - **Yıl / Ay Arşivleme, Tatil / Etkinlik & Çevrimdışı GPS Haritası:** EXIF, video metadata, dosya adı ve GPS (çevrimdışı Türkiye + dünya şehir/tatil beldesi rehberi) ile dosyaları `Yıl / Ay` ve aynı `Tatil` / `Etkinlik` klasörlerinde toplar; çevrimdışı GPS haritası + zaman çizelgesi sunar ve macOS **Fotoğraflar (Photos.app)** albümlerine tek tıkla aktarabilir.
  - **Video ve Resimler Aynı Klasörde:** Tüm dosya türleri için fotoğraflar ve videolar ayrı klasörlere bölünmeden aynı yıl/ay/etkinlik klasöründe birlikte arşivlenir. Opsiyonel tarih+yer dosya adlandırma (`2024-07-29_10-15-00_Antalya_...`) destekler.
  - **Otomatik Dosya Düzeltme, SHA-256 Doğrulama & Kaldığı Yerden Devam (Checkpoint):** Arşivleme sırasında gizli/kilitli/izin sorunlarını, eksik/yanlış uzantıları, uyumsuz/hasarlı foto/videoları (JPG/MP4) ve EXIF tarihlerini düzeltir; her aktarımı `SHA-256` ile doğrular ve kablo çıkması/kesinti durumunda kaldığı yerden devam eder (Taşıma modunda Geri Al destekli).
- **İki SSD / Klasör Karşılaştır & Eşitle (Diff & Sync):** İki diski içerik hash'iyle (isim/klasör değişmiş olsa bile) karşılaştırıp eksikleri 1 veya 2 yönlü SHA-256 doğrulamalı eşitler.
- **Donanım Hızlandırmalı Akıllı Video Sıkıştırıcı:** Büyük videoları Apple Silicon GPU (`hevc_videotoolbox` / `h264_videotoolbox`) ile çekim tarihini koruyarak %45–70 küçültür (orijinalleri asla kalıcı silmez).
- **SSD Sağlık Erken Uyarı & Disk Doluluk Haritası:** S.M.A.R.T. durumu, salt-okunur hız testi (MB/sn), I/O takılma gecikmesi ve sıfırlanmış/hasarlı dosya oranıyla 0–100 sağlık puanı + kategori/klasör doluluk haritası ve en büyük 50 dosyayı gösterir.
- **Güvenli:** Varsayılan **Güvenli Kopyala** modunda orijinal SSD'deki hiçbir dosyayı silmez; çıkartılan/arşivlenen dosyaları `~/Desktop/SSD_Arsiv` veya `~/Desktop/SSD_Kurtarilanlar` klasörüne kaydeder.
