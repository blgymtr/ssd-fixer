#!/usr/bin/env python3
"""
Akıllı Arşivleyici, Benzer Resim / Tekrarlayan Dosya & Klasör Bulucu,
Otomatik Dosya Düzeltici ve Tatil / Etkinlik Kümeleme Motoru.

Tamamen Python 3 standart kütüphanesiyle çalışır (ek paket zorunlu değildir).
Varsa Pillow (PIL), macOS sips veya ffmpeg ile hızlandırılmış görsel parmak izi üretir.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import math
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"

try:
    from PIL import Image as _PILImage, ImageOps as _PILImageOps
    HAS_PIL = True
except Exception:
    _PILImage = None
    _PILImageOps = None
    HAS_PIL = False

# Türkçe ay adları (ASCII-güvenli, exFAT / macOS / Windows %100 uyumlu)
MONTH_NAMES_TR = {
    1: "01_Ocak",
    2: "02_Subat",
    3: "03_Mart",
    4: "04_Nisan",
    5: "05_Mayis",
    6: "06_Haziran",
    7: "07_Temmuz",
    8: "08_Agustos",
    9: "09_Eylul",
    10: "10_Ekim",
    11: "11_Kasim",
    12: "12_Aralik",
}

MONTH_SHORT_TR = {
    1: "Ocak",
    2: "Subat",
    3: "Mart",
    4: "Nisan",
    5: "Mayis",
    6: "Haziran",
    7: "Temmuz",
    8: "Agustos",
    9: "Eylul",
    10: "Ekim",
    11: "Kasim",
    12: "Aralik",
}

# Anlamsız / jenerik klasör isimleri (etkinlik/tatil etiketi olarak kullanılmaz)
GENERIC_FOLDER_NAMES = {
    "dcim", "camera", "camera roll", "cameraroll", "100apple", "101apple",
    "102apple", "103apple", "104apple", "105apple", "100andro", "100media",
    "100canon", "100nikon", "100msdcf", "100gopro", "gopro", "dji",
    "photos", "pictures", "images", "videos", "movies", "media", "files",
    "downloads", "desktop", "documents", "music", "audio", "misc", "other",
    "fotograflar", "fotoğraflar", "fotolar", "resimler", "videolar", "filmler",
    "dosyalar", "belgeler", "indirilenler", "masaustu", "masaüstü", "karisik",
    "karışık", "yedek", "yedekler", "backup", "backups", "arsiv", "arşiv",
    "archive", "yeni klasor", "yeni klasör", "new folder", "untitled",
    "untitled folder", "adsiz klasor", "adsız klasör", "screenshots",
    "ekran goruntuleri", "ekran görüntüleri", "whatsapp images",
    "whatsapp video", "whatsapp documents", "telegram", "instagram",
    "snapchat", "recents", "all", "tumu", "tümü", "temp", "tmp",
    "ssd_kurtarilanlar", "cikartilan_medyalar", "disa_aktarilanlar",
    "silinecekler", "ssd_arsiv", "export", "exports", "import", "imports",
    "sent", "private", "saved pictures", "iphone", "ipad", "android",
    "telefon", "phone", "sd", "sdcard", "card", "volumes", "users", "home",
    "found.000", "found.001", ".trashes", "$recycle.bin", "lost+found",
}

VACATION_KEYWORDS = {
    "tatil", "gezi", "seyahat", "tur", "kamp", "otel", "plaj", "deniz",
    "yazlik", "yazlık", "kayak", "yayla", "ada", "tekne", "karavan",
    "vacation", "trip", "holiday", "travel", "beach", "resort", "hotel",
    "camp", "tour", "cruise", "summer", "winter", "yaz", "kis", "kış",
    "balayi", "balayı", "honeymoon", "roadtrip", "avrupa", "europe",
    "antalya", "bodrum", "marmaris", "fethiye", "cesme", "çeşme", "alacati",
    "alaçatı", "kas", "kaş", "kalkan", "alanya", "kemer", "side", "datca",
    "datça", "kusadasi", "kuşadası", "ayvalik", "ayvalık", "bozcaada",
    "gokceada", "gökçeada", "kapadokya", "cappadocia", "goreme", "göreme",
    "uludag", "uludağ", "kartalkaya", "palandoken", "palandöken", "erciyes",
    "sapanca", "abant", "uzungol", "uzungöl", "rize", "trabzon", "artvin",
    "mardin", "pamukkale", "olimpos", "olympos", "cunda", "assos", "akyaka",
    "dalyan", "oludeniz", "ölüdeniz", "kibris", "kıbrıs", "cyprus",
    "paris", "roma", "rome", "londra", "london", "barselona", "barcelona",
    "atina", "athens", "amsterdam", "prag", "prague", "viyana", "vienna",
    "dubai", "bali", "phuket", "maldivler", "maldives", "tokyo", "newyork",
}

EVENT_KEYWORDS = {
    "etkinlik", "dugun", "düğün", "nisan", "nişan", "kina", "kına", "nikah",
    "dogum", "doğum", "birthday", "wedding", "concert", "konser", "festival",
    "mezuniyet", "graduation", "parti", "party", "bayram", "yilbasi",
    "yılbaşı", "newyear", "piknik", "picnic", "toplanti", "toplantı",
    "konferans", "fuar", "sempozyum", "sergi", "mac", "maç", "turnuva",
    "organizasyon", "kutlama", "celebration", "event", "iftar", "kahvalti",
    "kahvaltı", "yemek", "dinner", "mangal", "sunnet", "sünnet", "mevlut",
    "mevlüt", "toren", "tören", "acilis", "açılış", "lansman", "workshop",
}

# Çevrimdışı mini konum rehberi (lat, lon, ad, radius_km, is_vacation_spot)
OFFLINE_PLACES = [
    # Türkiye tatil beldeleri & büyük şehirler
    (36.8969, 30.7133, "Antalya", 35, True),
    (36.5444, 31.9954, "Alanya", 25, True),
    (36.6028, 30.5598, "Kemer", 20, True),
    (36.7667, 31.3889, "Side", 20, True),
    (36.2018, 29.6377, "Kas", 25, True),
    (36.2644, 29.4136, "Kalkan", 15, True),
    (37.0344, 27.4305, "Bodrum", 28, True),
    (36.8550, 28.2742, "Marmaris", 25, True),
    (36.6217, 29.1164, "Fethiye", 28, True),
    (36.7220, 27.6850, "Datca", 25, True),
    (37.0545, 28.3264, "Akyaka", 18, True),
    (36.8342, 28.6414, "Dalyan", 18, True),
    (38.3228, 26.3064, "Cesme", 25, True),
    (38.2825, 26.3772, "Alacati", 12, True),
    (37.8579, 27.2610, "Kusadasi", 25, True),
    (37.9497, 27.3639, "Efes", 15, True),
    (39.3193, 26.6934, "Ayvalik", 25, True),
    (39.8350, 26.0700, "Bozcaada", 15, True),
    (40.1600, 25.8400, "Gokceada", 20, True),
    (39.4900, 26.3360, "Assos", 15, True),
    (38.6431, 34.8289, "Kapadokya", 35, True),
    (37.9204, 29.1211, "Pamukkale", 22, True),
    (40.1072, 29.1286, "Uludag", 20, True),
    (40.6914, 30.2672, "Sapanca", 20, True),
    (40.6064, 31.2797, "Abant", 20, True),
    (40.5947, 31.8053, "Kartalkaya", 18, True),
    (40.6192, 40.2944, "Uzungol", 22, True),
    (40.9500, 41.1000, "Ayder_Rize", 25, True),
    (41.0015, 39.7178, "Trabzon", 30, False),
    (41.0201, 40.5234, "Rize", 25, False),
    (41.1828, 41.8183, "Artvin", 30, True),
    (41.0082, 28.9784, "Istanbul", 42, False),
    (39.9334, 32.8597, "Ankara", 40, False),
    (38.4237, 27.1428, "Izmir", 38, False),
    (40.1885, 29.0610, "Bursa", 30, False),
    (37.0000, 35.3213, "Adana", 30, False),
    (37.0662, 37.3833, "Gaziantep", 30, False),
    (37.3212, 40.7245, "Mardin", 28, True),
    (37.1674, 38.7955, "Sanliurfa", 28, True),
    (37.8746, 32.4932, "Konya", 30, False),
    (39.7667, 30.5256, "Eskisehir", 28, False),
    (38.7312, 35.4787, "Kayseri", 28, False),
    (41.2867, 36.3300, "Samsun", 28, False),
    (36.8121, 34.6415, "Mersin", 28, False),
    (36.2023, 36.1613, "Hatay", 28, False),
    (40.1553, 26.4142, "Canakkale", 28, False),
    (41.6771, 26.5557, "Edirne", 25, False),
    (38.4942, 43.3800, "Van", 30, False),
    (39.9043, 41.2679, "Erzurum", 30, False),
    (40.6013, 43.0975, "Kars", 28, True),
    (35.3364, 33.3192, "Girne_Kibris", 25, True),
    (35.1856, 33.3823, "Lefkosa_Kibris", 25, True),
    (35.1264, 33.9400, "Magusa_Kibris", 25, True),
    # Popüler yurtdışı destinasyonlar
    (48.8566, 2.3522, "Paris", 35, True),
    (41.9028, 12.4964, "Roma", 35, True),
    (45.4408, 12.3155, "Venedik", 25, True),
    (45.4642, 9.1900, "Milano", 30, True),
    (43.7696, 11.2558, "Floransa", 25, True),
    (51.5074, -0.1278, "Londra", 40, True),
    (41.3874, 2.1686, "Barselona", 35, True),
    (40.4168, -3.7038, "Madrid", 35, True),
    (37.9838, 23.7275, "Atina", 30, True),
    (40.6401, 22.9444, "Selanik", 25, True),
    (36.3932, 25.4615, "Santorini", 20, True),
    (37.4467, 25.3289, "Mikonos", 20, True),
    (52.3676, 4.9041, "Amsterdam", 30, True),
    (50.0755, 14.4378, "Prag", 30, True),
    (48.2082, 16.3738, "Viyana", 30, True),
    (47.4979, 19.0402, "Budapeste", 30, True),
    (52.5200, 13.4050, "Berlin", 35, True),
    (48.1351, 11.5820, "Munih", 30, True),
    (47.3769, 8.5417, "Zurih", 25, True),
    (44.7866, 20.4489, "Belgrad", 28, True),
    (42.4247, 18.7712, "Kotor", 25, True),
    (43.8563, 18.4131, "Saraybosna", 25, True),
    (41.7151, 44.8271, "Tiflis", 28, True),
    (41.6168, 41.6367, "Batum", 22, True),
    (40.4093, 49.8671, "Baku", 30, True),
    (25.2048, 55.2708, "Dubai", 40, True),
    (27.9158, 34.3300, "Sarm_El_Seyh", 30, True),
    (30.0444, 31.2357, "Kahire", 35, True),
    (40.7128, -74.0060, "New_York", 45, True),
    (34.0522, -118.2437, "Los_Angeles", 45, True),
    (25.7617, -80.1918, "Miami", 35, True),
    (35.6762, 139.6503, "Tokyo", 45, True),
    (-8.4095, 115.1889, "Bali", 45, True),
    (7.8804, 98.3923, "Phuket", 35, True),
    (13.7563, 100.5018, "Bangkok", 40, True),
    (4.1755, 73.5093, "Maldivler", 50, True),
]

# Hassasiyet profilleri (128-bit h+v dHash Hamming + 2x2 RGB renk farkı + en-boy oranı farkı)
SIMILARITY_PROFILES = {
    "strict": {"max_hamming": 10, "max_color": 22.0, "max_aspect": 0.12, "vid_hamming": 12},
    "balanced": {"max_hamming": 18, "max_color": 35.0, "max_aspect": 0.22, "vid_hamming": 20},
    "broad": {"max_hamming": 28, "max_color": 48.0, "max_aspect": 0.35, "vid_hamming": 30},
}

RAW_CAMERA_EXTS = {
    ".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".pef", ".srw", ".raw",
}

SCREENSHOT_DIMS = {
    (1170, 2532), (1290, 2796), (1179, 2556), (1125, 2436), (1284, 2778),
    (1242, 2688), (828, 1792), (750, 1334), (1080, 2400), (1080, 2340),
    (1080, 1920), (1440, 3200), (1440, 3120), (1440, 2960), (1206, 2622),
    (1320, 2868), (1920, 1080), (2560, 1600), (2560, 1440), (2880, 1800),
    (3024, 1964), (3456, 2234), (3840, 2160), (2532, 1170), (2796, 1290),
    (1366, 768), (1440, 900), (1512, 982), (1728, 1117),
}

NATIVE_IMG_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".avif", ".jfif", ".jpe"}
CONVERT_IMG_EXTS = {
    ".heic", ".heif", ".tif", ".tiff", ".dng", ".cr2", ".cr3", ".nef",
    ".arw", ".orf", ".rw2", ".raf", ".pef", ".srw", ".psd", ".jp2", ".raw",
}
INCOMPATIBLE_VID_EXTS = {
    ".mkv", ".avi", ".wmv", ".flv", ".mts", ".m2ts", ".ts", ".3gp",
    ".3g2", ".mpg", ".mpeg", ".vob", ".asf", ".rm", ".rmvb", ".ogv",
    ".mxf", ".divx", ".f4v", ".mod", ".tod",
}


def run_cmd_org(cmd, timeout=20):
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        return res.returncode, res.stdout, res.stderr
    except Exception as e:
        return -1, b"", str(e).encode("utf-8", errors="replace")


def sanitize_folder_name(name: str, max_len: int = 64) -> str:
    """macOS/Windows/exFAT uyumlu, temiz ve okunaklı klasör adı üretir."""
    if not name:
        return "Genel"
    tr_map = str.maketrans({
        "ç": "c", "Ç": "C", "ğ": "g", "Ğ": "G", "ı": "i", "İ": "I",
        "ö": "o", "Ö": "O", "ş": "s", "Ş": "S", "ü": "u", "Ü": "U",
    })
    s = name.translate(tr_map)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", s)
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"_+", "_", s).strip("._- ")
    if not s:
        return "Genel"
    return s[:max_len].rstrip("._ ")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def lookup_offline_place(lat: float, lon: float):
    """Koordinata en yakın bilinen şehir/tatil beldesini bulur (tamamen çevrimdışı)."""
    best = None
    best_dist = 1e9
    for plat, plon, pname, radius, is_vac in OFFLINE_PLACES:
        d = haversine_km(lat, lon, plat, plon)
        if d <= radius and d < best_dist:
            best_dist = d
            best = (pname, is_vac, round(d, 1))
    return best


# =============================================================================
# SAF PYTHON EXIF / VIDEO META / BOYUT / TARİH OKUYUCU
# =============================================================================

def _parse_exif_datetime(s: str):
    if not s:
        return None
    s = s.strip().replace("\x00", "")
    m = re.match(r"(\d{4})[:\-/](\d{2})[:\-/](\d{2})[ T](\d{2}):(\d{2}):(\d{2})", s)
    if not m:
        return None
    try:
        y, mo, d, hh, mm, ss = (int(x) for x in m.groups())
        if not (1990 <= y <= 2035):
            return None
        dt = datetime(y, mo, d, hh, mm, ss)
        return int(dt.timestamp())
    except ValueError:
        return None


def _parse_tiff_exif(blob: bytes):
    """Saf Python TIFF/EXIF IFD ayrıştırıcı (DateTimeOriginal + GPS + Boyut)."""
    res = {}
    n = len(blob)
    if n < 14:
        return res
    endian = blob[0:2]
    if endian == b"II":
        bo = "<"
    elif endian == b"MM":
        bo = ">"
    else:
        return res
    magic = struct.unpack_from(bo + "H", blob, 2)[0]
    if magic != 42:
        return res
    ifd0_off = struct.unpack_from(bo + "I", blob, 4)[0]

    type_sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}

    def read_ifd(offset):
        entries = {}
        if offset <= 0 or offset + 2 > n:
            return entries
        count = struct.unpack_from(bo + "H", blob, offset)[0]
        if count > 256:
            count = 256
        pos = offset + 2
        for _ in range(count):
            if pos + 12 > n:
                break
            tag, ftype, fcount = struct.unpack_from(bo + "HHI", blob, pos)
            val_raw = blob[pos + 8: pos + 12]
            pos += 12
            tsz = type_sizes.get(ftype)
            if not tsz or fcount == 0 or fcount > 4096:
                continue
            total_bytes = tsz * fcount
            if total_bytes <= 4:
                data = val_raw[:total_bytes]
            else:
                val_off = struct.unpack_from(bo + "I", val_raw, 0)[0]
                if val_off + total_bytes > n:
                    continue
                data = blob[val_off: val_off + total_bytes]

            if ftype == 2:
                entries[tag] = data.decode("latin1", errors="ignore").rstrip("\x00").strip()
            elif ftype == 3:
                vals = struct.unpack_from(bo + f"{fcount}H", data, 0)
                entries[tag] = vals[0] if fcount == 1 else vals
            elif ftype == 4:
                vals = struct.unpack_from(bo + f"{fcount}I", data, 0)
                entries[tag] = vals[0] if fcount == 1 else vals
            elif ftype == 5:
                rats = []
                for i in range(fcount):
                    num, den = struct.unpack_from(bo + "II", data, i * 8)
                    rats.append(num / den if den else 0.0)
                entries[tag] = rats[0] if fcount == 1 else rats
            elif ftype == 10:
                rats = []
                for i in range(fcount):
                    num, den = struct.unpack_from(bo + "ii", data, i * 8)
                    rats.append(num / den if den else 0.0)
                entries[tag] = rats[0] if fcount == 1 else rats
        return entries

    ifd0 = read_ifd(ifd0_off)
    if not ifd0:
        return res

    # Boyutlar (TIFF / RAW için)
    if isinstance(ifd0.get(0x0100), int) and isinstance(ifd0.get(0x0101), int):
        res["width"] = ifd0[0x0100]
        res["height"] = ifd0[0x0101]

    dt_fallback = _parse_exif_datetime(ifd0.get(0x0132, "")) if isinstance(ifd0.get(0x0132), str) else None

    # Exif Sub-IFD
    exif_ptr = ifd0.get(0x8769)
    if isinstance(exif_ptr, int):
        exif_ifd = read_ifd(exif_ptr)
        for t in (0x9003, 0x9004):
            v = exif_ifd.get(t)
            if isinstance(v, str):
                ts = _parse_exif_datetime(v)
                if ts:
                    res["timestamp"] = ts
                    res["date_source"] = "exif"
                    break
        if "width" not in res and isinstance(exif_ifd.get(0xA002), int) and isinstance(exif_ifd.get(0xA003), int):
            res["width"] = exif_ifd[0xA002]
            res["height"] = exif_ifd[0xA003]

    if "timestamp" not in res and dt_fallback:
        res["timestamp"] = dt_fallback
        res["date_source"] = "exif"

    # GPS Sub-IFD
    gps_ptr = ifd0.get(0x8825)
    if isinstance(gps_ptr, int):
        gps_ifd = read_ifd(gps_ptr)
        lat_vals = gps_ifd.get(0x0002)
        lon_vals = gps_ifd.get(0x0004)
        lat_ref = gps_ifd.get(0x0001, "N")
        lon_ref = gps_ifd.get(0x0003, "E")
        if isinstance(lat_vals, list) and len(lat_vals) >= 3 and isinstance(lon_vals, list) and len(lon_vals) >= 3:
            lat = lat_vals[0] + lat_vals[1] / 60.0 + lat_vals[2] / 3600.0
            lon = lon_vals[0] + lon_vals[1] / 60.0 + lon_vals[2] / 3600.0
            if isinstance(lat_ref, str) and lat_ref.upper().startswith("S"):
                lat = -lat
            if isinstance(lon_ref, str) and lon_ref.upper().startswith("W"):
                lon = -lon
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 and not (abs(lat) < 0.001 and abs(lon) < 0.001):
                res["gps"] = (round(lat, 5), round(lon, 5))

    return res


def _read_jpeg_meta(path: Path):
    """JPEG başlığından hızlıca EXIF (tarih + GPS) ve piksel boyutunu okur."""
    res = {}
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"\xff\xd8":
                return res
            for _ in range(64):
                b = f.read(1)
                if not b:
                    break
                while b == b"\xff":
                    b = f.read(1)
                    if not b:
                        break
                if not b:
                    break
                marker = b[0]
                if marker in (0xD9, 0xDA):  # EOI / SOS
                    break
                if 0xD0 <= marker <= 0xD8 or marker == 0x01:
                    continue
                seg_len_b = f.read(2)
                if len(seg_len_b) < 2:
                    break
                seg_len = struct.unpack(">H", seg_len_b)[0]
                if seg_len < 2:
                    break
                payload_len = seg_len - 2
                if marker == 0xE1 and payload_len > 6 and "timestamp" not in res:
                    data = f.read(min(payload_len, 131072))
                    if payload_len > len(data):
                        f.seek(payload_len - len(data), os.SEEK_CUR)
                    if data.startswith(b"Exif\x00\x00"):
                        ex = _parse_tiff_exif(data[6:])
                        res.update(ex)
                elif marker in (0xC0, 0xC1, 0xC2, 0xC3) and payload_len >= 5:
                    sof = f.read(5)
                    if len(sof) == 5:
                        h, w = struct.unpack(">HH", sof[1:5])
                        res["width"] = w
                        res["height"] = h
                    if payload_len > 5:
                        f.seek(payload_len - 5, os.SEEK_CUR)
                else:
                    f.seek(payload_len, os.SEEK_CUR)
                if "width" in res and "timestamp" in res and "gps" in res:
                    break
    except OSError:
        pass
    return res


def _read_image_dims_fast(path: Path, ext: str):
    """PNG, GIF, BMP, WEBP boyutlarını saf Python ile okur."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
        if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
            w, h = struct.unpack(">II", head[16:24])
            return w, h
        if head[:6] in (b"GIF87a", b"GIF89a") and len(head) >= 10:
            w, h = struct.unpack("<HH", head[6:10])
            return w, h
        if head[:2] == b"BM" and len(head) >= 26:
            w, h = struct.unpack("<ii", head[18:26])
            return abs(w), abs(h)
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP" and len(head) >= 30:
            chunk = head[12:16]
            if chunk == b"VP8X" and len(head) >= 30:
                w = 1 + int.from_bytes(head[24:27], "little")
                h = 1 + int.from_bytes(head[27:30], "little")
                return w, h
            if chunk == b"VP8 " and len(head) >= 30:
                w = struct.unpack("<H", head[26:28])[0] & 0x3FFF
                h = struct.unpack("<H", head[28:30])[0] & 0x3FFF
                return w, h
            if chunk == b"VP8L" and len(head) >= 25:
                bits = struct.unpack("<I", head[21:25])[0]
                w = (bits & 0x3FFF) + 1
                h = ((bits >> 14) & 0x3FFF) + 1
                return w, h
    except OSError:
        pass
    return 0, 0


