#!/bin/zsh
# SSD Medya Kurtarıcı & Görüntüleyici — macOS Başlatıcı
# Bu dosyaya çift tıklayarak (veya sağ tık -> Aç) programı başlatabilirsiniz.

cd "$(dirname "$0")" || exit 1

echo "========================================================"
echo "  SSD Medya Kurtarıcı & Görüntüleyici Başlatılıyor..."
echo "========================================================"

# Python 3 kontrolü (Homebrew veya Apple CLT)
PYTHON_BIN=""
for cand in "/opt/homebrew/bin/python3" "/usr/local/bin/python3" "/usr/bin/python3" "$(command -v python3 2>/dev/null)"; do
  if [ -n "$cand" ] && [ -x "$cand" ]; then
    # Apple'ın kurulu olmayan stub python3'ü olup olmadığını kontrol et
    if "$cand" --version >/dev/null 2>&1; then
      PYTHON_BIN="$cand"
      break
    fi
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo ""
  echo "HATA: MacBook'unuzda henüz Python 3 aktif görünmüyor."
  echo "Çözüm: Açılan pencerede 'Yükle' diyerek Apple Komut Satırı Araçlarını kurun"
  echo "veya Terminal'de şu komutu çalıştırın:"
  echo "  xcode-select --install"
  echo ""
  xcode-select --install 2>/dev/null || true
  read -r "?Devam etmek için Enter'a basın..."
  exit 1
fi

echo "Kullanılan Python: $PYTHON_BIN"
"$PYTHON_BIN" "./app.py"
