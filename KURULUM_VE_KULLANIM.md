# SSD Medya Kurtarıcı & Görüntüleyici (MacBook / Apple Silicon)

Harici SSD'nizi yeni nesil MacBook (A3250 / Apple Silicon) bilgisayarınıza bağladığınızda **Finder'da görünmeyen**, **gizli bayraklı / bozuk FinderInfo'lu**, **Çöp / Kurtarma klasörlerinde kalmış** veya **format/codec uyumsuzluğu nedeniyle önizlenemeyen** fotoğraf ve videoları tek yerden görmek, görünür yapmak ve Mac'e kurtarmak için hazırlanmıştır.

## Kurulum ve Çalıştırma (MacBook'ta)

1. Bu `ssd-medya-kurtarici` klasörünü MacBook'unuza (örneğin Masaüstü'ne) kopyalayın.
2. Harici SSD'nizi MacBook'a takın.
3. İlk çalıştırmada Terminal'i açıp şu tek satırı çalıştırın (dosyaya çalıştırma izni verir ve karantina kilidini kaldırır):
   ```zsh
   chmod +x ~/Desktop/ssd-medya-kurtarici/Baslat_Mac.command && xattr -cr ~/Desktop/ssd-medya-kurtarici
   ```
4. Ardından **`Baslat_Mac.command`** dosyasına **çift tıklayın** (veya sağ tık → Aç).
5. Tarayıcınızda otomatik olarak `http://127.0.0.1:8765` açılacaktır.

> **Alternatif (Terminal'den direkt başlatma):**
> ```zsh
> cd ~/Desktop/ssd-medya-kurtarici
> python3 app.py
> ```

## Program Ne Yapar?

- **SSD Dosya Sistemi Teşhisi:** SSD'nin **exFAT**, **NTFS**, **APFS** veya **HFS+** olduğunu ve yazılabilirlik durumunu gösterir.
  - *NTFS ise:* macOS NTFS diskleri salt-okunur açar; bu durumda **Mac'e Kurtar** butonuyla dosyaları `~/Desktop/SSD_Kurtarilanlar` klasörüne eksiksiz kopyalayabilirsiniz.
  - *exFAT ise:* Windows'tan kalma gizli (`hidden`) bayrakları, nokta (`.`) önekleri ve bozuk `com.apple.FinderInfo` (`brok`) bayraklarını **Görünür Yap** ile doğrudan düzeltebilirsiniz.
- **Derin Medya Taraması:** Finder'ın sakladığı klasörleri, `.Trashes` / `$RECYCLE.BIN` / `FOUND.000` dizinlerini ve uzantısı kaybolmuş medya dosyalarını (magic-byte taramasıyla) bulur. `._*` AppleDouble çöp dosyalarını otomatik ayıklar.
- **Önizleme & Format Dönüştürme:**
  - Fotoğrafları (HEIC, RAW/CR2/NEF/ARW/DNG, TIFF vb.) macOS'un yerleşik `sips` aracıyla ek kurulum olmadan önizler ve **JPG**'ye çevirir.
  - Mac QuickTime'ın açmadığı videolar (`.mkv`, `.avi`, `.wmv`, `.mts`, `.flv`, `.3gp` vb.) için **IINA / VLC** ile açma veya **MP4 (H.264/AAC)**'e çevirme sunar.

## İsteğe Bağlı: Açılmayan Videolar İçin (MKV / AVI / WMV / MTS)

MacBook'ta açılmayan videoları doğrudan oynatmak veya tek tıkla MP4'e çevirmek isterseniz:

- **Ücretsiz oynatıcı:** [IINA](https://iina.io/) (Apple Silicon için en iyi yerel oynatıcı) veya [VLC](https://www.videolan.org/)
- **Tek tıkla MP4 dönüştürme için `ffmpeg`:**
  ```zsh
  brew install ffmpeg
  ```

## Güvenlik ve Veri Koruması

- Program **hiçbir dosyanızı silmez** ve internete hiçbir veri göndermez (sadece yerel `127.0.0.1` üzerinde çalışır).
- **Mac'e Kurtar** ve **MP4 / JPG Çevir** işlemleri orijinal SSD'deki dosyalara dokunmadan `~/Desktop/SSD_Kurtarilanlar` içine yeni kopya oluşturur.