def _read_heic_exif_fast(path: Path):
    """HEIC/HEIF içindeki gömülü Exif bloğunu saf Python ile arar."""
    res = {}
    try:
        with open(path, "rb") as f:
            chunk = f.read(262144)
        idx = chunk.find(b"Exif\x00\x00")
        if idx != -1:
            res.update(_parse_tiff_exif(chunk[idx + 6: idx + 65536]))
    except OSError:
        pass
    return res


def _read_mp4_mov_meta_fast(path: Path):
    """MP4 / MOV / M4V kutularından (moov/mvhd/udta/meta) çekim tarihini ve GPS'i okur."""
    res = {}
    MAC_EPOCH_OFFSET = 2082844800
    try:
        file_size = path.stat().st_size
        with open(path, "rb") as f:
            pos = 0
            moov_data = None
            while pos + 8 <= file_size:
                f.seek(pos)
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                size, btype = struct.unpack(">I4s", hdr)
                hdr_len = 8
                if size == 1:
                    ext_b = f.read(8)
                    if len(ext_b) < 8:
                        break
                    size = struct.unpack(">Q", ext_b)[0]
                    hdr_len = 16
                elif size == 0:
                    size = file_size - pos
                if size < hdr_len:
                    break
                if btype == b"moov":
                    # moov atomunu oku (en fazla 4 MB)
                    read_len = min(size - hdr_len, 4 * 1024 * 1024)
                    moov_data = f.read(read_len)
                    break
                pos += size

            if moov_data:
                # 1) ISO 8601 creationdate (Apple QuickTime — yerel saat dilimi içerir, mvhd'den daha doğru!)
                m_iso = re.search(rb"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})", moov_data)
                if m_iso:
                    s = m_iso.group(1).decode() + " " + m_iso.group(2).decode()
                    ts = _parse_exif_datetime(s)
                    if ts:
                        res["timestamp"] = ts
                        res["date_source"] = "video_meta"

                # 2) mvhd creation_time (fallback)
                if "timestamp" not in res:
                    idx = moov_data.find(b"mvhd")
                    if idx >= 4 and idx + 20 < len(moov_data):
                        ver = moov_data[idx + 4]
                        if ver == 0 and idx + 16 <= len(moov_data):
                            ct = struct.unpack_from(">I", moov_data, idx + 8)[0]
                        elif ver == 1 and idx + 20 <= len(moov_data):
                            ct = struct.unpack_from(">Q", moov_data, idx + 8)[0]
                        else:
                            ct = 0
                        unix_ts = ct - MAC_EPOCH_OFFSET
                        if 631152000 <= unix_ts <= 2051222400:  # 1990..2035
                            res["timestamp"] = int(unix_ts)
                            res["date_source"] = "video_meta"

                # 3) GPS ISO 6709 koordinatı (örn. +36.8969+030.7133/)
                m_gps = re.search(rb"([+-]\d{2}\.\d{3,6})([+-]\d{2,3}\.\d{3,6})", moov_data)
                if m_gps:
                    try:
                        lat = float(m_gps.group(1))
                        lon = float(m_gps.group(2))
                        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0 and not (abs(lat) < 0.001 and abs(lon) < 0.001):
                            res["gps"] = (round(lat, 5), round(lon, 5))
                    except ValueError:
                        pass
    except OSError:
        pass
    return res


def parse_filename_datetime(name: str):
    """Dosya adından gerçek çekim tarihini çıkarır (IMG_20240715_143022, WhatsApp Image 2024-07-15 vb.)."""
    patterns = [
        # YYYYMMDD_HHMMSS veya YYYYMMDD-HHMMSS
        r"(?<!\d)(199\d|20[0-3]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[_\-\s\.T]?([01]\d|2[0-3])([0-5]\d)([0-5]\d)(?!\d)",
        # YYYY-MM-DD HH.MM.SS / YYYY-MM-DD at HH.MM.SS
        r"(?<!\d)(199\d|20[0-3]\d)[\-_./](0[1-9]|1[0-2])[\-_./](0[1-9]|[12]\d|3[01])(?:[_\-\sT]|(?:\s+at\s+))([01]?\d|2[0-3])[:.\-]([0-5]\d)[:.\-]([0-5]\d)(?!\d)",
        # YYYY-MM-DD (saatsiz)
        r"(?<!\d)(199\d|20[0-3]\d)[\-_./](0[1-9]|1[0-2])[\-_./](0[1-9]|[12]\d|3[01])(?!\d)",
        # IMG-20240715-WA0001 / VID_20240715 / 20240715
        r"(?<!\d)(199\d|20[0-3]\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)",
    ]
    for pat in patterns:
        m = re.search(pat, name)
        if m:
            g = [int(x) for x in m.groups()]
            y, mo, d = g[0], g[1], g[2]
            hh, mm, ss = (g[3], g[4], g[5]) if len(g) >= 6 else (12, 0, 0)
            try:
                dt = datetime(y, mo, d, hh, mm, ss)
                return int(dt.timestamp())
            except ValueError:
                continue
    return None


def extract_file_metadata(item: dict):
    """Bir dosyanın gerçek tarihini, GPS konumunu ve (resimse) çözünürlüğünü çıkarır."""
    p = Path(item["path"])
    kind = item.get("kind", "other")
    ext = (item.get("ext") or p.suffix).lower()

    meta = {
        "timestamp": 0,
        "date_source": "none",
        "gps": None,
        "width": 0,
        "height": 0,
    }

    if not p.exists():
        return meta

    # 1) Türe özel gömülü metadata (EXIF / MP4 / TIFF / HEIC)
    if kind == "image":
        if ext in (".jpg", ".jpeg", ".jfif", ".jpe"):
            ex = _read_jpeg_meta(p)
            meta.update({k: v for k, v in ex.items() if v})
        elif ext in (".tif", ".tiff", ".dng", ".cr2", ".nef", ".arw"):
            try:
                with open(p, "rb") as f:
                    ex = _parse_tiff_exif(f.read(131072))
                meta.update({k: v for k, v in ex.items() if v})
            except OSError:
                pass
        elif ext in (".heic", ".heif"):
            ex = _read_heic_exif_fast(p)
            meta.update({k: v for k, v in ex.items() if v})
        else:
            w, h = _read_image_dims_fast(p, ext)
            if w and h:
                meta["width"], meta["height"] = w, h
    elif kind == "video":
        if ext in (".mp4", ".mov", ".m4v", ".3gp", ".3g2"):
            ex = _read_mp4_mov_meta_fast(p)
            meta.update({k: v for k, v in ex.items() if v})

    # 2) Dosya adından tarih (EXIF yoksa — örn. WhatsApp / ekran görüntüsü)
    if not meta["timestamp"]:
        fn_ts = parse_filename_datetime(p.name)
        if fn_ts:
            meta["timestamp"] = fn_ts
            meta["date_source"] = "filename"

    # 3) Dosya sistemi zaman damgası (en son fallback)
    if not meta["timestamp"]:
        try:
            st = p.stat()
            candidates = []
            mt = int(st.st_mtime)
            if 631152000 <= mt <= 2051222400:
                candidates.append(mt)
            bt = int(getattr(st, "st_birthtime", 0) or 0)
            if 631152000 <= bt <= 2051222400:
                candidates.append(bt)
            if candidates:
                meta["timestamp"] = min(candidates)
                meta["date_source"] = "file_stat"
        except OSError:
            pass

    return meta


# =============================================================================
# ALGISAL GÖRSEL PARMAK İZİ (128-BIT H+V dHash + 2x2 RGB RENK İMZASI)
# =============================================================================

def _rgb16_to_fingerprint(rgb_bytes: bytes, width: int = 0, height: int = 0):
    """16x16x3 (768 bayt) RGB piksel tamponundan 128-bit dHash + 2x2 renk imzası hesaplar."""
    if len(rgb_bytes) < 768:
        return None

    # 16x16 gri tonlama matrisi
    gray = [[0.0] * 16 for _ in range(16)]
    # 2x2 kadran RGB toplamları (4 kadran * 3 kanal = 12 değer)
    quad_r = [0, 0, 0, 0]
    quad_g = [0, 0, 0, 0]
    quad_b = [0, 0, 0, 0]

    idx = 0
    for y in range(16):
        qy = 0 if y < 8 else 2
        row = gray[y]
        for x in range(16):
            r = rgb_bytes[idx]
            g = rgb_bytes[idx + 1]
            b = rgb_bytes[idx + 2]
            idx += 3
            row[x] = 0.299 * r + 0.587 * g + 0.114 * b
            q = qy + (0 if x < 8 else 1)
            quad_r[q] += r
            quad_g[q] += g
            quad_b[q] += b

    # 9x8 yatay gradyan -> 64-bit h_hash
    # 16x16'yı 9x8'e yumuşak örnekleyelim
    h_hash = 0
    bit = 0
    for r_i in range(8):
        y0 = r_i * 2
        y1 = y0 + 1
        vals = []
        for c_i in range(9):
            xf = c_i * (15.0 / 8.0)
            x0 = int(xf)
            x1 = min(15, x0 + 1)
            frac = xf - x0
            v0 = gray[y0][x0] * (1.0 - frac) + gray[y0][x1] * frac
            v1 = gray[y1][x0] * (1.0 - frac) + gray[y1][x1] * frac
            vals.append((v0 + v1) * 0.5)
        for c_i in range(8):
            if vals[c_i] > vals[c_i + 1]:
                h_hash |= (1 << bit)
            bit += 1

    # 8x9 dikey gradyan -> 64-bit v_hash
    v_hash = 0
    bit = 0
    grid89 = []
    for r_i in range(9):
        yf = r_i * (15.0 / 8.0)
        y0 = int(yf)
        y1 = min(15, y0 + 1)
        frac = yf - y0
        row_vals = []
        for c_i in range(8):
            x0 = c_i * 2
            x1 = x0 + 1
            v0 = (gray[y0][x0] + gray[y0][x1]) * 0.5
            v1 = (gray[y1][x0] + gray[y1][x1]) * 0.5
            row_vals.append(v0 * (1.0 - frac) + v1 * frac)
        grid89.append(row_vals)
    for r_i in range(8):
        for c_i in range(8):
            if grid89[r_i][c_i] > grid89[r_i + 1][c_i]:
                v_hash |= (1 << bit)
            bit += 1

    colors = []
    for q in range(4):
        colors.append(round(quad_r[q] / 64.0, 1))
        colors.append(round(quad_g[q] / 64.0, 1))
        colors.append(round(quad_b[q] / 64.0, 1))

    aspect = round(width / height, 3) if (width > 0 and height > 0) else 0.0
    return {
        "h": h_hash,
        "v": v_hash,
        "c": colors,
        "w": width,
        "h_px": height,
        "ar": aspect,
    }


