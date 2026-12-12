#!/bin/zsh
# SSD Medya Kurtarıcı — MacBook Tek Tıkla Kurulum (Setup)

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_SRC="$SCRIPT_DIR/SSD Medya Kurtarici.app"
APP_DST="/Applications/SSD Medya Kurtarici.app"

clear
echo "============================================================"
echo "   SSD Medya Kurtarıcı — MacBook Kurulum Sihirbazı (Setup)"
echo "============================================================"
echo ""

if [ ! -d "$APP_SRC" ]; then
  echo "HATA: 'SSD Medya Kurtarici.app' klasörü bulunamadı!"
  read -r "?Kapatmak için Enter'a basın..."
  exit 1
fi

echo "1/3) Eski oturum kapatılıyor ve uygulama izinleri ayarlanıyor..."
if [ -f "/tmp/ssd_medya_kurtarici.pid" ]; then
  OLD_PID="$(cat /tmp/ssd_medya_kurtarici.pid 2>/dev/null)"
  [ -n "$OLD_PID" ] && kill "$OLD_PID" 2>/dev/null || true
  rm -f /tmp/ssd_medya_kurtarici.pid
fi
chmod +x "$APP_SRC/Contents/MacOS/SSDMedyaKurtarici"
chmod +x "$SCRIPT_DIR/Baslat_Mac.command" 2>/dev/null || true
xattr -cr "$APP_SRC" 2>/dev/null || true

echo "2/3) Uygulamalar (/Applications) klasörüne kuruluyor..."
rm -rf "$APP_DST" 2>/dev/null || true
if cp -R "$APP_SRC" "$APP_DST" 2>/dev/null; then
  xattr -cr "$APP_DST" 2>/dev/null || true
  echo "     ✓ Kuruldu: $APP_DST"
else
  # Yönetici izni gerekirse ~/Applications içine kur
  mkdir -p "$HOME/Applications"
  APP_DST="$HOME/Applications/SSD Medya Kurtarici.app"
  rm -rf "$APP_DST"
  cp -R "$APP_SRC" "$APP_DST"
  xattr -cr "$APP_DST" 2>/dev/null || true
  echo "     ✓ Kuruldu: $APP_DST"
fi

echo "3/3) Video dönüştürme aracı (ffmpeg) kontrol ediliyor..."
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if command -v ffmpeg >/dev/null 2>&1; then
  echo "     ✓ ffmpeg zaten kurulu!"
else
  echo "     ℹ ffmpeg henüz kurulu değil (sadece MKV/AVI/WMV -> MP4 çevirme için gerekir)."
  if command -v brew >/dev/null 2>&1; then
    echo -n "     Homebrew algılandı. ffmpeg şimdi kurulsun mu? (e/h): "
    read -r ans
    if [[ "$ans" == "e" || "$ans" == "E" ]]; then
      brew install ffmpeg
    fi
  else
    echo "     İleride MKV/AVI çevirmek isterseniz Terminal'de 'brew install ffmpeg' kurabilirsiniz."
  fi
fi

echo ""
echo "============================================================"
echo "  KURULUM TAMAMLANDI!"
echo "  Artık Launchpad veya Uygulamalar klasöründen"
echo "  'SSD Medya Kurtarıcı' uygulamasını normal program gibi"
echo "  açabilirsiniz. Uygulama şimdi başlatılıyor..."
echo "============================================================"
sleep 1
open "$APP_DST"