def _parse_bmp_to_rgb(bmp_bytes: bytes, expected_size: int = 16):
    """sips'ten dönen NxN BMP'yi (N*N*3) baytlık RGB24 tamponuna dönüştürür."""
    if len(bmp_bytes) < 54 or bmp_bytes[:2] != b"BM":
        return None
    pixel_off = struct.unpack_from("<I", bmp_bytes, 10)[0]
    w = struct.unpack_from("<i", bmp_bytes, 18)[0]
    h = struct.unpack_from("<i", bmp_bytes, 22)[0]
    bpp = struct.unpack_from("<H", bmp_bytes, 28)[0]
    top_down = h < 0
    h = abs(h)
    if w != expected_size or h != expected_size or bpp not in (24, 32):
        return None
    bytes_per_px = bpp // 8
    row_stride = ((w * bytes_per_px + 3) // 4) * 4
    if pixel_off + row_stride * h > len(bmp_bytes):
        return None
    out = bytearray(expected_size * expected_size * 3)
    oi = 0
    for y in range(expected_size):
        src_y = y if top_down else (expected_size - 1 - y)
        row_start = pixel_off + src_y * row_stride
        for x in range(expected_size):
            p = row_start + x * bytes_per_px
            b, g, r = bmp_bytes[p], bmp_bytes[p + 1], bmp_bytes[p + 2]
            out[oi] = r
            out[oi + 1] = g
            out[oi + 2] = b
            oi += 3
    return bytes(out)


def _rgb160_to_fingerprint_and_quality(rgb160: bytes, width: int = 0, height: int = 0):
    """
    160x160x3 RGB tamponundan TEK GEÇİŞTE hem 16x16 algısal parmak izini (128-bit dHash + renk)
    hem de yüksek doğruluklu 160x160 Laplacian netlik ve parlaklık kalite metriklerini hesaplar.
    """
    SZ = 160
    if len(rgb160) < SZ * SZ * 3:
        return None

    # 160x160 gri tonlama dizisi
    gray = [0.0] * (SZ * SZ)
    sum_l = 0.0
    sum_l2 = 0.0
    for i in range(SZ * SZ):
        p = i * 3
        lv = 0.299 * rgb160[p] + 0.587 * rgb160[p + 1] + 0.114 * rgb160[p + 2]
        gray[i] = lv
        sum_l += lv
        sum_l2 += lv * lv

    # 10x10 blok ortalaması (her blokta 4 örnek nokta -> çok hızlı ve pürüzsüz) ile 16x16 RGB üret
    rgb16 = bytearray(16 * 16 * 3)
    oi = 0
    offsets = (2, 7)
    for by in range(16):
        y0 = by * 10
        for bx in range(16):
            x0 = bx * 10
            sr = sg = sb = 0
            for dy in offsets:
                row_off = (y0 + dy) * SZ * 3
                for dx in offsets:
                    p = row_off + (x0 + dx) * 3
                    sr += rgb160[p]
                    sg += rgb160[p + 1]
                    sb += rgb160[p + 2]
            rgb16[oi] = sr >> 2
            rgb16[oi + 1] = sg >> 2
            rgb16[oi + 2] = sb >> 2
            oi += 3

    fp = _rgb16_to_fingerprint(bytes(rgb16), width, height)
    if not fp:
        return None

    n_px = SZ * SZ
    mean_l = sum_l / n_px
    var_l = max(0.0, (sum_l2 / n_px) - (mean_l * mean_l))
    std_l = math.sqrt(var_l)

    # 2D Laplacian netlik skoru (160x160'ta gerçek odak dışı bulanıklığı net ayırır!)
    lap_sum = 0.0
    lap_sum2 = 0.0
    n_lap = (SZ - 2) * (SZ - 2)
    for y in range(1, SZ - 1):
        r0 = (y - 1) * SZ
        r1 = y * SZ
        r2 = (y + 1) * SZ
        for x in range(1, SZ - 1):
            v = (-4.0 * gray[r1 + x]) + gray[r0 + x] + gray[r2 + x] + gray[r1 + x - 1] + gray[r1 + x + 1]
            lap_sum += v
            lap_sum2 += v * v
    lap_mean = lap_sum / n_lap
    sharpness = max(0.0, (lap_sum2 / n_lap) - (lap_mean * lap_mean))

    fp["sharp"] = round(sharpness, 1)
    fp["luma"] = round(mean_l, 1)
    fp["luma_std"] = round(std_l, 1)
    return fp


def compute_image_fingerprint(file_path: Path, known_w: int = 0, known_h: int = 0, tmp_dir: Path = None):
    """
    Bir fotoğrafın algısal parmak izini + 160x160 netlik/parlaklık kalite metriklerini çıkarır.
    Öncelik sırası: Pillow (en hızlı) -> macOS sips -> ffmpeg.
    """
    if not file_path.exists():
        return None
    w, h = known_w, known_h

    # 1) Pillow varsa (<3ms, bellek içi, sıfır subprocess)
    if HAS_PIL:
        try:
            with _PILImage.open(file_path) as im:
                im = _PILImageOps.exif_transpose(im)
                w, h = im.size
                small = im.convert("RGB").resize((160, 160), _PILImage.Resampling.BILINEAR)
                return _rgb160_to_fingerprint_and_quality(small.tobytes(), w, h)
        except Exception:
            pass

    # 2) macOS yerleşik sips (HEIC/RAW/JPG/PNG/TIFF/WEBP hepsini açar)
    if IS_MAC and shutil.which("sips"):
        tdir = tmp_dir or Path(tempfile.gettempdir())
        tmp_bmp = tdir / f"fp160_{hashlib.md5(str(file_path).encode('utf-8', errors='ignore')).hexdigest()}.bmp"
        try:
            rc, _, _ = run_cmd_org(
                ["sips", "-z", "160", "160", "-s", "format", "bmp", str(file_path), "--out", str(tmp_bmp)],
                timeout=12,
            )
            if rc == 0 and tmp_bmp.exists():
                rgb160 = _parse_bmp_to_rgb(tmp_bmp.read_bytes(), 160)
                if rgb160:
                    return _rgb160_to_fingerprint_and_quality(rgb160, w, h)
        finally:
            try:
                if tmp_bmp.exists():
                    tmp_bmp.unlink()
            except OSError:
                pass

    # 3) ffmpeg fallback (stdout raw rgb24 160x160)
    if shutil.which("ffmpeg"):
        rc, out, _ = run_cmd_org(
            [
                "ffmpeg", "-v", "error", "-i", str(file_path),
                "-frames:v", "1", "-vf", "scale=160:160", "-pix_fmt", "rgb24",
                "-f", "rawvideo", "-",
            ],
            timeout=15,
        )
        if rc == 0 and len(out) >= 160 * 160 * 3:
            return _rgb160_to_fingerprint_and_quality(out[:160 * 160 * 3], w, h)

    return None


def classify_image_quality(item: dict, meta: dict, fp: dict):
    """
    Fotoğrafın bulanık/karanlık/cep içi kazara çekim veya ekran görüntüsü olup olmadığını sınıflandırır.
    Döndürür: {"is_screenshot": bool, "quality_flag": str|None, "quality_reason": str}
    """
    name_low = item.get("name", "").lower()
    ext = (item.get("ext") or "").lower()
    w = (fp.get("w") if fp else 0) or meta.get("width", 0) or 0
    h = (fp.get("h_px") if fp else 0) or meta.get("height", 0) or 0
    has_camera_exif = meta.get("date_source") == "exif"

    # 1) Ekran görüntüsü tespiti
    is_screenshot = False
    if re.search(r"screenshot|screen[\s_\-]?shot|ekran[\s_\-]?resmi|ekran[\s_\-]?goruntu|ekran[\s_\-]?görüntü|^scr_|snipping", name_low):
        is_screenshot = True
    elif ext == ".png" and not has_camera_exif and ((w, h) in SCREENSHOT_DIMS or (h, w) in SCREENSHOT_DIMS):
        is_screenshot = True

    quality_flag = None
    quality_reason = ""
    if fp and not is_screenshot:
        sharp = fp.get("sharp", 999.0)
        luma = fp.get("luma", 128.0)
        luma_std = fp.get("luma_std", 50.0)

        if luma < 15.0 and luma_std < 13.0:
            quality_flag = "too_dark"
            quality_reason = f"Çok karanlık / cep içi kazara çekim (parlaklık: {luma:.0f}/255)"
        elif luma > 246.0 and luma_std < 10.0:
            quality_flag = "overexposed"
            quality_reason = f"Aşırı parlak / boş beyaz kare (parlaklık: {luma:.0f}/255)"
        elif luma_std < 5.5:
            quality_flag = "flat_blank"
            quality_reason = "Tek renk / detaysız hatalı kare"
        elif sharp < 9.0:
            quality_flag = "blurry"
            quality_reason = f"Aşırı bulanık / odak dışı çekim (netlik skoru: {sharp:.1f})"

    return {
        "is_screenshot": is_screenshot,
        "quality_flag": quality_flag,
        "quality_reason": quality_reason,
    }


# =============================================================================
# BENZER VİDEO PARMAK İZİ (3 KARE dHash + SÜRE + ÇÖZÜNÜRLÜK)
# =============================================================================

def probe_video_info(file_path: Path):
    """ffprobe ile videonun süre, çözünürlük ve bitrate bilgisini okur."""
    if not shutil.which("ffprobe"):
        return None
    rc, out, _ = run_cmd_org(
        [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(file_path),
        ],
        timeout=12,
    )
    if rc != 0 or not out:
        return None
    try:
        data = json.loads(out.decode("utf-8", errors="ignore"))
        fmt = data.get("format", {})
        dur = float(fmt.get("duration") or 0.0)
        br = int(fmt.get("bit_rate") or 0)
        w = h = 0
        for st in data.get("streams", []):
            if st.get("codec_type") == "video":
                w = int(st.get("width") or 0)
                h = int(st.get("height") or 0)
                if not dur and st.get("duration"):
                    dur = float(st.get("duration") or 0.0)
                break
        return {"duration": round(dur, 2), "w": w, "h": h, "bitrate": br}
    except Exception:
        return None


def compute_video_fingerprint(file_path: Path):
    """
    Bir videonun %15, %50 ve %85 noktalarından 16x16 RGB kare çıkarıp
    3 adet 128-bit dHash + renk imzası ile süre/çözünürlük bilgisini döndürür.
    """
    if not file_path.exists() or not shutil.which("ffmpeg"):
        return None
    info = probe_video_info(file_path)
    if not info or info["duration"] <= 0.05:
        return None

    dur = info["duration"]
    if dur < 1.5:
        stamps = [max(0.0, dur * 0.25)]
    else:
        stamps = [dur * 0.15, dur * 0.50, dur * 0.85]

    frames = []
    for ts in stamps:
        rc, out, _ = run_cmd_org(
            [
                "ffmpeg", "-v", "error", "-ss", f"{ts:.2f}", "-i", str(file_path),
                "-frames:v", "1", "-vf", "scale=16:16", "-pix_fmt", "rgb24",
                "-f", "rawvideo", "-",
            ],
            timeout=15,
        )
        if rc == 0 and len(out) >= 768:
            fp = _rgb16_to_fingerprint(out[:768], info["w"], info["h"])
            if fp:
                frames.append(fp)

    if not frames:
        return None

    return {
        "duration": dur,
        "w": info["w"],
        "h": info["h"],
        "bitrate": info["bitrate"],
        "frames": frames,
    }


def _video_fingerprint_distance(v1: dict, v2: dict):
    """İki video parmak izini karşılaştırır; benzerse (avg_hamming, avg_color, dur_diff) döndürür."""
    d1, d2 = v1["duration"], v2["duration"]
    dur_diff = abs(d1 - d2)
    max_dur_tol = max(2.0, 0.05 * max(d1, d2))
    if dur_diff > max_dur_tol:
        return 999, 999.0, dur_diff

    f1, f2 = v1["frames"], v2["frames"]
    k = min(len(f1), len(f2))
    if k == 0:
        return 999, 999.0, dur_diff

    tot_h = 0
    tot_c = 0.0
    for i in range(k):
        dh, cd, _ = _fingerprint_distance(f1[i], f2[i])
        tot_h += dh
        tot_c += cd
    return tot_h / k, tot_c / k, dur_diff


# =============================================================================
# LIVE PHOTO (HEIC/JPG + MOV) & RAW + JPG ÇİFT TESPİTİ
# =============================================================================

def detect_media_pairs(items: list, vfp_by_id: dict):
    """
    Aynı klasörde aynı dosya gövdesine sahip Live Photo (.heic/.jpg + kısa .mov)
    ve RAW + JPG (.arw/.cr2/.dng/.nef + .jpg) çiftlerini tespit eder.
    """
    by_dir_stem = defaultdict(list)
    for it in items:
        if it["kind"] not in ("image", "video"):
            continue
        p = Path(it["path"])
        key = (str(p.parent), p.stem.lower())
        by_dir_stem[key].append(it)

    live_pairs = []  # [{"photo_id", "video_id", "stem"}]
    raw_pairs = []   # [{"raw_id", "jpg_id", "stem"}]
    pair_link = {}   # fid -> partner_fid
    raw_pair_ids = set()

    for (_, stem), grp in by_dir_stem.items():
        if len(grp) < 2:
            continue
        imgs = [x for x in grp if x["kind"] == "image"]
        vids = [x for x in grp if x["kind"] == "video"]

        # 1) RAW + JPG çifti
        raws = [x for x in imgs if (x.get("ext") or "").lower() in RAW_CAMERA_EXTS]
        jpgs = [x for x in imgs if (x.get("ext") or "").lower() in (".jpg", ".jpeg")]
        if raws and jpgs:
            r_it, j_it = raws[0], jpgs[0]
            raw_pairs.append({
                "raw_id": r_it["id"],
                "raw_name": r_it["name"],
                "jpg_id": j_it["id"],
                "jpg_name": j_it["name"],
                "stem": stem,
            })
            pair_link[r_it["id"]] = j_it["id"]
            pair_link[j_it["id"]] = r_it["id"]
            raw_pair_ids.add((r_it["id"], j_it["id"]))
            raw_pair_ids.add((j_it["id"], r_it["id"]))

        # 2) Live Photo (HEIC/JPG + kısa MOV/MP4 <= 6 sn veya < 15 MB)
        if imgs and vids:
            ph = [x for x in imgs if (x.get("ext") or "").lower() in (".heic", ".heif", ".jpg", ".jpeg")]
            vd = [x for x in vids if (x.get("ext") or "").lower() in (".mov", ".mp4")]
            if ph and vd:
                v_it = vd[0]
                vinfo = vfp_by_id.get(v_it["id"])
                dur = vinfo["duration"] if vinfo else 0.0
                is_short = (0 < dur <= 6.5) or (dur == 0 and v_it.get("size", 0) <= 15 * 1024 * 1024)
                if is_short:
                    p_it = ph[0]
                    live_pairs.append({
                        "photo_id": p_it["id"],
                        "photo_name": p_it["name"],
                        "video_id": v_it["id"],
                        "video_name": v_it["name"],
                        "stem": stem,
                    })
                    pair_link[v_it["id"]] = p_it["id"]
                    if p_it["id"] not in pair_link:
                        pair_link[p_it["id"]] = v_it["id"]

    return {
        "live_pairs": live_pairs,
        "raw_pairs": raw_pairs,
        "pair_link": pair_link,
        "raw_pair_ids": raw_pair_ids,
    }


def _fingerprint_distance(fp1: dict, fp2: dict):
    """İki parmak izi arasındaki (hamming_128, color_diff, aspect_diff) değerlerini döndürür."""
    dh = (fp1["h"] ^ fp2["h"]).bit_count() + (fp1["v"] ^ fp2["v"]).bit_count()
    c1, c2 = fp1["c"], fp2["c"]
    color_diff = sum(abs(c1[i] - c2[i]) for i in range(12)) / 12.0
    ar1, ar2 = fp1.get("ar", 0.0), fp2.get("ar", 0.0)
    if ar1 > 0 and ar2 > 0:
        ar_diff = abs(ar1 - ar2) / max(ar1, ar2)
    else:
        ar_diff = 0.0
    return dh, color_diff, ar_diff


# =============================================================================
# KALİTE PUANLAMA (EN İYİ ASIL DOSYAYI OTOMATİK SEÇME)
# =============================================================================

def _filename_copy_penalty(name: str) -> int:
    low = name.lower()
    pen = 0
    if re.search(r"\(\d+\)|\bcopy\b|\bkopya\b|_copy|-copy|\bdup\b", low):
        pen += 30
    if "-wa" in low or "whatsapp" in low:
        pen += 20
    if name.startswith("."):
        pen += 25
    return pen


def score_keeper_quality(item: dict, meta: dict, fp: dict = None) -> tuple:
    """
    Aynı veya benzer gruptaki dosyalardan HANGİSİNİN korunması (Asıl) gerektiğini puanlar.
    Daha yüksek tuple = daha kaliteli / daha orijinal dosya.
    """
    issues = item.get("issues", [])
    not_corrupt = 0 if item.get("is_corrupt") else 1
    not_trash = 0 if "trash_or_recovered" in issues else 1
    not_hidden = 0 if item.get("is_hidden") else 1

    w = (fp.get("w") if fp else 0) or meta.get("width", 0) or 0
    h = (fp.get("h_px") if fp else 0) or meta.get("height", 0) or 0
    pixels = w * h

    has_exif = 1 if meta.get("date_source") in ("exif", "video_meta") else 0
    has_gps = 1 if meta.get("gps") else 0

    ext = (item.get("ext") or "").lower()
    fmt_rank = 3 if ext in CONVERT_IMG_EXTS else (2 if ext in (".png", ".jpg", ".jpeg") else 1)

    # Seri çekim (burst) fotoğraflarında en net (yüksek Laplacian) kareyi öne al!
    sharp_bucket = round((fp.get("sharp", 0.0) if fp else 0.0), 1)
    size = item.get("size", 0)
    clean_name = -_filename_copy_penalty(item.get("name", ""))
    short_path = -len(item.get("path", ""))

    # Çözünürlüğü 0.2MP basamaklarla yuvarla ki aynı kameranın seri çekimlerinde netlik skoru belirleyici olsun
    mp_bucket = pixels // 200000

    return (
        not_corrupt,
        not_trash,
        not_hidden,
        mp_bucket,
        has_exif,
        has_gps,
        fmt_rank,
        sharp_bucket,
        pixels,
        size,
        clean_name,
        short_path,
    )


def score_video_keeper_quality(item: dict, vfp: dict = None) -> tuple:
    """Benzer video grubunda en yüksek kaliteli orijinal videoyu seçer."""
    issues = item.get("issues", [])
    not_corrupt = 0 if item.get("is_corrupt") else 1
    not_trash = 0 if "trash_or_recovered" in issues else 1
    pixels = (vfp.get("w", 0) * vfp.get("h", 0)) if vfp else 0
    bitrate = vfp.get("bitrate", 0) if vfp else 0
    size = item.get("size", 0)
    clean_name = -_filename_copy_penalty(item.get("name", ""))
    return (not_corrupt, not_trash, pixels, bitrate, size, clean_name)


# =============================================================================
# DOSYA HASH'LEME & TEKRARLAYAN KLASÖR TESPİTİ
# =============================================================================

def _partial_hash(path: Path, size: int) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            h.update(f.read(16384))
            if size > 32768:
                f.seek(size - 16384)
                h.update(f.read(16384))
        return h.hexdigest()
    except OSError:
        return ""


def _full_sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(262144)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def detect_duplicate_folders(items: list, file_hashes: dict, empty_dirs: list = None):
    """
    İçeriği birebir aynı olan veya tamamen başka bir klasörün kopyası (alt kümesi) olan
    klasörleri otomatik tespit eder.
    """
    dir_files = defaultdict(list)
    for it in items:
        fid = it["id"]
        fhash = file_hashes.get(fid)
        if not fhash:
            continue
        parent = str(Path(it["path"]).parent)
        dir_files[parent].append((fhash, it.get("size", 0), fid))

    # Yalnızca en az 2 geçerli dosya içeren klasörleri karşılaştır
    sig_groups = defaultdict(list)
    dir_hash_sets = {}
    dir_sizes = {}
    for dpath, flist in dir_files.items():
        if len(flist) < 2:
            continue
        counter = Counter(x[0] for x in flist)
        sig = tuple(sorted(counter.items()))
        sig_groups[sig].append(dpath)
        dir_hash_sets[dpath] = set(counter.keys())
        dir_sizes[dpath] = sum(x[1] for x in flist)

    duplicate_folders = []
    seen_dup_dirs = set()

    # 1) Birebir aynı klasörler
    for sig, dlist in sig_groups.items():
        if len(dlist) < 2:
            continue
        # En kısa / temiz yolu asıl klasör seç
        dlist_sorted = sorted(dlist, key=lambda d: (_filename_copy_penalty(Path(d).name), len(d), d))
        keeper_dir = dlist_sorted[0]
        for dup_dir in dlist_sorted[1:]:
            seen_dup_dirs.add(dup_dir)
            duplicate_folders.append({
                "type": "exact_folder",
                "folder": dup_dir,
                "folder_name": Path(dup_dir).name,
                "keeper_folder": keeper_dir,
                "keeper_name": Path(keeper_dir).name,
                "file_count": len(dir_files[dup_dir]),
                "size": dir_sizes[dup_dir],
                "reason": "Tüm dosyaları diğer klasörle birebir aynı (kopya klasör).",
            })

    # 2) Alt küme (tamamen başka klasörde mevcut) klasörler
    dirs_by_count = sorted(dir_hash_sets.keys(), key=lambda d: len(dir_hash_sets[d]), reverse=True)
    for i, d_sub in enumerate(dirs_by_count):
        if d_sub in seen_dup_dirs:
            continue
        s_sub = dir_hash_sets[d_sub]
        for d_sup in dirs_by_count[:i]:
            if d_sup in seen_dup_dirs:
                continue
            if len(dir_hash_sets[d_sup]) <= len(s_sub):
                continue
            if s_sub.issubset(dir_hash_sets[d_sup]):
                seen_dup_dirs.add(d_sub)
                duplicate_folders.append({
                    "type": "subset_folder",
                    "folder": d_sub,
                    "folder_name": Path(d_sub).name,
                    "keeper_folder": d_sup,
                    "keeper_name": Path(d_sup).name,
                    "file_count": len(dir_files[d_sub]),
                    "size": dir_sizes[d_sub],
                    "reason": "İçindeki tüm dosyalar zaten hedef klasörde eksiksiz mevcut.",
                })
                break

    duplicate_folders.sort(key=lambda x: x["size"], reverse=True)
    return duplicate_folders, list(empty_dirs or [])


# =============================================================================
# TATİL / ETKİNLİK OTOMATİK KÜMELEME MOTORU
# =============================================================================

def _extract_meaningful_folder_hint(file_path: Path, scanned_roots: list = None):
    """Dosyanın üst klasörlerinden anlamlı bir tatil/etkinlik ismi çıkarır."""
    roots_resolved = set()
    for r in (scanned_roots or []):
        try:
            roots_resolved.add(str(Path(r).resolve()))
        except OSError:
            roots_resolved.add(str(r))

    for parent in [file_path.parent, file_path.parent.parent]:
        name = parent.name.strip()
        if not name or len(name) < 3:
            continue
        low = name.lower()
        low_ascii = sanitize_folder_name(name).lower().replace("_", " ").strip()
        if low in GENERIC_FOLDER_NAMES or low_ascii in GENERIC_FOLDER_NAMES:
            continue
        # Taranan kök klasörün kendisi ise, açık tatil/etkinlik kelimesi taşımıyorsa etiket yapma
        try:
            p_res = str(parent.resolve())
        except OSError:
            p_res = str(parent)
        if p_res in roots_resolved and _hint_category(name) is None:
            continue
        # Sadece yıl (2024) veya yıl-ay (2024-07, 07_Temmuz) veya DCIM-benzeri ise atla
        if re.fullmatch(r"(19|20)\d{2}([\-_.\s]?(0?\d|1[0-2]))?", low_ascii):
            continue
        if re.fullmatch(r"\d{2,4}[a-z]{3,6}", low_ascii):
            continue
        if re.fullmatch(r"(0?\d|1[0-2])[\s_]+(ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik)", low_ascii):
            continue
        if len(name) <= 2 or name.startswith("."):
            continue
        # Sürücü kökü / kullanıcı adı atla
        if str(parent) in (str(Path.home()), str(Path.home() / "Desktop"), "/Volumes", "/"):
            continue
        return name
    return ""


def _hint_category(hint: str):
    if not hint:
        return None
    words = set(re.findall(r"[a-zA-ZçğıöşüÇĞİÖŞÜ]+", hint.lower()))
    words_ascii = set(re.findall(r"[a-z]+", sanitize_folder_name(hint).lower()))
    all_w = words | words_ascii
    if all_w & VACATION_KEYWORDS:
        return "vacation"
    if all_w & EVENT_KEYWORDS:
        return "event"
    return None


def _compute_home_gps(gps_points: list):
    """Kullanıcının en sık fotoğraf çektiği 'ev/şehir' merkezini tahmin eder."""
    if len(gps_points) < 10:
        return None
    buckets = Counter((round(lat, 1), round(lon, 1)) for lat, lon in gps_points)
    top_bucket, top_cnt = buckets.most_common(1)[0]
    if top_cnt >= max(5, len(gps_points) * 0.25):
        return top_bucket
    return None


def _median_gps(points: list):
    if not points:
        return None
    lats = sorted(p[0] for p in points)
    lons = sorted(p[1] for p in points)
    mid = len(lats) // 2
    return (lats[mid], lons[mid])


def cluster_vacations_and_events(kept_items: list, meta_by_id: dict, scanned_roots: list = None):
    """
    Tutulacak dosyaları Yıl -> Ay ve aynı Tatil / Etkinlik klasörlerine otomatik kategoriler.
    Fotoğraflar, videolar ve aynı etkinliğe ait diğer dosyalar AYNI klasörde toplanır!
    """
    # Önce hangi klasör isimlerinin 45 günden uzun döneme yayıldığını tespit et (genel arşiv klasörü -> etkinlik etiketi değil!)
    hint_timestamps = defaultdict(list)
    raw_hints = {}
    for it in kept_items:
        h = _extract_meaningful_folder_hint(Path(it["path"]), scanned_roots)
        raw_hints[it["id"]] = h
        ts = meta_by_id.get(it["id"], {}).get("timestamp", 0)
        if h and ts > 0:
            hint_timestamps[sanitize_folder_name(h).lower()].append(ts)

    broad_non_event_hints = set()
    for hk, ts_list in hint_timestamps.items():
        if len(ts_list) >= 2 and (max(ts_list) - min(ts_list)) > 45 * 86400:
            broad_non_event_hints.add(hk)

    # Medya (resim + video) ile diğer dosyaları ayırıp önce medya zaman çizelgesinden tatil/etkinlik bul
    dated_media = []
    dated_other = []
    undated = []

    all_gps = []
    for it in kept_items:
        m = meta_by_id.get(it["id"], {})
        ts = m.get("timestamp", 0)
        if m.get("gps"):
            all_gps.append(m["gps"])
        hint = raw_hints.get(it["id"], "")
        if hint and sanitize_folder_name(hint).lower() in broad_non_event_hints:
            hint = ""
        entry = {
            "item": it,
            "ts": ts,
            "gps": m.get("gps"),
            "hint": hint,
            "parent": str(Path(it["path"]).parent),
        }
        if ts <= 0:
            undated.append(entry)
        elif it["kind"] in ("image", "video"):
            dated_media.append(entry)
        else:
            dated_other.append(entry)

    home_gps = _compute_home_gps(all_gps)
    dated_media.sort(key=lambda e: e["ts"])

    # Aşama 1: Mikro oturumlara böl (<= 6 saat aralık & GPS çelişmiyorsa aynı oturum)
    SESSION_GAP_SEC = 6 * 3600
    sessions = []
    for e in dated_media:
        if not sessions:
            sessions.append([e])
            continue
        prev_sess = sessions[-1]
        last_e = prev_sess[-1]
        gap = e["ts"] - last_e["ts"]

        # GPS uzaklık kontrolü
        gps_far = False
        if e["gps"]:
            sess_gps = [x["gps"] for x in prev_sess if x["gps"]]
            if sess_gps:
                center = _median_gps(sess_gps)
                if haversine_km(center[0], center[1], e["gps"][0], e["gps"][1]) > 40.0:
                    gps_far = True

        # Farklı anlamlı etkinlik klasörleri ise birleştirme
        prev_hints = [x["hint"] for x in prev_sess if x["hint"]]
        hint_conflict = (
            bool(e["hint"])
            and bool(prev_hints)
            and sanitize_folder_name(e["hint"]).lower() != sanitize_folder_name(prev_hints[-1]).lower()
        )

        if gap <= SESSION_GAP_SEC and not gps_far and not hint_conflict:
            prev_sess.append(e)
        else:
            sessions.append([e])

    # Aşama 2: Ardışık gün oturumlarını Tatil / Çok Günlü Gezi olarak birleştir
    TRIP_GAP_SEC = 36 * 3600
    MAX_TRIP_SPAN_SEC = 21 * 86400
    merged_groups = []
    for sess in sessions:
        if not merged_groups:
            merged_groups.append(list(sess))
            continue
        prev = merged_groups[-1]
        gap = sess[0]["ts"] - prev[-1]["ts"]
        span = sess[-1]["ts"] - prev[0]["ts"]

        can_merge = False
        if gap <= TRIP_GAP_SEC and span <= MAX_TRIP_SPAN_SEC:
            prev_gps = [x["gps"] for x in prev if x["gps"]]
            curr_gps = [x["gps"] for x in sess if x["gps"]]
            prev_hints = Counter(x["hint"] for x in prev if x["hint"])
            curr_hints = Counter(x["hint"] for x in sess if x["hint"])
            top_prev_hint = prev_hints.most_common(1)[0][0] if prev_hints else ""
            top_curr_hint = curr_hints.most_common(1)[0][0] if curr_hints else ""

            hint_same = (
                bool(top_prev_hint)
                and bool(top_curr_hint)
                and sanitize_folder_name(top_prev_hint).lower() == sanitize_folder_name(top_curr_hint).lower()
            )
            hint_conflict = (
                bool(top_prev_hint)
                and bool(top_curr_hint)
                and not hint_same
            )

            gps_conflict = False
            gps_same_region = False
            away_from_home = False
            place_is_vac = False
            if prev_gps and curr_gps:
                c1 = _median_gps(prev_gps)
                c2 = _median_gps(curr_gps)
                dist = haversine_km(c1[0], c1[1], c2[0], c2[1])
                if dist > 150.0:
                    gps_conflict = True
                elif dist <= 85.0:
                    gps_same_region = True
                if home_gps and haversine_km(home_gps[0], home_gps[1], c1[0], c1[1]) > 50.0:
                    away_from_home = True
                pl = lookup_offline_place(c1[0], c1[1])
                if pl and pl[1]:
                    place_is_vac = True

            if not hint_conflict and not gps_conflict:
                if hint_same:
                    can_merge = True
                elif gps_same_region and (away_from_home or place_is_vac or len(prev) + len(sess) >= 3):
                    can_merge = True
                elif (not prev_gps or not curr_gps) and (len(prev) + len(sess) >= 3):
                    # GPS olmasa bile ardışık günlerde yoğun çekim varsa aynı gezi/tatil
                    can_merge = True

        if can_merge:
            prev.extend(sess)
        else:
            merged_groups.append(list(sess))

    # Aşama 3: Her grubu Tatil / Etkinlik / Aylık Genel olarak sınıflandır
    clusters = []
    file_assignment = {}  # file_id -> {"year": str, "month_folder": str, "cluster_id": str|None, "rel_dir": str}
    used_folder_names_per_month = defaultdict(Counter)

    # Önce gerçek tatil/etkinlik kümelerini belirle
    event_ranges = []  # (start_ts, end_ts, parent_set, cluster_dict)

    for grp in merged_groups:
        ts_start = grp[0]["ts"]
        ts_end = grp[-1]["ts"]
        dt_start = datetime.fromtimestamp(ts_start)
        dt_end = datetime.fromtimestamp(ts_end)
        distinct_days = len({datetime.fromtimestamp(x["ts"]).date() for x in grp})
        count = len(grp)

        hints = Counter(x["hint"] for x in grp if x["hint"])
        top_hint = hints.most_common(1)[0][0] if hints else ""
        hint_cat = _hint_category(top_hint)

        gps_pts = [x["gps"] for x in grp if x["gps"]]
        center_gps = _median_gps(gps_pts) if gps_pts else None
        place_info = lookup_offline_place(center_gps[0], center_gps[1]) if center_gps else None
        place_name = place_info[0] if place_info else ""
        place_is_vac = place_info[1] if place_info else False

        away_from_home = False
        if center_gps and home_gps:
            away_from_home = haversine_km(home_gps[0], home_gps[1], center_gps[0], center_gps[1]) > 50.0

        # Sınıflandırma kararı
        cluster_kind = None  # "vacation" | "event" | None
        if hint_cat == "vacation" and count >= 2:
            cluster_kind = "vacation"
        elif hint_cat == "event" and count >= 2:
            cluster_kind = "event"
        elif distinct_days >= 2 and (count >= 4 or away_from_home or place_is_vac):
            cluster_kind = "vacation"
        elif distinct_days == 1 and (count >= 4 or (bool(top_hint) and count >= 2) or (away_from_home and count >= 3)):
            cluster_kind = "vacation" if (away_from_home and place_is_vac) else "event"
        elif bool(top_hint) and count >= 2:
            cluster_kind = "event"

        year_str = str(dt_start.year)
        month_folder = MONTH_NAMES_TR[dt_start.month]

        if not cluster_kind:
            # Tekil günlük dosyalar -> doğrudan YYYY/MM_Ay/ klasörüne!
            for x in grp:
                dt_x = datetime.fromtimestamp(x["ts"])
                y_s = str(dt_x.year)
                m_f = MONTH_NAMES_TR[dt_x.month]
                file_assignment[x["item"]["id"]] = {
                    "year": y_s,
                    "month_folder": m_f,
                    "cluster_id": None,
                    "cluster_name": "",
                    "cluster_kind": "monthly",
                    "rel_dir": f"{y_s}/{m_f}",
                }
            continue

        # Klasör adı oluştur
        m1_short = MONTH_SHORT_TR[dt_start.month]
        m2_short = MONTH_SHORT_TR[dt_end.month]
        if dt_start.date() == dt_end.date():
            date_prefix = f"{dt_start.day:02d}_{m1_short}"
        elif dt_start.month == dt_end.month and dt_start.year == dt_end.year:
            date_prefix = f"{dt_start.day:02d}-{dt_end.day:02d}_{m1_short}"
        else:
            date_prefix = f"{dt_start.day:02d}_{m1_short}-{dt_end.day:02d}_{m2_short}"

        if top_hint:
            label = sanitize_folder_name(top_hint, max_len=36)
        elif place_name:
            suffix = "Tatili" if cluster_kind == "vacation" else "Etkinligi"
            label = f"{place_name}_{suffix}"
        else:
            label = "Tatil" if cluster_kind == "vacation" else "Etkinlik"

        base_folder = sanitize_folder_name(f"{date_prefix}_{label}", max_len=60)
        ym_key = f"{year_str}/{month_folder}"
        used_folder_names_per_month[ym_key][base_folder] += 1
        seq = used_folder_names_per_month[ym_key][base_folder]
        folder_name = base_folder if seq == 1 else f"{base_folder}_{seq}"

        cid = f"evt_{len(clusters) + 1:03d}"
        rel_dir = f"{year_str}/{month_folder}/{folder_name}"

        img_cnt = sum(1 for x in grp if x["item"]["kind"] == "image")
        vid_cnt = sum(1 for x in grp if x["item"]["kind"] == "video")

        cluster_obj = {
            "id": cid,
            "kind": cluster_kind,  # vacation | event
            "year": year_str,
            "month_folder": month_folder,
            "folder_name": folder_name,
            "rel_dir": rel_dir,
            "date_start": dt_start.strftime("%Y-%m-%d"),
            "date_end": dt_end.strftime("%Y-%m-%d"),
            "distinct_days": distinct_days,
            "place": place_name,
            "hint": top_hint,
            "gps": list(center_gps) if center_gps else None,
            "image_count": img_cnt,
            "video_count": vid_cnt,
            "other_count": 0,
            "total_count": count,
            "sample_ids": [x["item"]["id"] for x in grp[:6]],
            "item_ids": [x["item"]["id"] for x in grp],
        }
        clusters.append(cluster_obj)
        parent_set = {x["parent"] for x in grp}
        event_ranges.append((ts_start, ts_end, parent_set, cluster_obj))

        for x in grp:
            file_assignment[x["item"]["id"]] = {
                "year": year_str,
                "month_folder": month_folder,
                "cluster_id": cid,
                "cluster_name": folder_name,
                "cluster_kind": cluster_kind,
                "rel_dir": rel_dir,
            }

    # Aşama 4: Diğer dosyaları (belge, arşiv, ses, vb.) aynı klasör veya YYYY/MM_Ay altına yerleştir
    for e in dated_other:
        dt = datetime.fromtimestamp(e["ts"])
        matched_cluster = None
        for ts_s, ts_e, pset, cobj in event_ranges:
            # Aynı klasördeki veya aynı tatil/etkinlik aralığındaki ilişkili dosya
            if e["parent"] in pset and (ts_s - 86400) <= e["ts"] <= (ts_e + 86400):
                matched_cluster = cobj
                break
        if matched_cluster:
            matched_cluster["other_count"] += 1
            matched_cluster["total_count"] += 1
            matched_cluster["item_ids"].append(e["item"]["id"])
            file_assignment[e["item"]["id"]] = {
                "year": matched_cluster["year"],
                "month_folder": matched_cluster["month_folder"],
                "cluster_id": matched_cluster["id"],
                "cluster_name": matched_cluster["folder_name"],
                "cluster_kind": matched_cluster["kind"],
                "rel_dir": matched_cluster["rel_dir"],
            }
        else:
            y_s = str(dt.year)
            m_f = MONTH_NAMES_TR[dt.month]
            file_assignment[e["item"]["id"]] = {
                "year": y_s,
                "month_folder": m_f,
                "cluster_id": None,
                "cluster_name": "",
                "cluster_kind": "monthly",
                "rel_dir": f"{y_s}/{m_f}",
            }

    # Aşama 5: Tarihsiz dosyalar
    for e in undated:
        sub = sanitize_folder_name(e["hint"], max_len=40) if e["hint"] else ""
        rel_dir = f"Tarihsiz_Dosyalar/{sub}" if sub else "Tarihsiz_Dosyalar"
        file_assignment[e["item"]["id"]] = {
            "year": "Tarihsiz_Dosyalar",
            "month_folder": sub or "Genel",
            "cluster_id": None,
            "cluster_name": sub,
            "cluster_kind": "undated",
            "rel_dir": rel_dir,
        }

    return clusters, file_assignment


# =============================================================================
# AKILLI ANALİZ YÖNETİCİSİ (ARKA PLAN PLANLAYICI)
# =============================================================================

class SmartAnalyzer:
    """
    Taranan tüm dosya ve klasörleri analiz eder:
      1. Gerçek tarih (EXIF / video meta / dosya adı / stat) & GPS & çözünürlük çıkarır
      2. Birebir aynı dosyaları (tüm türler) ve tekrarlayan klasörleri bulur
      3. Tüm resimlerin görsel benzerlerini (128-bit dHash + renk) otomatik tespit eder
      4. En kaliteli orijinali otomatik korur, diğerlerini Silinecekler listesine işaretler
      5. Yıl / Ay + Tatil / Etkinlik arşiv planı üretir (resim ve videolar AYNI klasörde!)
      6. Otomatik düzeltilecek sorunlu dosyaları raporlar
    """

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.fp_cache_file = cache_dir / "phash_cache_v3.json"
        self.vfp_cache_file = cache_dir / "vhash_cache_v1.json"
        self.lock = threading.Lock()
        self.running = False
        self.cancel_requested = False
        self.stage = ""
        self.done = 0
        self.total = 0
        self.current_file = ""
        self.sensitivity = "balanced"
        self.plan = None
        self.error = ""
        self._fp_cache = self._load_json_cache(self.fp_cache_file)
        self._vfp_cache = self._load_json_cache(self.vfp_cache_file)

    def _load_json_cache(self, path: Path):
        try:
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    def _save_json_cache(self, path: Path, cache: dict, limit: int = 30000):
        try:
            if len(cache) > limit:
                keys = list(cache.keys())[-(limit - 5000):]
                cache = {k: cache[k] for k in keys}
            path.write_text(json.dumps(cache), encoding="utf-8")
        except Exception:
            pass
        return cache

    def start(self, items: list, empty_dirs: list = None, scanned_roots: list = None, sensitivity: str = "balanced", isolate_corrupt: bool = True):
        if sensitivity not in SIMILARITY_PROFILES:
            sensitivity = "balanced"
        with self.lock:
            if self.running:
                return False, "Akıllı analiz zaten çalışıyor."
            if not items:
                return False, "Önce bir SSD veya klasör tarayın."
            self.running = True
            self.cancel_requested = False
            self.stage = "Başlatılıyor..."
            self.done = 0
            self.total = len(items)
            self.current_file = ""
            self.sensitivity = sensitivity
            self.plan = None
            self.error = ""

        snapshot = [dict(i) for i in items]
        t = threading.Thread(
            target=self._run,
            args=(snapshot, list(empty_dirs or []), list(scanned_roots or []), sensitivity, bool(isolate_corrupt)),
            daemon=True,
        )
        t.start()
        return True, f"{len(snapshot)} dosya için akıllı analiz başlatıldı."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def status(self):
        with self.lock:
            has_plan = self.plan is not None
            summary = self.plan["summary"] if has_plan else None
            return {
                "running": self.running,
                "stage": self.stage,
                "done": self.done,
                "total": self.total,
                "current_file": self.current_file,
                "sensitivity": self.sensitivity,
                "has_plan": has_plan,
                "summary": summary,
                "error": self.error,
            }

    def get_plan(self):
        with self.lock:
            return self.plan

    def _run(self, items: list, empty_dirs: list, scanned_roots: list, sensitivity: str, isolate_corrupt: bool):
        try:
            items_by_id = {it["id"]: it for it in items}
            unrecoverable_ids = set()
            valid_items = []

            for it in items:
                issues = it.get("issues", [])
                is_unrec = (
                    "empty_file" in issues
                    or "zeroed_file" in issues
                    or it.get("size", 0) == 0
                    or it.get("verify_status") == "confirmed_corrupt"
                )
                if isolate_corrupt and is_unrec:
                    unrecoverable_ids.add(it["id"])
                else:
                    valid_items.append(it)

            # 1) METADATA ÇIKARMA (EXIF, Video Meta, Dosya Adı, GPS, Boyut)
            with self.lock:
                self.stage = "1/4 • Tarih (EXIF/Video) ve konum bilgileri okunuyor..."
                self.total = max(1, len(items))
                self.done = 0

            meta_by_id = {}
            for idx, it in enumerate(items):
                if self.cancel_requested:
                    return
                meta_by_id[it["id"]] = extract_file_metadata(it)
                if idx % 20 == 0 or idx == len(items) - 1:
                    with self.lock:
                        self.done = idx + 1
                        self.current_file = it["name"]

            # 2) BİREBİR AYNI DOSYALAR & TEKRARLAYAN KLASÖRLER (SHA-256)
            with self.lock:
                self.stage = "2/4 • Birebir aynı dosyalar ve tekrarlayan klasörler tespit ediliyor..."
                self.total = max(1, len(valid_items))
                self.done = 0

            size_groups = defaultdict(list)
            for it in valid_items:
                if it.get("size", 0) > 0:
                    size_groups[it["size"]].append(it)

            file_hashes = {}
            sha_groups = defaultdict(list)
            # Klasör bazlı karşılaştırma için en az 2 dosyalı klasörlerin veya boyut çakışmalı dosyaların hash'ini al
            parent_counts = Counter(str(Path(it["path"]).parent) for it in valid_items)

            # Önce boyut çakışması olanları tam SHA-256 ile kesinleştir; diğerlerini klasör karşılaştırması için partial hash ile hızlıca işaretle
            checked = 0
            for sz, grp in size_groups.items():
                if self.cancel_requested:
                    return
                if len(grp) == 1:
                    it = grp[0]
                    if parent_counts[str(Path(it["path"]).parent)] >= 2:
                        ph = _partial_hash(Path(it["path"]), sz)
                        if ph:
                            file_hashes[it["id"]] = f"p:{sz}:{ph}"
                    checked += 1
                    continue

                # Boyut çakışması -> önce partial hash, sonra tam SHA-256
                part_map = defaultdict(list)
                for it in grp:
                    ph = _partial_hash(Path(it["path"]), sz)
                    if ph:
                        part_map[ph].append(it)
                        file_hashes[it["id"]] = f"p:{sz}:{ph}"
                    checked += 1

                for ph, pgrp in part_map.items():
                    if len(pgrp) < 2:
                        continue
                    for it in pgrp:
                        if self.cancel_requested:
                            return
                        full_h = _full_sha256(Path(it["path"]))
                        if full_h:
                            file_hashes[it["id"]] = full_h
                            sha_groups[full_h].append(it)

                with self.lock:
                    self.done = min(self.total, checked)
                    self.current_file = grp[-1]["name"]

            exact_groups = []
            exact_delete_map = {}  # fid -> {group_id, keeper_id, reason, similarity}
            for fhash, grp in sha_groups.items():
                if len(grp) < 2:
                    continue
                grp_sorted = sorted(
                    grp,
                    key=lambda it: score_keeper_quality(it, meta_by_id.get(it["id"], {})),
                    reverse=True,
                )
                keeper = grp_sorted[0]
                gid = f"dup_{len(exact_groups) + 1:03d}"
                dups = grp_sorted[1:]
                for d in dups:
                    exact_delete_map[d["id"]] = {
                        "group_id": gid,
                        "category": "exact_duplicate",
                        "keeper_id": keeper["id"],
                        "keeper_name": keeper["name"],
                        "keeper_path": keeper["path"],
                        "similarity": 100,
                        "reason": f"Birebir aynı dosya (SHA-256 eşleşmesi) — korunan: {keeper['name']}",
                    }
                exact_groups.append({
                    "group_id": gid,
                    "type": "exact",
                    "keeper_id": keeper["id"],
                    "members": [
                        {
                            "id": m["id"],
                            "name": m["name"],
                            "rel_path": m["rel_path"],
                            "path": m["path"],
                            "kind": m["kind"],
                            "ext": m["ext"],
                            "size": m["size"],
                            "width": meta_by_id.get(m["id"], {}).get("width", 0),
                            "height": meta_by_id.get(m["id"], {}).get("height", 0),
                            "is_keeper": m["id"] == keeper["id"],
                            "similarity": 100,
                        }
                        for m in grp_sorted
                    ],
                })

            duplicate_folders, empty_dir_list = detect_duplicate_folders(valid_items, file_hashes, empty_dirs)

            # 3) TÜM RESİMLERİN GÖRSEL BENZERLERİNİ OTOMATİK TESPİT ETME
            remaining_images = [
                it for it in valid_items
                if it["kind"] == "image" and it["id"] not in exact_delete_map
            ]

            with self.lock:
                self.stage = f"3/4 • {len(remaining_images)} fotoğrafın görsel benzerlik parmak izi çıkarılıyor..."
                self.total = max(1, len(remaining_images))
                self.done = 0

            fp_by_id = {}
            tmp_fp_dir = self.cache_dir / "fp_tmp"
            tmp_fp_dir.mkdir(parents=True, exist_ok=True)
            cache_dirty = False

            def _fp_task(it):
                fid = it["id"]
                ckey = f"{it['path']}|{it['size']}|{it['mtime']}"
                cached = self._fp_cache.get(ckey)
                if cached:
                    return fid, cached, False
                m = meta_by_id.get(fid, {})
                fp = compute_image_fingerprint(Path(it["path"]), m.get("width", 0), m.get("height", 0), tmp_fp_dir)
                return fid, fp, True

            max_workers = 6 if (HAS_PIL or IS_MAC) else 4
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {pool.submit(_fp_task, it): it for it in remaining_images}
                completed = 0
                for fut in as_completed(futures):
                    if self.cancel_requested:
                        return
                    it = futures[fut]
                    try:
                        fid, fp, is_new = fut.result()
                        if fp:
                            fp_by_id[fid] = fp
                            if fp.get("w") and not meta_by_id[fid].get("width"):
                                meta_by_id[fid]["width"] = fp["w"]
                                meta_by_id[fid]["height"] = fp["h_px"]
                            if is_new:
                                ckey = f"{it['path']}|{it['size']}|{it['mtime']}"
                                self._fp_cache[ckey] = fp
                                cache_dirty = True
                    except Exception:
                        pass
                    completed += 1
                    if completed % 10 == 0 or completed == len(remaining_images):
                        with self.lock:
                            self.done = completed
                            self.current_file = it["name"]

            if cache_dirty:
                self._fp_cache = self._save_json_cache(self.fp_cache_file, self._fp_cache)

            # 3b) BENZER VİDEO PARMAK İZLERİ (ffprobe + 3 kare dHash)
            remaining_videos = [
                it for it in valid_items
                if it["kind"] == "video" and it["id"] not in exact_delete_map
            ]
            vfp_by_id = {}
            vcache_dirty = False
            if remaining_videos and shutil.which("ffmpeg") and shutil.which("ffprobe"):
                with self.lock:
                    self.stage = f"3/5 • {len(remaining_videos)} video benzerlik & süre analizi yapılıyor..."
                    self.total = max(1, len(remaining_videos))
                    self.done = 0

                def _vfp_task(it):
                    fid = it["id"]
                    ckey = f"{it['path']}|{it['size']}|{it['mtime']}"
                    cached = self._vfp_cache.get(ckey)
                    if cached:
                        return fid, cached, False
                    vfp = compute_video_fingerprint(Path(it["path"]))
                    return fid, vfp, True

                with ThreadPoolExecutor(max_workers=3) as vpool:
                    vfuts = {vpool.submit(_vfp_task, it): it for it in remaining_videos}
                    vcomp = 0
                    for fut in as_completed(vfuts):
                        if self.cancel_requested:
                            return
                        vit = vfuts[fut]
                        try:
                            fid, vfp, is_new = fut.result()
                            if vfp:
                                vfp_by_id[fid] = vfp
                                if is_new:
                                    ckey = f"{vit['path']}|{vit['size']}|{vit['mtime']}"
                                    self._vfp_cache[ckey] = vfp
                                    vcache_dirty = True
                        except Exception:
                            pass
                        vcomp += 1
                        with self.lock:
                            self.done = vcomp
                            self.current_file = vit["name"]

                if vcache_dirty:
                    self._vfp_cache = self._save_json_cache(self.vfp_cache_file, self._vfp_cache, limit=15000)

            # Live Photo ve RAW+JPG çiftlerini tespit et
            pairs_info = detect_media_pairs(valid_items, vfp_by_id)
            raw_pair_ids = pairs_info["raw_pair_ids"]
            # Live Photo videosunun çekim tarihi/GPS'i eksikse eşleştiği fotoğraftan miras al
            for lp in pairs_info["live_pairs"]:
                pm = meta_by_id.get(lp["photo_id"], {})
                vm = meta_by_id.get(lp["video_id"], {})
                if pm.get("timestamp") and vm.get("date_source") not in ("exif", "video_meta"):
                    vm["timestamp"] = pm["timestamp"]
                    vm["date_source"] = pm.get("date_source", "exif")
                if pm.get("gps") and not vm.get("gps"):
                    vm["gps"] = pm["gps"]

            # Görsel benzerlik kümelemesi (çapa/kalite/netlik sıralı — RAW+JPG çiftlerini kopya sanmaz!)
            with self.lock:
                self.stage = "4/5 • Benzer resimler, benzer videolar ve bulanık/hatalı çekimler ayrıştırılıyor..."

            prof = SIMILARITY_PROFILES[sensitivity]
            max_ham = prof["max_hamming"]
            max_col = prof["max_color"]
            max_ar = prof["max_aspect"]
            max_vham = prof["vid_hamming"]

            img_with_fp = [it for it in remaining_images if it["id"] in fp_by_id]
            img_with_fp.sort(
                key=lambda it: score_keeper_quality(it, meta_by_id.get(it["id"], {}), fp_by_id.get(it["id"])),
                reverse=True,
            )

            fp_list = [fp_by_id[it["id"]] for it in img_with_fp]
            n_img = len(img_with_fp)
            assigned = [False] * n_img

            similar_groups = []
            similar_delete_map = {}

            def _record_sim_group(i_anchor, members):
                assigned[i_anchor] = True
                gid = f"sim_{len(similar_groups) + 1:03d}"
                keeper = img_with_fp[i_anchor]
                # Seri çekim (burst) tespiti: tüm üyeler 15 saniye içinde çekilmişse
                ts_vals = [meta_by_id.get(img_with_fp[idx_m]["id"], {}).get("timestamp", 0) for idx_m, _ in members]
                valid_ts = [t for t in ts_vals if t > 0]
                is_burst = len(valid_ts) >= 2 and (max(valid_ts) - min(valid_ts)) <= 15
                grp_members = []
                for idx_m, sim_pct in members:
                    assigned[idx_m] = True
                    mit = img_with_fp[idx_m]
                    mfp = fp_list[idx_m]
                    is_k = idx_m == i_anchor
                    if not is_k:
                        reason_prefix = "Seri çekim (burst) — en net kare korundu" if is_burst else f"%{sim_pct} görsel benzer — daha kaliteli orijinal"
                        similar_delete_map[mit["id"]] = {
                            "group_id": gid,
                            "category": "similar_image",
                            "keeper_id": keeper["id"],
                            "keeper_name": keeper["name"],
                            "keeper_path": keeper["path"],
                            "similarity": sim_pct,
                            "reason": f"{reason_prefix}: {keeper['name']}",
                        }
                    grp_members.append({
                        "id": mit["id"],
                        "name": mit["name"],
                        "rel_path": mit["rel_path"],
                        "path": mit["path"],
                        "kind": mit["kind"],
                        "ext": mit["ext"],
                        "size": mit["size"],
                        "width": mfp.get("w") or meta_by_id.get(mit["id"], {}).get("width", 0),
                        "height": mfp.get("h_px") or meta_by_id.get(mit["id"], {}).get("height", 0),
                        "sharpness": mfp.get("sharp", 0),
                        "is_keeper": is_k,
                        "similarity": sim_pct,
                    })
                similar_groups.append({
                    "group_id": gid,
                    "type": "similar",
                    "is_burst": is_burst,
                    "keeper_id": keeper["id"],
                    "members": grp_members,
                })

            if n_img <= 2500:
                for i in range(n_img):
                    if self.cancel_requested:
                        return
                    if assigned[i]:
                        continue
                    fp_i = fp_list[i]
                    id_i = img_with_fp[i]["id"]
                    members = [(i, 100)]
                    for j in range(i + 1, n_img):
                        if assigned[j]:
                            continue
                        if (id_i, img_with_fp[j]["id"]) in raw_pair_ids:
                            continue
                        dh, cd, ard = _fingerprint_distance(fp_i, fp_list[j])
                        if dh <= max_ham and cd <= max_col and ard <= max_ar:
                            sim_pct = max(50, min(99, round((1.0 - dh / 128.0) * 100)))
                            members.append((j, sim_pct))
                    if len(members) >= 2:
                        _record_sim_group(i, members)
            else:
                buckets = [defaultdict(list) for _ in range(8)]
                for idx_f, fp in enumerate(fp_list):
                    hv = fp["h"]
                    for b in range(8):
                        byte_val = (hv >> (b * 8)) & 0xFF
                        buckets[b][byte_val].append(idx_f)

                for i in range(n_img):
                    if self.cancel_requested:
                        return
                    if assigned[i]:
                        continue
                    fp_i = fp_list[i]
                    id_i = img_with_fp[i]["id"]
                    hv = fp_i["h"]
                    cands = set()
                    for b in range(8):
                        bv = (hv >> (b * 8)) & 0xFF
                        cands.update(buckets[b].get(bv, ()))
                        for bit_k in range(8):
                            cands.update(buckets[b].get(bv ^ (1 << bit_k), ()))
                    members = [(i, 100)]
                    for j in sorted(cands):
                        if j <= i or assigned[j]:
                            continue
                        if (id_i, img_with_fp[j]["id"]) in raw_pair_ids:
                            continue
                        dh, cd, ard = _fingerprint_distance(fp_i, fp_list[j])
                        if dh <= max_ham and cd <= max_col and ard <= max_ar:
                            sim_pct = max(50, min(99, round((1.0 - dh / 128.0) * 100)))
                            members.append((j, sim_pct))
                    if len(members) >= 2:
                        _record_sim_group(i, members)

            # BENZER VİDEO KÜMELEME
            vid_with_fp = [it for it in remaining_videos if it["id"] in vfp_by_id]
            vid_with_fp.sort(key=lambda it: score_video_keeper_quality(it, vfp_by_id.get(it["id"])), reverse=True)
            v_assigned = [False] * len(vid_with_fp)
            similar_video_groups = []
            similar_video_delete_map = {}

            for i in range(len(vid_with_fp)):
                if v_assigned[i]:
                    continue
                vi = vfp_by_id[vid_with_fp[i]["id"]]
                v_members = [(i, 100)]
                for j in range(i + 1, len(vid_with_fp)):
                    if v_assigned[j]:
                        continue
                    vj = vfp_by_id[vid_with_fp[j]["id"]]
                    avg_h, avg_c, _ = _video_fingerprint_distance(vi, vj)
                    if avg_h <= max_vham and avg_c <= max_col:
                        sim_pct = max(55, min(99, round((1.0 - avg_h / 128.0) * 100)))
                        v_members.append((j, sim_pct))
                if len(v_members) >= 2:
                    v_assigned[i] = True
                    gid = f"vsim_{len(similar_video_groups) + 1:03d}"
                    keeper = vid_with_fp[i]
                    gmem = []
                    for idx_m, sim_pct in v_members:
                        v_assigned[idx_m] = True
                        mit = vid_with_fp[idx_m]
                        mvfp = vfp_by_id[mit["id"]]
                        is_k = idx_m == i
                        if not is_k:
                            similar_video_delete_map[mit["id"]] = {
                                "group_id": gid,
                                "category": "similar_video",
                                "keeper_id": keeper["id"],
                                "keeper_name": keeper["name"],
                                "keeper_path": keeper["path"],
                                "similarity": sim_pct,
                                "reason": f"%{sim_pct} benzer video (süre: {mvfp['duration']}sn) — daha yüksek kaliteli asıl: {keeper['name']}",
                            }
                        gmem.append({
                            "id": mit["id"],
                            "name": mit["name"],
                            "rel_path": mit["rel_path"],
                            "path": mit["path"],
                            "kind": "video",
                            "ext": mit["ext"],
                            "size": mit["size"],
                            "width": mvfp.get("w", 0),
                            "height": mvfp.get("h", 0),
                            "duration": mvfp.get("duration", 0),
                            "is_keeper": is_k,
                            "similarity": sim_pct,
                        })
                    similar_video_groups.append({
                        "group_id": gid,
                        "type": "similar_video",
                        "keeper_id": keeper["id"],
                        "members": gmem,
                    })

            # BULANIK / KARANLIK / KAZARA ÇEKİM & EKRAN GÖRÜNTÜSÜ SINIFLANDIRMA
            quality_issue_items = []
            quality_delete_map = {}
            screenshot_ids = []
            for it in remaining_images:
                fid = it["id"]
                if fid in similar_delete_map:
                    continue
                qres = classify_image_quality(it, meta_by_id.get(fid, {}), fp_by_id.get(fid))
                if qres["is_screenshot"]:
                    screenshot_ids.append(fid)
                elif qres["quality_flag"]:
                    fp = fp_by_id.get(fid) or {}
                    quality_issue_items.append({
                        "id": fid,
                        "name": it["name"],
                        "rel_path": it["rel_path"],
                        "path": it["path"],
                        "size": it["size"],
                        "flag": qres["quality_flag"],
                        "reason": qres["quality_reason"],
                        "sharpness": fp.get("sharp", 0),
                        "luma": fp.get("luma", 0),
                    })
                    quality_delete_map[fid] = {
                        "group_id": "quality",
                        "category": "blurry_or_bad",
                        "keeper_id": "",
                        "keeper_name": "",
                        "keeper_path": "",
                        "similarity": 0,
                        "reason": qres["quality_reason"],
                    }

            # 5) YIL / AY VE TATİL / ETKİNLİK ARŞİV PLANI
            with self.lock:
                self.stage = "5/5 • Yıllar, aylar, tatiller, etkinlikler ve medya çiftleri planlanıyor..."
                self.done = self.total

            to_delete_map = {}
            to_delete_map.update(exact_delete_map)
            to_delete_map.update(similar_delete_map)
            to_delete_map.update(similar_video_delete_map)
            to_delete_map.update(quality_delete_map)
            for uid in unrecoverable_ids:
                uit = items_by_id[uid]
                issues = uit.get("issues", [])
                reason = "0 bayt (boş dosya)" if ("empty_file" in issues or uit.get("size", 0) == 0) else (
                    "İçi tamamen sıfırlanmış (0x00 — kurtarılamaz)" if "zeroed_file" in issues else "2. sıkı kontrolde kesin hasarlı"
                )
                to_delete_map[uid] = {
                    "group_id": "corrupt",
                    "category": "corrupt_or_empty",
                    "keeper_id": "",
                    "keeper_name": "",
                    "keeper_path": "",
                    "similarity": 0,
                    "reason": reason,
                }

            kept_items = [it for it in items if it["id"] not in to_delete_map]
            clusters, file_assignment = cluster_vacations_and_events(kept_items, meta_by_id, scanned_roots=scanned_roots)

            # Live Photo ve RAW+JPG çiftlerinin kesinlikle AYNI klasörde kalmasını garantile
            for lp in pairs_info["live_pairs"]:
                pid, vid = lp["photo_id"], lp["video_id"]
                if pid in file_assignment and vid in file_assignment:
                    file_assignment[vid] = dict(file_assignment[pid])
            for rp in pairs_info["raw_pairs"]:
                rid, jid = rp["raw_id"], rp["jpg_id"]
                if rid in file_assignment and jid in file_assignment:
                    file_assignment[jid] = dict(file_assignment[rid])

            # Yıl / Ay ağacı özeti
            tree = defaultdict(lambda: defaultdict(lambda: {
                "month_folder": "",
                "direct_files": 0,
                "direct_images": 0,
                "direct_videos": 0,
                "direct_other": 0,
                "clusters": [],
                "total_files": 0,
                "total_size": 0,
            }))

            clusters_by_id = {c["id"]: c for c in clusters}
            for c in clusters:
                node = tree[c["year"]][c["month_folder"]]
                node["month_folder"] = c["month_folder"]
                node["clusters"].append(c)

            for it in kept_items:
                asg = file_assignment.get(it["id"])
                if not asg:
                    continue
                node = tree[asg["year"]][asg["month_folder"]]
                node["month_folder"] = asg["month_folder"]
                node["total_files"] += 1
                node["total_size"] += it.get("size", 0)
                if not asg["cluster_id"]:
                    node["direct_files"] += 1
                    if it["kind"] == "image":
                        node["direct_images"] += 1
                    elif it["kind"] == "video":
                        node["direct_videos"] += 1
                    else:
                        node["direct_other"] += 1

            # Otomatik düzeltilecek sorunlu dosyalar listesi
            auto_fix_candidates = []
            for it in kept_items:
                issues = it.get("issues", [])
                actions = []
                if any(x in issues for x in ("hidden_dot", "hidden_flag", "finder_info_corrupt", "locked", "quarantine", "permission_denied", "not_writable")):
                    actions.append("Erişim/Gizli/Kilit düzelt")
                if "extension_missing" in issues or "extension_mismatch" in issues:
                    actions.append(f"Uzantı düzelt ({it['ext']})")
                if any(x in issues for x in ("codec_incompatible", "format_needs_convert", "corrupt_header", "corrupt_video", "corrupt_image")):
                    target_fmt = "MP4" if it["kind"] == "video" else "JPG"
                    actions.append(f"Onar & Evrensel {target_fmt} yap")
                if actions:
                    auto_fix_candidates.append({
                        "id": it["id"],
                        "name": it["name"],
                        "rel_path": it["rel_path"],
                        "kind": it["kind"],
                        "ext": it["ext"],
                        "size": it["size"],
                        "issues": issues,
                        "planned_actions": actions,
                        "target_dir": file_assignment.get(it["id"], {}).get("rel_dir", ""),
                    })

            # Sıralı yıl ağacı
            years_list = []
            for y in sorted(tree.keys(), key=lambda x: ("0" if x == "Tarihsiz_Dosyalar" else "1" + x), reverse=True):
                months_arr = []
                for mf in sorted(tree[y].keys()):
                    mdata = tree[y][mf]
                    months_arr.append({
                        "month_folder": mf,
                        "direct_files": mdata["direct_files"],
                        "direct_images": mdata["direct_images"],
                        "direct_videos": mdata["direct_videos"],
                        "direct_other": mdata["direct_other"],
                        "total_files": mdata["total_files"],
                        "total_size": mdata["total_size"],
                        "clusters": mdata["clusters"],
                    })
                years_list.append({
                    "year": y,
                    "total_files": sum(m["total_files"] for m in months_arr),
                    "total_size": sum(m["total_size"] for m in months_arr),
                    "months": months_arr,
                })

            reclaimable_bytes = sum(items_by_id[fid].get("size", 0) for fid in to_delete_map)

            summary = {
                "total_analyzed": len(items),
                "kept_count": len(kept_items),
                "delete_total": len(to_delete_map),
                "exact_dup_count": len(exact_delete_map),
                "exact_group_count": len(exact_groups),
                "similar_img_count": len(similar_delete_map),
                "similar_group_count": len(similar_groups),
                "similar_vid_count": len(similar_video_delete_map),
                "similar_vid_group_count": len(similar_video_groups),
                "blurry_bad_count": len(quality_delete_map),
                "screenshot_count": len(screenshot_ids),
                "live_pair_count": len(pairs_info["live_pairs"]),
                "raw_pair_count": len(pairs_info["raw_pairs"]),
                "corrupt_delete_count": len(unrecoverable_ids),
                "dup_folder_count": len(duplicate_folders),
                "empty_dir_count": len(empty_dir_list),
                "vacation_count": sum(1 for c in clusters if c["kind"] == "vacation"),
                "event_count": sum(1 for c in clusters if c["kind"] == "event"),
                "year_count": len([y for y in years_list if y["year"] != "Tarihsiz_Dosyalar"]),
                "autofix_count": len(auto_fix_candidates),
                "reclaimable_bytes": reclaimable_bytes,
                "sensitivity": sensitivity,
            }

            plan = {
                "summary": summary,
                "years": years_list,
                "clusters": clusters,
                "exact_groups": exact_groups,
                "similar_groups": similar_groups,
                "similar_video_groups": similar_video_groups,
                "quality_issues": quality_issue_items,
                "screenshot_ids": screenshot_ids,
                "live_pairs": pairs_info["live_pairs"],
                "raw_pairs": pairs_info["raw_pairs"],
                "pair_link": pairs_info["pair_link"],
                "duplicate_folders": duplicate_folders,
                "empty_dirs": empty_dir_list[:100],
                "auto_fix_candidates": auto_fix_candidates,
                "to_delete_map": to_delete_map,
                "file_assignment": file_assignment,
                "meta_by_id": meta_by_id,
                "items_snapshot": items_by_id,
                "created_at": int(time.time()),
            }

            with self.lock:
                self.plan = plan
                self.stage = "Analiz tamamlandı!"
        except Exception as e:
            with self.lock:
                self.error = str(e)
                self.stage = f"Hata: {e}"
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""


# =============================================================================
# ARŞİVLEME, OTOMATİK DÜZELTME VE SİLİNECEKLER KLASÖRÜ YÜRÜTÜCÜSÜ
# =============================================================================

def _unique_path(dest_dir: Path, filename: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    c = 1
    while candidate.exists():
        candidate = dest_dir / f"{stem}_{c}{suffix}"
        c += 1
    return candidate


def _fix_file_permissions_inplace(p: Path):
    """Dosyanın gizli/kilitli/karantina/FinderInfo bayraklarını temizler ve yazılabilir yapar."""
    if not p.exists():
        return
    if IS_MAC:
        run_cmd_org(["chflags", "nohidden,nouchg", str(p)], timeout=5)
        run_cmd_org(["xattr", "-d", "com.apple.FinderInfo", str(p)], timeout=5)
        run_cmd_org(["xattr", "-d", "com.apple.quarantine", str(p)], timeout=5)
        try:
            os.chmod(p, os.stat(p).st_mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            pass
    else:
        try:
            os.chmod(p, os.stat(p).st_mode | stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass


def _repair_media_into_dir(src: Path, kind: str, target_dir: Path, clean_stem: str, use_videotoolbox: bool):
    """
    Sorunlu/uyumsuz fotoğraf veya videoyu DOĞRUDAN hedef Yıl/Ay/Etkinlik klasörüne
    (resim ve video AYNI klasörde olacak şekilde!) evrensel JPG veya MP4 olarak onarır/dönüştürür.
    Başarılıysa (Path, True), değilse (None, False) döndürür.
    """
    has_sips = shutil.which("sips") is not None
    has_ffmpeg = shutil.which("ffmpeg") is not None

    if kind == "image":
        out_file = _unique_path(target_dir, f"{clean_stem}.jpg")
        ok = False
        if has_sips:
            rc, _, _ = run_cmd_org(
                ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "92", str(src), "--out", str(out_file)],
                timeout=30,
            )
            if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                ok = True
        if not ok and HAS_PIL:
            try:
                with _PILImage.open(src) as im:
                    im = _PILImageOps.exif_transpose(im).convert("RGB")
                    im.save(out_file, format="JPEG", quality=92)
                if out_file.exists() and out_file.stat().st_size > 0:
                    ok = True
            except Exception:
                pass
        if not ok and has_ffmpeg:
            rc, _, _ = run_cmd_org(
                ["ffmpeg", "-y", "-err_detect", "ignore_err", "-i", str(src), "-q:v", "2", str(out_file)],
                timeout=30,
            )
            if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                ok = True
        if not ok and out_file.exists():
            try:
                out_file.unlink()
            except OSError:
                pass
        return (out_file, True) if ok else (None, False)

    if kind == "video" and has_ffmpeg:
        out_file = _unique_path(target_dir, f"{clean_stem}.mp4")
        repair_in = ["-err_detect", "ignore_err", "-fflags", "+genpts+igndts+discardcorrupt"]
        ok = False
        if use_videotoolbox:
            rc, _, _ = run_cmd_org(
                [
                    "ffmpeg", "-y", *repair_in, "-i", str(src),
                    "-c:v", "h264_videotoolbox", "-q:v", "65", "-pix_fmt", "yuv420p", "-tag:v", "avc1",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
                    str(out_file),
                ],
                timeout=600,
            )
            if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                ok = True
        if not ok:
            rc, _, _ = run_cmd_org(
                [
                    "ffmpeg", "-y", *repair_in, "-i", str(src),
                    "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p", "-tag:v", "avc1",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
                    str(out_file),
                ],
                timeout=600,
            )
            if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                ok = True
        if not ok and out_file.exists():
            try:
                out_file.unlink()
            except OSError:
                pass
        return (out_file, True) if ok else (None, False)

    return None, False


class ArchiveExecutor:
    """
    Onaylanan Akıllı Analiz planını uygular:
      - Yıllara, aylara ve Tatil / Etkinlik klasörlerine arşivler (video ve resimler AYNI klasörde!)
      - 'Silinecekler' klasörü oluşturup birebir aynı, benzer resim ve bozuk/boş dosyaları oraya ayırır
      - Otomatik düzeltme seçeneği aktifse izin/gizli/uzantı/medya/tarih sorunlarını otomatik düzeltir
      - Taşıma (move) modunda geri alma (Undo) manifesti kaydeder
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.cancel_requested = False
        self.total = 0
        self.done = 0
        self.archived = 0
        self.moved_to_delete = 0
        self.auto_fixed = 0
        self.verified_sha256 = 0
        self.skipped_resumed = 0
        self.failed = 0
        self.current_file = ""
        self.dest_dir = ""
        self.silinecekler_dir = ""
        self.mode = "copy"
        self.messages = []
        self.can_undo = False
        self.last_undo_manifest = ""

    @staticmethod
    def inspect_checkpoint(dest_dir_str: str):
        """Hedef klasörde yarım kalmış bir checkpoint olup olmadığını kontrol eder."""
        if not dest_dir_str:
            return {"exists": False}
        cp_path = Path(dest_dir_str).expanduser() / ".ssd_fixer_checkpoint.json"
        if not cp_path.exists():
            return {"exists": False}
        try:
            data = json.loads(cp_path.read_text(encoding="utf-8"))
            completed = data.get("completed", {})
            return {
                "exists": True,
                "completed_count": len(completed),
                "total": data.get("total", 0),
                "mode": data.get("mode", "copy"),
                "updated_at": data.get("updated_at", 0),
                "path": str(cp_path),
            }
        except Exception:
            return {"exists": False}

    def start(self, plan: dict, options: dict):
        with self.lock:
            if self.running:
                return False, "Arşivleme işlemi zaten devam ediyor."
            if not plan:
                return False, "Önce 'Akıllı Analiz Et' işlemini çalıştırın."

            dest_str = (options.get("dest_dir") or "").strip()
            if not dest_str:
                dest_root = Path.home() / "Desktop" / "SSD_Arsiv"
            else:
                dest_root = Path(dest_str).expanduser()

            mode = options.get("mode", "copy")
            if mode not in ("copy", "move"):
                mode = "copy"

            self.running = True
            self.cancel_requested = False
            self.total = len(plan["items_snapshot"])
            self.done = 0
            self.archived = 0
            self.moved_to_delete = 0
            self.auto_fixed = 0
            self.verified_sha256 = 0
            self.skipped_resumed = 0
            self.failed = 0
            self.current_file = ""
            self.dest_dir = str(dest_root)
            self.silinecekler_dir = str(dest_root / "Silinecekler")
            self.mode = mode
            self.messages = []
            self.can_undo = False

        t = threading.Thread(target=self._run, args=(plan, dest_root, dict(options)), daemon=True)
        t.start()
        return True, "Akıllı arşivleme ve düzenleme başlatıldı."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def status(self):
        with self.lock:
            return {
                "running": self.running,
                "total": self.total,
                "done": self.done,
                "archived": self.archived,
                "moved_to_delete": self.moved_to_delete,
                "auto_fixed": self.auto_fixed,
                "verified_sha256": self.verified_sha256,
                "skipped_resumed": self.skipped_resumed,
                "failed": self.failed,
                "current_file": self.current_file,
                "dest_dir": self.dest_dir,
                "silinecekler_dir": self.silinecekler_dir,
                "mode": self.mode,
                "messages": self.messages[:30],
                "can_undo": self.can_undo,
            }

    def undo_last_move(self):
        with self.lock:
            if self.running:
                return {"ok": False, "message": "Devam eden işlem varken geri alınamaz."}
            manifest_path = Path(self.last_undo_manifest) if self.last_undo_manifest else None
        if not manifest_path or not manifest_path.exists():
            return {"ok": False, "message": "Geri alınacak taşıma kaydı bulunamadı."}

        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as e:
            return {"ok": False, "message": f"Geri alma kaydı okunamadı: {e}"}

        restored = 0
        failed = 0
        for created_f in data.get("created", []):
            cf = Path(created_f)
            if cf.exists():
                try:
                    cf.unlink()
                except OSError:
                    pass
        for op in reversed(data.get("moves", [])):
            src = Path(op["src"])
            dst = Path(op["dst"])
            if dst.exists() and not src.exists():
                try:
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(src))
                    restored += 1
                except Exception:
                    failed += 1
        try:
            manifest_path.unlink()
        except OSError:
            pass
        with self.lock:
            self.can_undo = False
            self.last_undo_manifest = ""
        return {"ok": True, "restored": restored, "failed": failed, "message": f"{restored} dosya eski yerine geri alındı."}

    def _run(self, plan: dict, dest_root: Path, options: dict):
        mode = options.get("mode", "copy")
        auto_fix_access = bool(options.get("auto_fix_access", True))
        auto_fix_media = bool(options.get("auto_fix_media", True))
        fix_exif_dates = bool(options.get("fix_exif_dates", True))
        include_non_media = bool(options.get("include_non_media", True))
        group_events = bool(options.get("group_events", True))
        verify_sha256 = bool(options.get("verify_sha256", True))
        resume_checkpoint = bool(options.get("resume", True))
        standardize_names = bool(options.get("standardize_names", False))
        screenshot_mode = options.get("screenshot_mode", "separate")  # separate | archive | delete
        raw_pair_mode = options.get("raw_pair_mode", "keep_both")     # keep_both | keep_jpg | keep_raw
        isolate_blurry = bool(options.get("isolate_blurry", True))
        custom_cluster_names = options.get("custom_cluster_names") or {}
        keep_overrides = set(options.get("keep_overrides") or [])
        delete_overrides = set(options.get("delete_overrides") or [])

        use_videotoolbox = False
        if IS_MAC and auto_fix_media and shutil.which("ffmpeg"):
            rc_enc, out_enc, _ = run_cmd_org(["ffmpeg", "-hide_banner", "-encoders"], timeout=5)
            if rc_enc == 0 and b"h264_videotoolbox" in out_enc:
                use_videotoolbox = True

        silinecekler_root = dest_root / "Silinecekler"
        dest_root.mkdir(parents=True, exist_ok=True)
        silinecekler_root.mkdir(parents=True, exist_ok=True)

        # Checkpoint yükleme (kaldığı yerden devam)
        cp_path = dest_root / ".ssd_fixer_checkpoint.json"
        completed_cp = {}
        if resume_checkpoint and cp_path.exists():
            try:
                cp_data = json.loads(cp_path.read_text(encoding="utf-8"))
                completed_cp = dict(cp_data.get("completed", {}))
            except Exception:
                completed_cp = {}

        def save_checkpoint():
            try:
                tmp_cp = dest_root / ".ssd_fixer_checkpoint.json.tmp"
                tmp_cp.write_text(
                    json.dumps({
                        "total": len(items_by_id),
                        "mode": mode,
                        "updated_at": int(time.time()),
                        "completed": completed_cp,
                    }, ensure_ascii=False),
                    encoding="utf-8",
                )
                os.replace(tmp_cp, cp_path)
            except OSError:
                pass

        items_by_id = plan["items_snapshot"]
        meta_by_id = plan["meta_by_id"]
        to_delete_map = dict(plan["to_delete_map"])
        file_assignment = dict(plan["file_assignment"])
        screenshot_set = set(plan.get("screenshot_ids") or [])
        raw_pairs = plan.get("raw_pairs") or []
        raw_keep_ids = {rp["raw_id"] for rp in raw_pairs} if raw_pair_mode in ("keep_both", "keep_raw") else set()
        pair_link = plan.get("pair_link") or {}

        # Kullanıcının opsiyon tercihlerini to_delete_map'e yansıt
        if options.get("isolate_corrupt") is False:
            to_delete_map = {k: v for k, v in to_delete_map.items() if v.get("category") != "corrupt_or_empty"}
        if not isolate_blurry:
            to_delete_map = {k: v for k, v in to_delete_map.items() if v.get("category") != "blurry_or_bad"}
        if screenshot_mode == "delete":
            for sid in screenshot_set:
                if sid not in to_delete_map and sid not in keep_overrides:
                    to_delete_map[sid] = {
                        "group_id": "screenshot",
                        "category": "screenshot",
                        "keeper_id": "",
                        "keeper_name": "",
                        "keeper_path": "",
                        "similarity": 0,
                        "reason": "Ekran görüntüsü (kullanıcı ayarı ile Silinecekler'e ayrıldı).",
                    }
        if raw_pair_mode in ("keep_jpg", "keep_raw"):
            for rp in raw_pairs:
                drop_id = rp["raw_id"] if raw_pair_mode == "keep_jpg" else rp["jpg_id"]
                keep_name = rp["jpg_name"] if raw_pair_mode == "keep_jpg" else rp["raw_name"]
                if drop_id not in to_delete_map and drop_id not in keep_overrides:
                    to_delete_map[drop_id] = {
                        "group_id": "rawpair",
                        "category": "raw_pair_extra",
                        "keeper_id": rp["jpg_id"] if raw_pair_mode == "keep_jpg" else rp["raw_id"],
                        "keeper_name": keep_name,
                        "keeper_path": "",
                        "similarity": 100,
                        "reason": f"RAW+JPG çiftinden ayıklanan kopya — korunan: {keep_name}",
                    }

        for fid in keep_overrides:
            to_delete_map.pop(fid, None)
        for fid in delete_overrides:
            if fid not in to_delete_map and fid in items_by_id:
                to_delete_map[fid] = {
                    "group_id": "manual",
                    "category": "manual_selected",
                    "keeper_id": "",
                    "keeper_name": "",
                    "keeper_path": "",
                    "similarity": 0,
                    "reason": "Kullanıcı tarafından Silinecekler olarak işaretlendi.",
                }

        clusters_by_id = {c["id"]: c for c in plan["clusters"]}
        delete_report_lines = [
            "======================================================================",
            "  SSD MEDYA KURTARICI — SILINECEKLER KLASORU RAPORU",
            f"  Olusturma Tarihi : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"  Islem Modu       : {'GUVENLI KOPYALA (Orijinaller Korundu)' if mode == 'copy' else 'TASI (Geri Al Destekli)'}",
            f"  SHA-256 Dogrulama: {'AKTIF' if verify_sha256 else 'KAPALI'}",
            "======================================================================",
            "",
            "NOT: Bu klasordeki hicbir dosya otomatik kalici silinmemistir.",
            "Inceledikten sonra istediginiz zaman 'Silinecekler' klasorunu silebilirsiniz.",
            "",
        ]
        archive_summary_lines = [
            "======================================================================",
            "  AKILLI ARSIV & DUZENLEME OZETI",
            f"  Tarih            : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"  Hedef Klasor     : {dest_root}",
            "  Yapi             : Yil / Ay / (Tatil veya Etkinlik) — Video ve Resimler AYNI klasorde",
            f"  SHA-256 Dogrulama: {'AKTIF' if verify_sha256 else 'KAPALI'}",
            "======================================================================",
            "",
        ]
        undo_moves = []
        undo_created = []
        dest_root_res = str(dest_root.resolve())
        std_pair_stems = {}  # çiftlerin (Live Photo / RAW+JPG) aynı standart adı alması için
        processed_since_cp = 0

        def transfer_file(src: Path, dst: Path):
            if src.resolve() == dst.resolve():
                return
            if verify_sha256:
                src_hash = _full_sha256(src)
                if not src_hash:
                    raise OSError("Kaynak dosya SHA-256 okunamadı")
                ok_verify = False
                for _attempt in range(2):
                    shutil.copyfile(src, dst)
                    dst_hash = _full_sha256(dst)
                    if dst_hash == src_hash:
                        ok_verify = True
                        break
                    try:
                        dst.unlink()
                    except OSError:
                        pass
                if not ok_verify:
                    raise OSError("SHA-256 doğrulaması başarısız (disk/kablo aktarım hatası!)")
                with self.lock:
                    self.verified_sha256 += 1
                if mode == "move":
                    src.unlink()
                    undo_moves.append({"src": str(src), "dst": str(dst)})
            else:
                if mode == "move":
                    try:
                        shutil.move(str(src), str(dst))
                    except Exception:
                        shutil.copyfile(src, dst)
                        src.unlink()
                    undo_moves.append({"src": str(src), "dst": str(dst)})
                else:
                    shutil.copyfile(src, dst)

        try:
            for fid, item in items_by_id.items():
                if self.cancel_requested:
                    save_checkpoint()
                    break

                with self.lock:
                    self.current_file = item["name"]

                # Checkpoint ile önceden tamamlanmış dosyayı atla (hedef hala duruyorsa!)
                if fid in completed_cp:
                    prev_dst = Path(completed_cp[fid].get("dst", ""))
                    if prev_dst.exists():
                        with self.lock:
                            self.skipped_resumed += 1
                            if completed_cp[fid].get("bucket") == "delete":
                                self.moved_to_delete += 1
                            else:
                                self.archived += 1
                            self.done += 1
                        continue

                if not include_non_media and item["kind"] not in ("image", "video"):
                    with self.lock:
                        self.done += 1
                    continue

                src = Path(item["path"])
                if not src.exists():
                    with self.lock:
                        self.failed += 1
                        self.done += 1
                        self.messages.append(f"Bulunamadı: {item['name']}")
                    continue

                # Hedef klasörün içindeki kendi dosyalarımızı döngüye sokma
                try:
                    src_res = str(src.resolve())
                    if src_res.startswith(dest_root_res + os.sep):
                        with self.lock:
                            self.done += 1
                        continue
                except OSError:
                    pass

                # -------------------------------------------------------------
                # A) SİLİNECEKLER KLASÖRÜNE AYRILAN DOSYA
                # -------------------------------------------------------------
                if fid in to_delete_map:
                    dinfo = to_delete_map[fid]
                    cat = dinfo["category"]
                    if cat == "exact_duplicate":
                        sub = "Birebir_Ayni_Dosyalar"
                        prefix = f"{dinfo['group_id']}__"
                    elif cat == "similar_image":
                        sub = "Benzer_Resimler"
                        prefix = f"{dinfo['group_id']}__{dinfo.get('similarity', 0)}pct__"
                    elif cat == "similar_video":
                        sub = "Benzer_Videolar"
                        prefix = f"{dinfo['group_id']}__{dinfo.get('similarity', 0)}pct__"
                    elif cat == "blurry_or_bad":
                        sub = "Bulanik_ve_Hatali_Cekimler"
                        prefix = ""
                    elif cat == "screenshot":
                        sub = "Ekran_Goruntuleri"
                        prefix = ""
                    elif cat == "raw_pair_extra":
                        sub = "RAW_Kopyalari"
                        prefix = ""
                    elif cat == "corrupt_or_empty":
                        sub = "Bozuk_ve_Bos_Dosyalar"
                        prefix = ""
                    else:
                        sub = "Kullanici_Secimi"
                        prefix = ""

                    clean_name = src.name.lstrip(".") or f"dosya_{fid}{item.get('ext', '')}"
                    dst = _unique_path(silinecekler_root / sub, f"{prefix}{clean_name}")
                    try:
                        transfer_file(src, dst)
                        if auto_fix_access:
                            _fix_file_permissions_inplace(dst)
                        delete_report_lines.append(
                            f"[{sub}] {dst.name}\n"
                            f"   Kaynak : {src}\n"
                            f"   Sebep  : {dinfo['reason']}\n"
                        )
                        completed_cp[fid] = {"dst": str(dst), "bucket": "delete"}
                        processed_since_cp += 1
                        if processed_since_cp >= 5:
                            save_checkpoint()
                            processed_since_cp = 0
                        with self.lock:
                            self.moved_to_delete += 1
                            self.done += 1
                    except Exception as e:
                        with self.lock:
                            self.failed += 1
                            self.done += 1
                            self.messages.append(f"Silinecekler hatası ({src.name}): {e}")
                    continue

                # -------------------------------------------------------------
                # B) YIL / AY / TATİL-ETKİNLİK ARŞİVİNE YERLEŞTİRME
                # (VİDEO VE RESİMLER AYNI KLASÖRDE!)
                # -------------------------------------------------------------
                asg = file_assignment.get(fid)
                meta = meta_by_id.get(fid, {})
                place_tag = ""
                if fid in screenshot_set and screenshot_mode == "separate":
                    ts = meta.get("timestamp", 0)
                    if ts > 0:
                        dt = datetime.fromtimestamp(ts)
                        rel_dir = f"Ekran_Goruntuleri/{dt.year}/{MONTH_NAMES_TR[dt.month]}"
                    else:
                        rel_dir = "Ekran_Goruntuleri"
                elif not asg:
                    ts = meta.get("timestamp", 0)
                    if ts > 0:
                        dt = datetime.fromtimestamp(ts)
                        rel_dir = f"{dt.year}/{MONTH_NAMES_TR[dt.month]}"
                    else:
                        rel_dir = "Tarihsiz_Dosyalar"
                else:
                    cid = asg.get("cluster_id")
                    if cid and group_events and cid in clusters_by_id:
                        cobj = clusters_by_id[cid]
                        custom_name = custom_cluster_names.get(cid)
                        fname = sanitize_folder_name(custom_name, max_len=60) if custom_name else cobj["folder_name"]
                        rel_dir = f"{cobj['year']}/{cobj['month_folder']}/{fname}"
                        place_tag = cobj.get("place") or sanitize_folder_name(cobj.get("hint") or "", 20)
                    elif cid and not group_events:
                        rel_dir = f"{asg['year']}/{asg['month_folder']}"
                    else:
                        rel_dir = asg["rel_dir"]

                target_dir = dest_root / Path(rel_dir)
                target_dir.mkdir(parents=True, exist_ok=True)

                issues = item.get("issues", [])
                clean_name = src.name.lstrip(".") or f"dosya_{fid}"
                clean_stem = Path(clean_name).stem or f"dosya_{fid}"
                real_ext = (item.get("ext") or src.suffix).lower()

                # Opsiyonel temiz tarih+yer dosya adlandırma (Live Photo / RAW+JPG çiftleri aynı gövdeyi paylaşır!)
                if standardize_names:
                    partner_id = pair_link.get(fid)
                    if partner_id and partner_id in std_pair_stems:
                        clean_stem = std_pair_stems[partner_id]
                    else:
                        ts = meta.get("timestamp", 0)
                        if ts > 0:
                            dt_part = datetime.fromtimestamp(ts).strftime("%Y-%m-%d_%H-%M-%S")
                        else:
                            dt_part = "Tarihsiz"
                        if not place_tag and meta.get("gps"):
                            pl = lookup_offline_place(meta["gps"][0], meta["gps"][1])
                            if pl:
                                place_tag = pl[0]
                        orig_short = sanitize_folder_name(clean_stem, max_len=24)
                        parts = [dt_part]
                        if place_tag:
                            parts.append(sanitize_folder_name(place_tag, max_len=20))
                        parts.append(orig_short)
                        clean_stem = "_".join(parts)
                        std_pair_stems[fid] = clean_stem
                    clean_name = f"{clean_stem}{real_ext}"

                was_fixed = False

                # Eksik veya yanlış uzantıyı otomatik düzelt
                if auto_fix_access and ("extension_missing" in issues or "extension_mismatch" in issues) and real_ext:
                    clean_name = f"{clean_stem}{real_ext}"
                    was_fixed = True

                # Hasarlı veya uyumsuz medya otomatik onarım / dönüştürme (DOĞRUDAN AYNI KLASÖRE!)
                # RAW+JPG çiftinde korunan RAW dosyalarını JPG'ye ezmeden ham (.dng/.cr2/.arw) olarak koru!
                needs_media_repair = auto_fix_media and item["kind"] in ("image", "video") and not (fid in raw_keep_ids and not item.get("is_corrupt")) and any(
                    x in issues for x in (
                        "codec_incompatible", "format_needs_convert",
                        "corrupt_header", "corrupt_video", "corrupt_image", "extension_mismatch"
                    )
                )

                dst_final = None
                try:
                    if needs_media_repair:
                        repaired_path, ok_rep = _repair_media_into_dir(
                            src, item["kind"], target_dir, clean_stem, use_videotoolbox
                        )
                        if ok_rep and repaired_path:
                            dst_final = repaired_path
                            was_fixed = True
                            if mode == "move" and src.exists():
                                undo_created.append(str(repaired_path))
                                orig_dst = _unique_path(silinecekler_root / "Onarilan_Orijinaller", src.name.lstrip(".") or src.name)
                                shutil.move(str(src), str(orig_dst))
                                undo_moves.append({"src": str(src), "dst": str(orig_dst)})
                        else:
                            dst_final = _unique_path(target_dir, clean_name)
                            transfer_file(src, dst_final)
                            with self.lock:
                                self.messages.append(f"{src.name}: Otomatik dönüştürülemedi (ffmpeg/sips yok veya hasarlı), orijinal olarak arşivlendi.")
                    else:
                        dst_final = _unique_path(target_dir, clean_name)
                        transfer_file(src, dst_final)

                    if auto_fix_access and dst_final:
                        _fix_file_permissions_inplace(dst_final)
                        if any(x in issues for x in ("hidden_dot", "hidden_flag", "finder_info_corrupt", "locked", "quarantine", "permission_denied", "not_writable")):
                            was_fixed = True

                    if fix_exif_dates and dst_final and meta.get("timestamp", 0) > 0:
                        ts = meta["timestamp"]
                        try:
                            os.utime(dst_final, (ts, ts))
                        except OSError:
                            pass

                    completed_cp[fid] = {"dst": str(dst_final), "bucket": "archive"}
                    processed_since_cp += 1
                    if processed_since_cp >= 5:
                        save_checkpoint()
                        processed_since_cp = 0

                    with self.lock:
                        self.archived += 1
                        if was_fixed:
                            self.auto_fixed += 1
                        self.done += 1
                except Exception as e:
                    with self.lock:
                        self.failed += 1
                        self.done += 1
                        self.messages.append(f"Arşivleme hatası ({src.name}): {e}")

            # İşlem iptal edilmeden ve hatasız tamamlandıysa checkpoint dosyasını temizle
            if not self.cancel_requested and self.failed == 0 and cp_path.exists():
                try:
                    cp_path.unlink()
                except OSError:
                    pass
            elif completed_cp:
                save_checkpoint()

            # Tekrarlayan klasörleri rapora ekle
            if plan.get("duplicate_folders"):
                delete_report_lines.append("")
                delete_report_lines.append("----------------------------------------------------------------------")
                delete_report_lines.append("  TESPIT EDILEN TEKRARLAYAN KLASORLER")
                delete_report_lines.append("----------------------------------------------------------------------")
                for df in plan["duplicate_folders"]:
                    delete_report_lines.append(
                        f"- {df['folder']}  ({df['file_count']} dosya)\n"
                        f"  Asil Klasor : {df['keeper_folder']}\n"
                        f"  Sebep       : {df['reason']}\n"
                    )

            if self.moved_to_delete == 0:
                delete_report_lines.append("Herhangi bir tekrarlayan veya benzer dosya tespit edilmedi.")

            # Raporları yaz
            (silinecekler_root / "SILINECEKLER_RAPORU.txt").write_text(
                "\n".join(delete_report_lines), encoding="utf-8"
            )

            archive_summary_lines.extend([
                f"Arsivlenen Dosya Sayisi      : {self.archived}",
                f"Silinecekler Klasorune Giden : {self.moved_to_delete}",
                f"Otomatik Duzeltilen Dosya    : {self.auto_fixed}",
                f"Hata                         : {self.failed}",
                f"Tatil / Etkinlik Klasoru     : {len(plan['clusters'])}",
                "",
                "OLUSTURULAN TATIL & ETKINLIK KLASORLERI:",
            ])
            for c in plan["clusters"]:
                cname = custom_cluster_names.get(c["id"]) or c["folder_name"]
                tag = "TATIL" if c["kind"] == "vacation" else "ETKINLIK"
                archive_summary_lines.append(
                    f"  [{tag}] {c['year']}/{c['month_folder']}/{sanitize_folder_name(cname, 60)} "
                    f"({c['date_start']} .. {c['date_end']} | {c['image_count']} foto, {c['video_count']} video, {c['other_count']} diger)"
                )
            (dest_root / "ARSIV_OZETI.txt").write_text(
                "\n".join(archive_summary_lines), encoding="utf-8"
            )

            # Geri al manifesti (sadece move modunda)
            if mode == "move" and undo_moves:
                undo_path = dest_root / ".ssd_fixer_undo.json"
                undo_path.write_text(
                    json.dumps(
                        {"created_at": int(time.time()), "moves": undo_moves, "created": undo_created},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
                with self.lock:
                    self.can_undo = True
                    self.last_undo_manifest = str(undo_path)
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""
