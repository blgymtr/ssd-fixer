#!/usr/bin/env python3
"""
SSD Medya Kurtarıcı & Görüntüleyici (macOS / Apple Silicon)
Harici SSD'lerde Finder'da görünmeyen, erişilemeyen veya codec/format nedeniyle
açılmayan fotoğraf ve videoları tarar, önizler, görünür yapar, kurtarır ve dönüştürür.
Sadece Python 3 standart kütüphanesini kullanır (ek paket gerekmez).
"""

import gzip
import hashlib
import json
import mimetypes
import os
import platform
import plistlib
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
import webbrowser
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from datetime import datetime
from organizer import (  # noqa: E402
    ArchiveExecutor,
    HAS_PIL,
    MONTH_NAMES_TR,
    SmartAnalyzer,
    _extract_meaningful_folder_hint,
    _parse_tiff_exif,
    lookup_offline_place,
    parse_filename_datetime,
    sanitize_folder_name,
)
from toolkit import (  # noqa: E402
    DiskDiffSyncManager,
    FinalVerificationManager,
    MasterRescueOrganizer,
    ThreeWayCategoryManager,
    VideoCompressorManager,
    analyze_ssd_health,
    compute_disk_space_map,
    export_to_apple_photos,
)

UI_DIR = BASE_DIR / "ui"
CACHE_DIR = Path(tempfile.gettempdir()) / "ssd_medya_kurtarici_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_RESCUE_DIR = Path.home() / "Desktop" / "SSD_Kurtarilanlar"
DEFAULT_ARCHIVE_DIR = Path.home() / "Desktop" / "SSD_Arsiv"

# Desteklenen fotoğraf ve video uzantıları
NATIVE_IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".avif", ".jfif", ".jpe", ".ico"
}
CONVERT_IMAGE_EXTS = {
    ".heic", ".heif", ".tif", ".tiff", ".dng", ".cr2", ".cr3", ".nef",
    ".arw", ".orf", ".rw2", ".raf", ".pef", ".srw", ".psd", ".jp2", ".raw"
}
JUNK_FILE_NAMES = {"thumbs.db", "desktop.ini", ".ds_store", ".localized", "icon\r"}
ALL_IMAGE_EXTS = NATIVE_IMAGE_EXTS | CONVERT_IMAGE_EXTS

NATIVE_VIDEO_EXTS = {
    ".mp4", ".m4v", ".mov", ".webm"
}
INCOMPATIBLE_VIDEO_EXTS = {
    ".mkv", ".avi", ".wmv", ".flv", ".mts", ".m2ts", ".ts", ".3gp",
    ".3g2", ".mpg", ".mpeg", ".vob", ".asf", ".rm", ".rmvb", ".ogv",
    ".mxf", ".divx", ".f4v", ".mod", ".tod"
}
ALL_VIDEO_EXTS = NATIVE_VIDEO_EXTS | INCOMPATIBLE_VIDEO_EXTS

DOCUMENT_EXTS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".odt", ".ods", ".odp", ".pages", ".numbers", ".key",
    ".rtf", ".txt", ".md", ".csv", ".tsv", ".json", ".xml",
    ".html", ".htm", ".yml", ".yaml", ".log", ".epub", ".ics"
}
ZIP_BASED_DOCS = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub"}

ARCHIVE_EXTS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".dmg", ".iso"
}

AUDIO_EXTS = {
    ".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".aiff", ".wma"
}

ALL_MEDIA_EXTS = ALL_IMAGE_EXTS | ALL_VIDEO_EXTS | DOCUMENT_EXTS | ARCHIVE_EXTS | AUDIO_EXTS

# Çöp / kurtarma / gizli sistem klasör adları
RECOVERY_DIR_NAMES = {
    ".trashes", "$recycle.bin", "recycler", "found.000", "found.001",
    "found.002", "lost+found", ".fseventsd", ".spotlight-v100"
}

# Taranmayacak saf sistem/önbellek klasörleri (tüm sistem taramasında milyonlarca cache dosyasını atlar)
SKIP_DIR_NAMES = {
    ".spotlight-v100", ".fseventsd", ".documentrevisions-v100",
    ".temporaryitems", "system volume information", "$extend",
    "library", "node_modules", ".git", ".svn", ".venv", "venv",
    "__pycache__", ".cache", ".npm", ".cargo", ".rustup",
    ".pyenv", ".nvm", ".gradle", ".m2", "applications"
}

# Magic bytes ile uzantısı eksik/bozuk medya tespiti
MAGIC_SIGNATURES = [
    (b"\xff\xd8\xff", "image", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", "image", ".png"),
    (b"GIF87a", "image", ".gif"),
    (b"GIF89a", "image", ".gif"),
    (b"BM", "image", ".bmp"),
    (b"II*\x00", "image", ".tif"),
    (b"MM\x00*", "image", ".tif"),
    (b"\x1a\x45\xdf\xa3", "video", ".mkv"),
    (b"FLV\x01", "video", ".flv"),
    (b"\x30\x26\xb2\x75\x8e\x66\xcf\x11", "video", ".wmv"),
    (b"\x00\x00\x01\xba", "video", ".mpg"),
    (b"\x00\x00\x01\xb3", "video", ".mpg"),
]


def detect_magic_bytes(header: bytes):
    """Bellekteki ilk 32 bayta bakarak gerçek medya türünü tahmin eder (ek disk okuması yapmaz)."""
    if len(header) < 12:
        return None, None
    for sig, kind, ext in MAGIC_SIGNATURES:
        if header.startswith(sig):
            return kind, ext
    # RIFF....WEBP veya RIFF....AVI
    if header[:4] == b"RIFF":
        sub = header[8:12]
        if sub == b"WEBP":
            return "image", ".webp"
        if sub == b"AVI ":
            return "video", ".avi"
    # ISO Base Media (MP4 / MOV / HEIC / AVIF / 3GP)
    box_type = header[4:8]
    if box_type == b"ftyp":
        brand = header[8:12].lower()
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1"):
            return "image", ".heic"
        if brand in (b"avif", b"avis"):
            return "image", ".avif"
        if brand in (b"crx ",):
            return "image", ".cr3"
        if brand in (b"qt  ",):
            return "video", ".mov"
        if brand.startswith(b"3gp") or brand.startswith(b"3g2"):
            return "video", ".3gp"
        return "video", ".mp4"
    # Eski QuickTime (.mov) dosyaları ftyp olmadan doğrudan moov/mdat/wide/free ile başlayabilir
    if box_type in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        return "video", ".mov"
    return None, None


def detect_magic_media(file_path: Path):
    """Dosyanın ilk 32 baytına bakarak gerçek medya türünü tahmin eder."""
    try:
        with open(file_path, "rb") as f:
            header = f.read(32)
        return detect_magic_bytes(header)
    except OSError:
        return None, None


def _has_mp4_moov_atom(file_path: Path, size: int, head_buf: bytes = b"") -> bool:
    """MP4/MOV dosyasında moov atomunu hem hızlı kutu gezginiyle hem baş/son taramayla kontrol eder."""
    if b"moov" in head_buf:
        return True
    try:
        with open(file_path, "rb") as f:
            # 1) Hızlı ISO BMFF üst-seviye kutu gezgini (2 GB+ videolarda bile 3-4 seek ile <0.2ms!)
            pos = 0
            for _ in range(40):
                if pos + 8 > size:
                    break
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                bsize = int.from_bytes(hdr[0:4], "big")
                btype = hdr[4:8]
                if btype == b"moov":
                    return True
                if bsize == 1 and len(hdr) >= 16:
                    bsize = int.from_bytes(hdr[8:16], "big")
                elif bsize == 0:
                    break
                if bsize < 8:
                    break
                pos += bsize

            # 2) Fallback: ilk 256 KB ve son 1 MB taraması
            chunk_start = f.read(min(size, 262144))
            if b"moov" in chunk_start:
                return True
            if size > 262144:
                tail_len = min(size, 1048576)
                f.seek(max(0, size - tail_len))
                if b"moov" in f.read(tail_len):
                    return True
    except OSError:
        pass
    return False


def _extract_fast_item_meta(head: bytes, entry_path: Path, root_path: Path, mtime: float, birthtime: float = 0.0):
    """
    Zaten okunmuş olan 32 KB başlık tamponundan (sıfır ek disk okumasıyla!)
    gerçek çekim tarihini (EXIF / dosya adı / stat) ve yeri (GPS şehir / klasör adı) çıkarır.
    """
    ts = 0
    gps = None

    # 1) Bellekteki başlıktan hızlı EXIF (JPEG / TIFF / RAW / HEIC)
    if len(head) > 16:
        if head[:2] == b"\xff\xd8" or b"Exif\x00\x00" in head:
            idx = head.find(b"Exif\x00\x00")
            if idx != -1:
                ex = _parse_tiff_exif(head[idx + 6:])
                ts = ex.get("timestamp", 0) or 0
                gps = ex.get("gps")
        elif head[:4] in (b"II*\x00", b"MM\x00*"):
            ex = _parse_tiff_exif(head)
            ts = ex.get("timestamp", 0) or 0
            gps = ex.get("gps")

    # 2) Dosya adından tarih (IMG_20240715, WhatsApp Image 2024-07-15 vb.)
    if not ts:
        fn_ts = parse_filename_datetime(entry_path.name)
        if fn_ts:
            ts = fn_ts

    # 3) Dosya sistemi tarihi
    if not ts:
        cands = []
        if 631152000 <= int(mtime) <= 2051222400:
            cands.append(int(mtime))
        if 631152000 <= int(birthtime) <= 2051222400:
            cands.append(int(birthtime))
        if cands:
            ts = min(cands)

    year = 0
    date_str = "Tarihsiz"
    if ts > 0:
        try:
            dt = datetime.fromtimestamp(ts)
            year = dt.year
            date_str = dt.strftime("%Y-%m-%d")
        except (ValueError, OSError):
            ts = 0

    place = ""
    if gps:
        pl = lookup_offline_place(gps[0], gps[1])
        if pl:
            place = pl[0]
        else:
            place = f"GPS_{gps[0]:.2f}_{gps[1]:.2f}"
    if not place:
        hint = _extract_meaningful_folder_hint(entry_path, [str(root_path)])
        if hint:
            place = sanitize_folder_name(hint, max_len=32)

    return ts, year, date_str, place


def run_cmd(cmd, timeout=15):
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


def check_available_tools():
    tools = {
        "os": platform.system(),
        "arch": platform.machine(),
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "ffprobe": shutil.which("ffprobe") is not None,
        "sips": shutil.which("sips") is not None,
        "qlmanage": shutil.which("qlmanage") is not None,
        "avconvert": shutil.which("avconvert") is not None,
        "vlc": Path("/Applications/VLC.app").exists() if IS_MAC else False,
        "iina": Path("/Applications/IINA.app").exists() if IS_MAC else False,
        "pillow": HAS_PIL,
        "default_rescue_dir": str(DEFAULT_RESCUE_DIR),
        "default_archive_dir": str(DEFAULT_ARCHIVE_DIR),
        "default_master_dir": str(Path.home() / "Desktop" / "SSD_Duzenlenmis_Kurtarma"),
        "default_compress_dir": str(Path.home() / "Desktop" / "SSD_Sikistirilan_Videolar"),
        "smartctl": shutil.which("smartctl") is not None,
        "is_mac": IS_MAC,
    }
    return tools


def list_external_disks():
    """Bağlı diskleri ve dosya sistemi bilgilerini döndürür."""
    disks = []
    if IS_MAC:
        volumes_dir = Path("/Volumes")
        if volumes_dir.exists():
            for entry in sorted(volumes_dir.iterdir()):
                # Ana sistem diski symlink'ini (Macintosh HD -> /) atla
                try:
                    if entry.is_symlink() and entry.resolve() == Path("/"):
                        continue
                except OSError:
                    continue
                if not entry.is_dir():
                    continue
                info = get_mac_volume_info(entry)
                disks.append(info)
    elif IS_WIN:
        # Windows'ta test edebilmek için bağlı sürücüleri listele
        import string
        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            if drive.exists():
                try:
                    usage = shutil.disk_usage(drive)
                    total_gb = round(usage.total / (1024 ** 3), 1)
                    free_gb = round(usage.free / (1024 ** 3), 1)
                except OSError:
                    total_gb, free_gb = 0, 0
                disks.append({
                    "name": f"Sürücü {letter}:",
                    "path": str(drive),
                    "filesystem": "Windows Disk",
                    "writable": os.access(drive, os.W_OK),
                    "internal": letter == "C",
                    "total_gb": total_gb,
                    "free_gb": free_gb,
                    "warnings": [],
                })
    else:
        for base in [Path("/media"), Path("/mnt")]:
            if base.exists():
                for entry in base.iterdir():
                    if entry.is_dir():
                        disks.append({
                            "name": entry.name,
                            "path": str(entry),
                            "filesystem": "Bilinmiyor",
                            "writable": os.access(entry, os.W_OK),
                            "internal": False,
                            "total_gb": 0,
                            "free_gb": 0,
                            "warnings": [],
                        })
    return disks


_MAC_VOL_CACHE = {}


def get_mac_volume_info(mount_path: Path):
    """macOS diskutil info -plist ile harici SSD detaylarını okur (60 sn önbellekli — SSD'yi yormaz!)."""
    key = str(mount_path)
    now = time.time()
    cached = _MAC_VOL_CACHE.get(key)
    if cached and (now - cached[0] < 60.0 or SCANNER.scanning):
        info_copy = dict(cached[1])
        try:
            du = shutil.disk_usage(mount_path)
            info_copy["free_gb"] = round(du.free / (1024 ** 3), 1)
        except OSError:
            pass
        return info_copy

    info = {
        "name": mount_path.name,
        "path": str(mount_path),
        "filesystem": "Bilinmiyor",
        "writable": os.access(mount_path, os.W_OK),
        "internal": False,
        "total_gb": 0,
        "free_gb": 0,
        "warnings": [],
    }
    rc, out, _ = run_cmd(["diskutil", "info", "-plist", str(mount_path)], timeout=8)
    if rc == 0 and out:
        try:
            pl = plistlib.loads(out)
            fs = (
                pl.get("FilesystemName")
                or pl.get("FilesystemType")
                or pl.get("FilesystemUserVisibleName")
                or "Bilinmiyor"
            )
            info["filesystem"] = str(fs)
            info["writable"] = bool(pl.get("WritableVolume", info["writable"]))
            info["internal"] = bool(pl.get("Internal", False))
            total = pl.get("TotalSize") or pl.get("Size") or 0
            free = pl.get("VolumeFreeSpace") or pl.get("FreeSpace") or 0
            if total:
                info["total_gb"] = round(total / (1024 ** 3), 1)
            if free:
                info["free_gb"] = round(free / (1024 ** 3), 1)

            fs_lower = info["filesystem"].lower()
            if "ntfs" in fs_lower:
                info["warnings"].append(
                    "Bu SSD NTFS (Windows) formatında. macOS NTFS diskleri varsayılan olarak sadece salt-okunur açar. "
                    "Dosyaları disk üzerinde değiştiremezsiniz ama 'Mac'e Kurtar' ile masaüstüne eksiksiz kopyalayabilirsiniz."
                )
            elif "exfat" in fs_lower:
                info["warnings"].append(
                    "exFAT disklerde Windows'tan güvenli çıkarmama veya kopyalama kesintisi sonrası gizli bayraklar ve bozuk FinderInfo oluşabilir. "
                    "Tarama sonrası 'Görünür Yap' ile bunları doğrudan düzeltebilirsiniz."
                )
            if not info["writable"] and "ntfs" not in fs_lower:
                info["warnings"].append(
                    "Disk şu an salt-okunur (Read-Only) bağlı. Dosyaları kurtarmak için 'Mac'e Kurtar' özelliğini kullanın."
                )
        except Exception:
            pass
    _MAC_VOL_CACHE[key] = (now, dict(info))
    return info


def inspect_mac_attributes(file_path: Path, st_res):
    """macOS dosya bayraklarını (UF_HIDDEN, UF_IMMUTABLE) ve xattr sorunlarını kontrol eder."""
    issues = []
    # UF_HIDDEN = 0x8000, UF_IMMUTABLE = 0x0002
    flags = getattr(st_res, "st_flags", 0)
    if flags & 0x8000:
        issues.append("hidden_flag")
    if flags & 0x0002:
        issues.append("locked")

    # xattr kontrolü (sadece macOS'ta ve Python os.listxattr varsa — çok hızlı, subprocess açmaz!)
    if IS_MAC and hasattr(os, "listxattr"):
        try:
            attrs = os.listxattr(file_path)
            if "com.apple.FinderInfo" in attrs:
                try:
                    raw = os.getxattr(file_path, "com.apple.FinderInfo")
                    # 'brok' (yarım kopya) veya Finder invisible bit (offset 8, 0x40) kontrolü
                    if len(raw) >= 10:
                        if raw[:4] in (b"brok", b"MACS") or (raw[8] & 0x40):
                            issues.append("finder_info_corrupt")
                except OSError:
                    pass
            if "com.apple.quarantine" in attrs:
                issues.append("quarantine")
        except OSError:
            pass

    return issues


def inspect_file_integrity(file_path: Path, kind: str, ext: str, size: int, deep_verify: bool = False):
    """
    Fotoğraf, video, belge, metin ve arşivlerin gerçekten açılabilir olup olmadığını kontrol eder.
    Döndürür: (issues_list, detected_kind, detected_ext, head_bytes)
    """
    issues = []
    detected_kind = kind
    detected_ext = ext

    if size == 0:
        return ["empty_file"], detected_kind, detected_ext, b""

    try:
        with open(file_path, "rb") as f:
            # 32 KB tek okuma: hem sıfır-blok kontrolü hem magic-byte hem de EXIF tarih/GPS için yeterli!
            head = f.read(32768)
            first_4k = head[:4096]
            if first_4k and first_4k == b"\x00" * len(first_4k):
                return ["zeroed_file"], detected_kind, detected_ext, b""
    except OSError:
        return ["permission_denied"], detected_kind, detected_ext, b""

    # 1) BELGE & METİN KONTROLÜ
    if kind == "document":
        if ext == ".pdf":
            if not head[:1024].lstrip().startswith(b"%PDF-"):
                issues.append("corrupt_document")
            elif deep_verify:
                try:
                    with open(file_path, "rb") as f:
                        f.seek(max(0, size - 4096))
                        tail = f.read(4096)
                    if b"%%EOF" not in tail:
                        issues.append("corrupt_document")
                except OSError:
                    issues.append("permission_denied")
        elif ext in ZIP_BASED_DOCS:
            if not head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
                issues.append("corrupt_document")
            elif deep_verify:
                try:
                    with zipfile.ZipFile(file_path, "r") as zf:
                        if zf.testzip() is not None:
                            issues.append("corrupt_document")
                except Exception:
                    issues.append("corrupt_document")
        elif ext in (".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".yml", ".yaml", ".log"):
            if b"\x00" in head[:4096]:
                issues.append("corrupt_document")
            elif ext == ".json" and deep_verify and size < 20 * 1024 * 1024:
                try:
                    json.loads(file_path.read_text(encoding="utf-8", errors="strict"))
                except Exception:
                    issues.append("corrupt_document")
        return issues, detected_kind, detected_ext, head

    # 2) ARŞİV KONTROLÜ (.zip, .rar, .7z, .tar, .gz, .bz2, .xz, .dmg)
    if kind == "archive":
        if ext == ".zip":
            if not head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
                issues.append("corrupt_archive")
            elif deep_verify:
                try:
                    with zipfile.ZipFile(file_path, "r") as zf:
                        if zf.testzip() is not None:
                            issues.append("corrupt_archive")
                except Exception:
                    issues.append("corrupt_archive")
        elif ext == ".rar":
            if not head.startswith((b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00")):
                issues.append("corrupt_archive")
        elif ext == ".7z":
            if not head.startswith(b"7z\xbc\xaf\x27\x1c"):
                issues.append("corrupt_archive")
        elif ext in (".gz", ".tgz"):
            if not head.startswith(b"\x1f\x8b"):
                issues.append("corrupt_archive")
            elif deep_verify and size < 250 * 1024 * 1024:
                try:
                    with gzip.open(file_path, "rb") as gf:
                        while gf.read(131072):
                            pass
                except Exception:
                    issues.append("corrupt_archive")
        elif ext == ".tar":
            if deep_verify:
                try:
                    with tarfile.open(file_path, "r:*") as tf:
                        tf.getmembers()
                except Exception:
                    issues.append("corrupt_archive")
        return issues, detected_kind, detected_ext, head

    # 3) SES KONTROLÜ
    if kind == "audio":
        if deep_verify and shutil.which("ffprobe"):
            rc, _, _ = run_cmd(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(file_path)], timeout=10)
            if rc != 0:
                issues.append("corrupt_header")
        return issues, detected_kind, detected_ext, head

    # 4) FOTOĞRAF VE VİDEO KONTROLÜ (ek open() çağrısı olmadan bellekteki head üzerinden!)
    m_kind, m_ext = detect_magic_bytes(head[:32])

    strict_checked_exts = {
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp",
        ".mp4", ".mov", ".m4v", ".3gp", ".mkv", ".avi", ".wmv", ".flv", ".heic", ".heif"
    }
    if ext in strict_checked_exts:
        if m_kind is None:
            issues.append("corrupt_header")
        else:
            norm_ext = ".jpg" if ext in (".jpeg", ".jfif", ".jpe") else (".tif" if ext == ".tiff" else (".heic" if ext == ".heif" else ext))
            norm_m = ".jpg" if m_ext == ".jpeg" else m_ext
            iso_family = {".mp4", ".mov", ".m4v", ".3gp"}
            if not (norm_ext in iso_family and norm_m in iso_family):
                if norm_ext != norm_m:
                    issues.append("extension_mismatch")
                    detected_kind = m_kind
                    detected_ext = m_ext

    # MP4 / MOV dosyalarında 'moov' atomu kontrolü (büyük videolarda kutu gezgini ile yanlış pozitif önlenir)
    if detected_kind == "video" and detected_ext in (".mp4", ".mov", ".m4v") and "corrupt_header" not in issues:
        if size > 1024 and not _has_mp4_moov_atom(file_path, size, head):
            issues.append("corrupt_video")

    if deep_verify and "corrupt_header" not in issues:
        if detected_kind == "image" and shutil.which("sips"):
            rc, out, _ = run_cmd(["sips", "-g", "pixelWidth", str(file_path)], timeout=8)
            if rc != 0 or b"pixelWidth" not in out:
                issues.append("corrupt_image")
        elif detected_kind == "video" and shutil.which("ffprobe"):
            rc, _, _ = run_cmd(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(file_path)],
                timeout=12,
            )
            if rc != 0:
                issues.append("corrupt_video")

    return issues, detected_kind, detected_ext, head


def get_full_system_user_paths():
    """MacBook'taki (veya mevcut sistemdeki) tüm kullanıcı veri klasörlerini döndürür (~ / Library hariç)."""
    home = Path.home()
    paths = []
    try:
        for entry in sorted(home.iterdir(), key=lambda x: x.name.lower()):
            if not entry.is_dir():
                continue
            name_low = entry.name.lower()
            if entry.name.startswith(".") or name_low in SKIP_DIR_NAMES:
                continue
            paths.append(str(entry))
    except OSError:
        paths = [str(home)]
    return paths or [str(home)]


def list_quick_folders():
    """Masaüstündeki klasörleri ve sık kullanılan kullanıcı klasörlerini listeler."""
    folders = []
    home = Path.home()
    desktop = home / "Desktop"

    if desktop.exists() and desktop.is_dir():
        try:
            for entry in sorted(desktop.iterdir(), key=lambda x: x.name.lower()):
                if entry.is_dir() and not entry.name.startswith("."):
                    # Kendi kurtarma klasörümüzü ayırt edelim
                    folders.append({
                        "name": entry.name,
                        "path": str(entry),
                        "group": "Masaüstü",
                    })
        except OSError:
            pass

    for label, sub in [("Masaüstü (Tümü)", "Desktop"), ("Resimler", "Pictures"), ("Filmler", "Movies"), ("İndirilenler", "Downloads")]:
        p = home / sub
        if p.exists() and p.is_dir():
            folders.append({
                "name": label,
                "path": str(p),
                "group": "Kısayollar",
            })
    return folders


def pick_folders_native(single=False, prompt_text=None):
    """macOS'ta yerel Finder klasör seçicisini açar (çoklu veya tekli seçim destekli)."""
    if IS_MAC:
        msg = prompt_text or (
            "Hedef arşiv klasörünü seçin:"
            if single
            else "Taranacak fotoğraf/video klasörlerini seçin (Command ile birden fazla seçebilirsiniz):"
        )
        if single:
            script = (
                'try\n'
                f'  set chosen to choose folder with prompt "{msg}"\n'
                '  return POSIX path of chosen\n'
                'on error\n'
                '  return ""\n'
                'end try'
            )
        else:
            script = (
                'try\n'
                f'  set chosen to choose folder with prompt "{msg}" with multiple selections allowed\n'
                '  set out to ""\n'
                '  repeat with f in chosen\n'
                '    set out to out & POSIX path of f & linefeed\n'
                '  end repeat\n'
                '  return out\n'
                'on error\n'
                '  return ""\n'
                'end try'
            )
        rc, out, _ = run_cmd(["osascript", "-e", script], timeout=120)
        if rc == 0 and out:
            paths = [line.strip().rstrip("/") for line in out.decode("utf-8", errors="ignore").splitlines() if line.strip()]
            return paths
    elif IS_WIN:
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
        )
        rc, out, _ = run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=120)
        if rc == 0 and out:
            p = out.decode("utf-8", errors="ignore").strip()
            return [p] if p else []
    return []


class ScanManager:
    """Arka planda SSD veya seçili klasör(ler) taramasını yönetir ve sonuçları bellekte tutar."""

    def __init__(self):
        self.lock = threading.Lock()
        self.scanning = False
        self.cancel_requested = False
        self.target_path = ""
        self.target_paths = []
        self.deep_verify = False
        self.include_other = True
        self.scanned_files = 0
        self.scanned_dirs = 0
        self.appledouble_skipped = 0
        self.empty_dirs = []
        self.errors = []
        self.items = []
        self.items_by_id = {}
        self.started_at = 0.0
        self.finished_at = 0.0
        self.current_dir = ""

    def start_scan(self, target_paths, deep_verify=False, include_other=True):
        if isinstance(target_paths, str):
            target_paths = [target_paths]
        clean_paths = []
        for tp in target_paths:
            tp = str(tp).strip()
            if not tp:
                continue
            p = Path(tp).expanduser()
            if p.exists() and p.is_dir():
                clean_paths.append(p)

        with self.lock:
            if self.scanning:
                return False, "Zaten devam eden bir tarama var."
            if not clean_paths:
                return False, "Geçerli bir SSD veya klasör bulunamadı."
            self.scanning = True
            self.cancel_requested = False
            self.target_paths = [str(p) for p in clean_paths]
            self.target_path = self.target_paths[0]
            self.deep_verify = bool(deep_verify)
            self.include_other = bool(include_other)
            self.scanned_files = 0
            self.scanned_dirs = 0
            self.appledouble_skipped = 0
            self.empty_dirs = []
            self.errors = []
            self.items = []
            self.items_by_id = {}
            self.started_at = time.time()
            self.finished_at = 0.0
            self.current_dir = self.target_paths[0]

        t = threading.Thread(target=self._run_scan, args=(clean_paths, bool(deep_verify)), daemon=True)
        t.start()
        return True, f"{len(clean_paths)} konum taranıyor."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def _run_scan(self, root_paths, deep_verify: bool):
        try:
            for rp in root_paths:
                if self.cancel_requested:
                    break
                self._walk_dir(rp, rp, parent_hidden_dot=False, parent_hidden_flag=False, in_recovery=False, deep_verify=deep_verify)
        except Exception as e:
            with self.lock:
                self.errors.append(str(e))
        finally:
            with self.lock:
                self.scanning = False
                self.finished_at = time.time()

    def _walk_dir(self, root_path: Path, current: Path, parent_hidden_dot: bool, parent_hidden_flag: bool, in_recovery: bool, deep_verify: bool):
        if self.cancel_requested:
            return
        with self.lock:
            self.scanned_dirs += 1
            self.current_dir = str(current)

        try:
            entries = list(os.scandir(current))
        except PermissionError:
            with self.lock:
                self.errors.append(f"Erişim izni yok: {current}")
            return
        except OSError as e:
            with self.lock:
                self.errors.append(f"Okunamadı ({current}): {e}")
            return

        real_entries = 0
        for entry in entries:
            if self.cancel_requested:
                return
            name = entry.name
            name_lower = name.lower()

            # AppleDouble (._dosya) ve sistem çöp dosyalarını ayır
            if name.startswith("._") or name_lower in JUNK_FILE_NAMES:
                with self.lock:
                    self.appledouble_skipped += 1
                continue

            real_entries += 1

            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue

            entry_path = Path(entry.path)

            if is_dir:
                if name_lower in SKIP_DIR_NAMES:
                    continue
                dir_dot = parent_hidden_dot or name.startswith(".")
                dir_rec = in_recovery or (name_lower in RECOVERY_DIR_NAMES)
                dir_flag = parent_hidden_flag
                if not dir_flag:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if getattr(st, "st_flags", 0) & 0x8000:
                            dir_flag = True
                    except OSError:
                        pass
                self._walk_dir(root_path, entry_path, dir_dot, dir_flag, dir_rec, deep_verify)
                continue

            # Dosya işleme
            with self.lock:
                self.scanned_files += 1

            ext = entry_path.suffix.lower()
            kind = None
            detected_ext = ext
            issues = []

            if ext in ALL_IMAGE_EXTS:
                kind = "image"
            elif ext in ALL_VIDEO_EXTS:
                kind = "video"
            elif ext in DOCUMENT_EXTS:
                kind = "document"
            elif ext in ARCHIVE_EXTS:
                kind = "archive"
            elif ext in AUDIO_EXTS:
                kind = "audio"
            elif ext == "" or len(ext) > 6:
                try:
                    st_size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    st_size = 0
                if st_size >= 1024:
                    m_kind, m_ext = detect_magic_media(entry_path)
                    if m_kind:
                        kind = m_kind
                        detected_ext = m_ext
                        issues.append("extension_missing")

            if not kind:
                if self.include_other and not name_lower.endswith((".tmp", ".part", ".crdownload", ".ssd_fixer_undo.json")):
                    kind = "other"
                    detected_ext = ext
                else:
                    continue

            try:
                st = entry.stat(follow_symlinks=False)
                size = st.st_size
                mtime = st.st_mtime
                birthtime = getattr(st, "st_birthtime", 0.0) or 0.0
            except OSError:
                size = 0
                mtime = 0
                birthtime = 0.0
                st = None
                issues.append("permission_denied")

            head_bytes = b""
            # Gerçek hasar ve açılabilirlik kontrolü
            if "extension_missing" not in issues and "permission_denied" not in issues:
                int_issues, kind, detected_ext, head_bytes = inspect_file_integrity(entry_path, kind, ext, size, deep_verify=deep_verify)
                for ii in int_issues:
                    if ii not in issues:
                        issues.append(ii)
            elif size == 0 and "empty_file" not in issues:
                issues.append("empty_file")

            capture_ts, cap_year, date_str, place_name = _extract_fast_item_meta(
                head_bytes, entry_path, root_path, mtime, birthtime
            )

            if parent_hidden_dot or name.startswith("."):
                issues.append("hidden_dot")
            if parent_hidden_flag:
                issues.append("hidden_flag")
            if in_recovery:
                issues.append("trash_or_recovered")

            if st is not None:
                mac_issues = inspect_mac_attributes(entry_path, st)
                for mi in mac_issues:
                    if mi not in issues:
                        issues.append(mi)
                if not os.access(entry_path, os.R_OK):
                    issues.append("permission_denied")
                if not os.access(entry_path, os.W_OK):
                    issues.append("not_writable")

            if kind == "video" and detected_ext in INCOMPATIBLE_VIDEO_EXTS:
                issues.append("codec_incompatible")
            elif kind == "image" and detected_ext in CONVERT_IMAGE_EXTS:
                issues.append("format_needs_convert")

            file_id = hashlib.sha1(str(entry_path).encode("utf-8", errors="surrogateescape")).hexdigest()[:16]
            try:
                rel_path = f"{root_path.name}/{entry_path.relative_to(root_path)}"
            except ValueError:
                rel_path = str(entry_path)

            is_corrupt = any(x in issues for x in (
                "zeroed_file", "corrupt_header", "corrupt_video", "corrupt_image",
                "corrupt_document", "corrupt_archive", "empty_file"
            ))
            is_hidden = any(x in issues for x in (
                "hidden_dot", "hidden_flag", "finder_info_corrupt", "trash_or_recovered",
                "locked", "permission_denied", "not_writable", "quarantine"
            ))
            is_format_issue = any(
                x in issues for x in ("codec_incompatible", "format_needs_convert", "extension_missing", "extension_mismatch")
            )
            is_problem = is_corrupt or is_hidden or is_format_issue

            item = {
                "id": file_id,
                "name": name,
                "path": str(entry_path),
                "rel_path": rel_path,
                "kind": kind,
                "ext": detected_ext,
                "size": size,
                "mtime": int(mtime),
                "capture_ts": capture_ts,
                "year": cap_year,
                "date_str": date_str,
                "place": place_name,
                "issues": issues,
                "is_corrupt": is_corrupt,
                "is_hidden": is_hidden,
                "is_format_issue": is_format_issue,
                "is_problem": is_problem,
                "verify_status": "",
                "verify_detail": "",
                "repair_status": "",
            }

            with self.lock:
                self.items.append(item)
                self.items_by_id[file_id] = item

        if real_entries == 0 and current != root_path:
            with self.lock:
                self.empty_dirs.append(str(current))

    def status(self):
        with self.lock:
            problem_count = sum(1 for i in self.items if i["is_problem"])
            corrupt_count = sum(1 for i in self.items if i["is_corrupt"])
            hidden_count = sum(1 for i in self.items if i["is_hidden"])
            format_count = sum(1 for i in self.items if i["is_format_issue"])
            image_count = sum(1 for i in self.items if i["kind"] == "image")
            image_problem_count = sum(1 for i in self.items if i["kind"] == "image" and i["is_problem"])
            image_corrupt_count = sum(1 for i in self.items if i["kind"] == "image" and i["is_corrupt"])
            video_count = sum(1 for i in self.items if i["kind"] == "video")
            video_problem_count = sum(1 for i in self.items if i["kind"] == "video" and i["is_problem"])
            video_corrupt_count = sum(1 for i in self.items if i["kind"] == "video" and i["is_corrupt"])
            doc_count = sum(1 for i in self.items if i["kind"] == "document")
            doc_problem_count = sum(1 for i in self.items if i["kind"] == "document" and i["is_problem"])
            doc_corrupt_count = sum(1 for i in self.items if i["kind"] == "document" and i["is_corrupt"])
            archive_count = sum(1 for i in self.items if i["kind"] == "archive")
            audio_count = sum(1 for i in self.items if i["kind"] == "audio")
            other_count = sum(1 for i in self.items if i["kind"] == "other")
            trash_count = sum(1 for i in self.items if "trash_or_recovered" in i["issues"])
            return {
                "scanning": self.scanning,
                "target_path": self.target_path,
                "target_paths": self.target_paths,
                "current_dir": self.current_dir,
                "scanned_files": self.scanned_files,
                "scanned_dirs": self.scanned_dirs,
                "appledouble_skipped": self.appledouble_skipped,
                "empty_dir_count": len(self.empty_dirs),
                "total_media": len(self.items),
                "problem_count": problem_count,
                "corrupt_count": corrupt_count,
                "hidden_count": hidden_count,
                "format_count": format_count,
                "image_count": image_count,
                "image_problem_count": image_problem_count,
                "image_corrupt_count": image_corrupt_count,
                "video_count": video_count,
                "video_problem_count": video_problem_count,
                "video_corrupt_count": video_corrupt_count,
                "doc_count": doc_count,
                "doc_problem_count": doc_problem_count,
                "doc_corrupt_count": doc_corrupt_count,
                "archive_count": archive_count,
                "audio_count": audio_count,
                "other_count": other_count,
                "trash_count": trash_count,
                "errors_count": len(self.errors),
                "errors": self.errors[:20],
                "elapsed": round((self.finished_at or time.time()) - self.started_at, 1) if self.started_at else 0,
            }


SCANNER = ScanManager()
ANALYZER = SmartAnalyzer(CACHE_DIR)
ARCHIVER = ArchiveExecutor()
DIFFSYNC = DiskDiffSyncManager()
COMPRESSOR = VideoCompressorManager()
MASTER_RESCUE = MasterRescueOrganizer()
THREE_WAY = ThreeWayCategoryManager()
FINAL_CHECK = FinalVerificationManager()


class StrictVerifyManager:
    """
    2. Defa Sıkı Kontrol Motoru (Double-Pass Strict Verification).
    Şüpheli/hasarlı (veya seçilen tüm) belge, metin, arşiv, fotoğraf ve videoları
    ikinci kez gerçek okuma / CRC-32 / çözümleme (decode) testinden geçirir.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.cancel_requested = False
        self.total = 0
        self.done = 0
        self.confirmed_ok = 0
        self.confirmed_corrupt = 0
        self.confirmed_inaccessible = 0
        self.current_file = ""

    def start(self, mode="problems"):
        with SCANNER.lock:
            if mode == "all":
                targets = [i["id"] for i in SCANNER.items]
            else:
                targets = [i["id"] for i in SCANNER.items if i["is_problem"]]

        with self.lock:
            if self.running:
                return False, "2. defa sıkı kontrol zaten çalışıyor."
            if not targets:
                return False, "Kontrol edilecek dosya bulunamadı."
            self.running = True
            self.cancel_requested = False
            self.total = len(targets)
            self.done = 0
            self.confirmed_ok = 0
            self.confirmed_corrupt = 0
            self.confirmed_inaccessible = 0
            self.current_file = ""

        t = threading.Thread(target=self._run, args=(targets,), daemon=True)
        t.start()
        return True, f"{len(targets)} dosya 2. defa sıkı kontrole alındı."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def _strict_check_one(self, item):
        p = Path(item["path"])
        if not p.exists():
            return "confirmed_corrupt", "Dosya artık mevcut değil."
        if not os.access(p, os.R_OK):
            return "confirmed_inaccessible", "Okuma izni yok — 'Erişilebilir Yap' ile açılabilir."

        size = item.get("size", 0)
        if size == 0:
            return "confirmed_corrupt", "0 bayt (boş dosya)."

        # 1) Fiziksel tam okuma testi (disk I/O bad-sector kontrolü — ilk/son + 50 MB'a kadar tam okuma)
        try:
            with open(p, "rb") as f:
                first = f.read(8192)
                if first == b"\x00" * len(first):
                    return "confirmed_corrupt", "Dosya başı tamamen sıfırlanmış (0x00)."
                if size <= 50 * 1024 * 1024:
                    while f.read(262144):
                        pass
                else:
                    f.seek(size // 2)
                    f.read(65536)
                    f.seek(max(0, size - 65536))
                    f.read(65536)
        except OSError as e:
            return "confirmed_corrupt", f"Disk okuma (I/O) hatası: {e}"

        kind = item["kind"]
        ext = item["ext"].lower()

        # 2) Türe özel sıkı bütünlük testi
        if kind == "archive" or ext in ZIP_BASED_DOCS:
            if ext == ".zip" or ext in ZIP_BASED_DOCS:
                try:
                    with zipfile.ZipFile(p, "r") as zf:
                        bad = zf.testzip()
                        if bad is not None:
                            return "confirmed_corrupt", f"ZIP/Belge CRC bütünlük hatası: {bad}"
                except Exception as e:
                    return "confirmed_corrupt", f"Arşiv/Belge açılamadı: {e}"
            elif ext in (".tar", ".tgz"):
                try:
                    with tarfile.open(p, "r:*") as tf:
                        tf.getmembers()
                except Exception as e:
                    return "confirmed_corrupt", f"TAR arşivi bozuk: {e}"
            elif ext == ".gz":
                try:
                    with gzip.open(p, "rb") as gf:
                        while gf.read(262144):
                            pass
                except Exception as e:
                    return "confirmed_corrupt", f"GZ arşivi bozuk: {e}"
            elif ext in (".7z", ".rar"):
                if shutil.which("7z"):
                    rc, _, err = run_cmd(["7z", "t", str(p)], timeout=60)
                    if rc != 0:
                        return "confirmed_corrupt", f"7z bütünlük testi başarısız: {err.decode('utf-8', errors='ignore')[-100:]}"

        elif kind == "document":
            if ext == ".pdf":
                try:
                    with open(p, "rb") as f:
                        h = f.read(1024)
                        f.seek(max(0, size - 4096))
                        t = f.read(4096)
                    if not h.lstrip().startswith(b"%PDF-") or b"%%EOF" not in t:
                        return "confirmed_corrupt", "PDF başlık (%PDF-) veya bitiş (%%EOF) eksik."
                except OSError as e:
                    return "confirmed_corrupt", f"PDF okunamadı: {e}"
            elif ext in (".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".yml", ".yaml", ".log"):
                try:
                    raw = p.read_bytes() if size < 20 * 1024 * 1024 else first
                    if b"\x00" in raw:
                        return "confirmed_corrupt", "Metin dosyasında bozuk sıfır bayt (NUL) tespit edildi."
                    if ext == ".json" and size < 20 * 1024 * 1024:
                        json.loads(raw.decode("utf-8"))
                except Exception as e:
                    return "confirmed_corrupt", f"Metin/JSON bozuk: {e}"

        elif kind == "image":
            if shutil.which("sips"):
                rc, out, _ = run_cmd(["sips", "-g", "pixelWidth", str(p)], timeout=10)
                if rc != 0 or b"pixelWidth" not in out:
                    return "confirmed_corrupt", "macOS sips bu fotoğrafı okuyamadı (hasarlı)."
            elif shutil.which("ffmpeg"):
                rc, _, _ = run_cmd(["ffmpeg", "-v", "error", "-i", str(p), "-f", "null", "-"], timeout=15)
                if rc != 0:
                    return "confirmed_corrupt", "ffmpeg fotoğrafı çözümleyemedi (hasarlı)."

        elif kind == "video":
            if shutil.which("ffmpeg"):
                # İlk 3 saniyeyi gerçek decode ederek test et
                rc, _, err = run_cmd(["ffmpeg", "-v", "error", "-i", str(p), "-t", "3", "-f", "null", "-"], timeout=25)
                if rc != 0:
                    return "confirmed_corrupt", f"Video çözümleme hatası: {err.decode('utf-8', errors='ignore')[-120:].strip()}"
            elif shutil.which("ffprobe"):
                rc, _, _ = run_cmd(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)], timeout=15)
                if rc != 0:
                    return "confirmed_corrupt", "ffprobe videoyu okuyamadı (hasarlı)."
            elif "corrupt_video" in item["issues"] or "corrupt_header" in item["issues"]:
                return "confirmed_corrupt", "Video başlığı veya moov bloğu hasarlı."

        # İçerik sağlam! Peki izin / gizlilik / yazılabilirlik sorunu var mı?
        if item["is_hidden"] or "not_writable" in item["issues"] or "locked" in item["issues"]:
            return "confirmed_inaccessible", "İçerik sağlam ama gizli/kilitli/salt-okunur — 'Erişilebilir Yap' ile açılır."

        return "confirmed_ok", "2. sıkı kontrolde sağlam ve açılabilir doğrulandı."

    def _run(self, target_ids):
        try:
            for fid in target_ids:
                if self.cancel_requested:
                    break
                item = SCANNER.items_by_id.get(fid)
                if not item:
                    with self.lock:
                        self.done += 1
                    continue
                with self.lock:
                    self.current_file = item["name"]

                v_status, v_detail = self._strict_check_one(item)
                with SCANNER.lock:
                    item["verify_status"] = v_status
                    item["verify_detail"] = v_detail
                    if v_status == "confirmed_corrupt":
                        item["is_corrupt"] = True
                        item["is_problem"] = True
                    elif v_status == "confirmed_ok":
                        # 2. sıkı kontrolde tamamen sağlam çıktıysa yanlış pozitif hasar bayrağını temizle
                        item["issues"] = [x for x in item["issues"] if x not in ("corrupt_header", "corrupt_video", "corrupt_image", "corrupt_document", "corrupt_archive")]
                        item["is_corrupt"] = False
                        item["is_problem"] = item["is_hidden"] or item["is_format_issue"]

                with self.lock:
                    if v_status == "confirmed_ok":
                        self.confirmed_ok += 1
                    elif v_status == "confirmed_corrupt":
                        self.confirmed_corrupt += 1
                    else:
                        self.confirmed_inaccessible += 1
                    self.done += 1
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""

    def status(self):
        with self.lock:
            return {
                "running": self.running,
                "total": self.total,
                "done": self.done,
                "confirmed_ok": self.confirmed_ok,
                "confirmed_corrupt": self.confirmed_corrupt,
                "confirmed_inaccessible": self.confirmed_inaccessible,
                "current_file": self.current_file,
            }


VERIFIER = StrictVerifyManager()


def make_items_accessible(item_ids):
    """
    Tüm belge, arşiv, fotoğraf ve videoları okunabilir + kayıt edilebilir (yazılabilir)
    ve Finder'da görünür/erişilebilir hale getirir.
    """
    results = {"fixed": 0, "failed": 0, "messages": []}
    fixed_dirs = set()

    for fid in item_ids:
        item = SCANNER.items_by_id.get(fid)
        if not item:
            continue
        p = Path(item["path"])
        if not p.exists():
            results["failed"] += 1
            continue

        # Üst klasörlerin erişilebilir (nohidden, nouchg, u+rwx) olduğundan emin ol
        parent = p.parent
        if str(parent) not in fixed_dirs:
            fixed_dirs.add(str(parent))
            if IS_MAC:
                run_cmd(["chflags", "nohidden,nouchg", str(parent)], timeout=5)
                try:
                    os.chmod(parent, os.stat(parent).st_mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
                except OSError:
                    pass

        ok = True
        if IS_MAC:
            rc1, _, err1 = run_cmd(["chflags", "nohidden,nouchg", str(p)], timeout=5)
            run_cmd(["xattr", "-d", "com.apple.FinderInfo", str(p)], timeout=5)
            run_cmd(["xattr", "-d", "com.apple.quarantine", str(p)], timeout=5)
            try:
                os.chmod(p, os.stat(p).st_mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
            except OSError as e:
                ok = False
                results["messages"].append(f"{p.name}: İzin değiştirilemedi ({e})")
            if rc1 != 0:
                err_txt = err1.decode("utf-8", errors="ignore").strip()
                if "Read-only" in err_txt:
                    ok = False
                    results["messages"].append(f"{p.name}: Salt-okunur disk.")
        else:
            try:
                os.chmod(p, os.stat(p).st_mode | stat.S_IREAD | stat.S_IWRITE)
            except OSError:
                ok = False

        if ok:
            # Nokta ile gizlenmiş veya uzantısı eksik/yanlış olan dosyaların adını da yerinde düzelt
            new_name = p.name.lstrip(".") if (p.name.startswith(".") and not p.name.startswith("._")) else p.name
            real_ext = (item.get("ext") or "").lower()
            if ("extension_missing" in item["issues"] or "extension_mismatch" in item["issues"]) and real_ext:
                stem = Path(new_name).stem or f"dosya_{fid}"
                new_name = f"{stem}{real_ext}"
            if new_name and new_name != p.name:
                cand_p = p.with_name(new_name)
                c = 1
                while cand_p.exists():
                    cand_p = p.with_name(f"{Path(new_name).stem}_{c}{Path(new_name).suffix}")
                    c += 1
                try:
                    p.rename(cand_p)
                    item["path"] = str(cand_p)
                    item["name"] = cand_p.name
                    item["issues"] = [x for x in item["issues"] if x not in ("hidden_dot", "extension_missing", "extension_mismatch")]
                except OSError:
                    pass

            results["fixed"] += 1
            item["issues"] = [
                x for x in item["issues"]
                if x not in ("hidden_flag", "finder_info_corrupt", "locked", "quarantine", "not_writable", "permission_denied")
            ]
            item["is_hidden"] = any(x in item["issues"] for x in ("hidden_dot", "trash_or_recovered"))
            item["is_format_issue"] = any(x in item["issues"] for x in ("codec_incompatible", "format_needs_convert", "extension_missing", "extension_mismatch"))
            item["is_problem"] = item["is_corrupt"] or item["is_hidden"] or item["is_format_issue"]
            if item.get("verify_status") == "confirmed_inaccessible":
                item["verify_status"] = "confirmed_ok"
                item["verify_detail"] = "Erişilebilir ve yazılabilir yapıldı."
        else:
            results["failed"] += 1

    return results


class ExtractManager:
    """Açılmayan/görünmeyen foto ve videoları arka planda canlı ilerlemeyle dışarı çıkartır."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.cancel_requested = False
        self.total = 0
        self.done = 0
        self.copied = 0
        self.converted = 0
        self.failed = 0
        self.current_file = ""
        self.dest_dir = ""
        self.messages = []

    def start(self, item_ids, dest_dir_str=None, profile="universal", force_convert=False):
        with self.lock:
            if self.running:
                return False, "Zaten devam eden bir çıkartma işlemi var."
            if not item_ids:
                return False, "Çıkartılacak dosya bulunamadı."
            dest_root = Path(dest_dir_str).expanduser() if dest_dir_str else (DEFAULT_RESCUE_DIR / "Cikartilan_Medyalar")
            dest_root.mkdir(parents=True, exist_ok=True)

            self.running = True
            self.cancel_requested = False
            self.total = len(item_ids)
            self.done = 0
            self.copied = 0
            self.converted = 0
            self.failed = 0
            self.current_file = ""
            self.dest_dir = str(dest_root)
            self.messages = []

        t = threading.Thread(
            target=self._run,
            args=(list(item_ids), str(dest_root), profile, force_convert),
            daemon=True,
        )
        t.start()
        return True, "Çıkartma başlatıldı."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def _run(self, item_ids, dest_dir_str, profile, force_convert):
        try:
            for fid in item_ids:
                if self.cancel_requested:
                    break
                item = SCANNER.items_by_id.get(fid)
                if not item:
                    with self.lock:
                        self.done += 1
                    continue

                with self.lock:
                    self.current_file = item["name"]

                if "empty_file" in item["issues"] or "zeroed_file" in item["issues"]:
                    with self.lock:
                        self.failed += 1
                        self.done += 1
                        reason = "0 bayt (boş)" if "empty_file" in item["issues"] else "tamamen sıfırlanmış (0x00 - veri yok)"
                        self.messages.append(f"{item['name']}: {reason}, kurtarılamaz.")
                    continue

                # Format sorunu veya hasar varsa ya da kullanıcı dönüştürme profili seçtiyse onar/dönüştür;
                # aksi halde (sadece gizli ama sağlam JPG/MP4 ise) kayıpsız & hızlı kopyala!
                needs_convert = (
                    force_convert
                    or item["is_format_issue"]
                    or item["is_corrupt"]
                    or profile in ("editing", "png")
                )

                if needs_convert:
                    res = convert_items_to_mac_format([fid], dest_dir_str, profile=profile)
                    with self.lock:
                        self.converted += res["converted"]
                        self.failed += res["failed"]
                        self.messages.extend(res["messages"])
                        self.done += 1
                else:
                    res = rescue_items_to_mac([fid], dest_dir_str)
                    with self.lock:
                        self.copied += res["copied"]
                        self.failed += res["failed"]
                        self.messages.extend(res["messages"])
                        self.done += 1
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""

    def status(self):
        with self.lock:
            return {
                "running": self.running,
                "total": self.total,
                "done": self.done,
                "copied": self.copied,
                "converted": self.converted,
                "failed": self.failed,
                "current_file": self.current_file,
                "dest_dir": self.dest_dir,
                "messages": self.messages[:25],
            }


EXTRACTOR = ExtractManager()


def generate_thumbnail(item):
    """Fotoğraf veya video için önbellekli küçük resim (JPG/PNG) üretir."""
    file_path = Path(item["path"])
    if not file_path.exists():
        return None

    ext = item["ext"].lower()
    # Tarayıcının doğrudan hızlıca gösterebildiği küçük fotoğrafları doğrudan ver
    if item["kind"] == "image" and ext in NATIVE_IMAGE_EXTS and item["size"] < 3 * 1024 * 1024:
        return file_path

    thumb_path = CACHE_DIR / f"{item['id']}.jpg"
    if thumb_path.exists() and thumb_path.stat().st_size > 0:
        return thumb_path

    # 1. Fotoğraf: macOS yerleşik sips ile hızlı dönüştürme (HEIC, RAW, TIFF, büyük JPG/PNG)
    if item["kind"] == "image":
        if shutil.which("sips"):
            rc, _, _ = run_cmd(
                ["sips", "-s", "format", "jpeg", "-Z", "480", str(file_path), "--out", str(thumb_path)],
                timeout=12,
            )
            if rc == 0 and thumb_path.exists() and thumb_path.stat().st_size > 0:
                return thumb_path
        if ext in NATIVE_IMAGE_EXTS:
            return file_path

    # 2. Video: ffmpeg varsa 1. saniyeden kare al
    if item["kind"] == "video" and shutil.which("ffmpeg"):
        rc, _, _ = run_cmd(
            [
                "ffmpeg", "-y", "-ss", "00:00:01", "-i", str(file_path),
                "-frames:v", "1", "-vf", "scale=480:-1", "-q:v", "5", str(thumb_path),
            ],
            timeout=15,
        )
        if rc == 0 and thumb_path.exists() and thumb_path.stat().st_size > 0:
            return thumb_path

    # 3. Fallback: macOS yerleşik QuickLook (qlmanage -t)
    if shutil.which("qlmanage"):
        ql_out_dir = CACHE_DIR / "ql"
        ql_out_dir.mkdir(exist_ok=True)
        rc, _, _ = run_cmd(
            ["qlmanage", "-t", "-s", "480", "-o", str(ql_out_dir), str(file_path)],
            timeout=10,
        )
        candidate = ql_out_dir / f"{file_path.name}.png"
        if rc == 0 and candidate.exists() and candidate.stat().st_size > 0:
            return candidate

    return None


def unhide_and_fix_items(item_ids):
    """Seçili dosyaların (ve üst gizli klasörlerinin) gizli bayraklarını ve bozuk FinderInfo'sunu temizler."""
    results = {"fixed": 0, "failed": 0, "messages": []}
    fixed_parents = set()

    for fid in item_ids:
        item = SCANNER.items_by_id.get(fid)
        if not item:
            continue
        p = Path(item["path"])
        if not p.exists():
            results["failed"] += 1
            results["messages"].append(f"Bulunamadı: {p.name}")
            continue

        # Üst klasörlerde hidden flag varsa onları da aç (kök dizine kadar)
        root = Path(SCANNER.target_path)
        parent = p.parent
        while parent != root and str(parent).startswith(str(root)):
            if str(parent) not in fixed_parents:
                if IS_MAC:
                    run_cmd(["chflags", "nohidden", str(parent)], timeout=5)
                fixed_parents.add(str(parent))
            parent = parent.parent

        ok = True
        if IS_MAC:
            rc1, _, err1 = run_cmd(["chflags", "nohidden,nouchg", str(p)], timeout=5)
            # Bozuk FinderInfo ve quarantine özniteliklerini temizle
            run_cmd(["xattr", "-d", "com.apple.FinderInfo", str(p)], timeout=5)
            run_cmd(["xattr", "-d", "com.apple.quarantine", str(p)], timeout=5)
            if rc1 != 0:
                err_txt = err1.decode("utf-8", errors="ignore").strip()
                if "Read-only file system" in err_txt:
                    ok = False
                    results["messages"].append(
                        f"Salt-okunur disk (NTFS olabilir): {p.name} — Lütfen 'Mac'e Kurtar' butonunu kullanın."
                    )
                else:
                    ok = False
                    results["messages"].append(f"{p.name}: {err_txt or 'İşlem başarısız'}")
            try:
                os.chmod(p, os.stat(p).st_mode | stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            except OSError:
                pass

            # Dosya adı nokta ile başlıyorsa (örn. .foto.jpg), Finder'da görünmesi için baştaki noktayı kaldır
            if ok and p.name.startswith(".") and not p.name.startswith("._"):
                new_name = p.name.lstrip(".")
                if new_name:
                    new_path = p.with_name(new_name)
                    if not new_path.exists():
                        try:
                            p.rename(new_path)
                            item["path"] = str(new_path)
                            item["name"] = new_name
                        except OSError as e:
                            results["messages"].append(f"Yeniden adlandırılamadı ({p.name}): {e}")
        else:
            # Windows/Linux test modu
            ok = True

        if ok:
            results["fixed"] += 1
            item["issues"] = [
                x for x in item["issues"]
                if x not in ("hidden_flag", "finder_info_corrupt", "locked", "quarantine", "hidden_dot")
            ]
            item["is_hidden"] = "trash_or_recovered" in item["issues"]
        else:
            results["failed"] += 1

    return results


def rescue_items_to_mac(item_ids, dest_dir_str=None):
    """Seçili dosyaları güvenli şekilde Mac'te bir klasöre temiz özniteliklerle kopyalar (NTFS'te de çalışır)."""
    dest_root = Path(dest_dir_str).expanduser() if dest_dir_str else DEFAULT_RESCUE_DIR
    dest_root.mkdir(parents=True, exist_ok=True)

    results = {"copied": 0, "failed": 0, "dest_dir": str(dest_root), "messages": []}

    for fid in item_ids:
        item = SCANNER.items_by_id.get(fid)
        if not item:
            continue
        src = Path(item["path"])
        if not src.exists():
            results["failed"] += 1
            continue

        # Temiz dosya adı (baştaki noktayı kaldır, eksik uzantıyı ekle)
        clean_name = src.name.lstrip(".") or f"medya_{fid}"
        if "extension_missing" in item["issues"] and not clean_name.lower().endswith(item["ext"]):
            clean_name += item["ext"]

        # Video ve resimler aynı klasörde kurtarılır
        out_dir = dest_root
        out_dir.mkdir(parents=True, exist_ok=True)

        dst = out_dir / clean_name
        counter = 1
        while dst.exists():
            dst = out_dir / f"{dst.stem}_{counter}{dst.suffix}"
            counter += 1

        try:
            # Sadece içeriği kopyala (copyfile xattr/hidden flag'i taşımaz — temiz kurtarma!)
            shutil.copyfile(src, dst)
            try:
                st = src.stat()
                os.utime(dst, (st.st_atime, st.st_mtime))
            except OSError:
                pass
            results["copied"] += 1
        except Exception as e:
            results["failed"] += 1
            results["messages"].append(f"{src.name}: {e}")

    return results


def convert_items_to_mac_format(item_ids, dest_dir_str=None, profile="universal"):
    """
    Seçili fotoğraf ve videoları tüm güncel programlarla (QuickTime, Fotoğraflar,
    Windows, iPhone, Premiere Pro, DaVinci Resolve, Final Cut Pro, WhatsApp)
    %100 uyumlu formatlara dönüştürür.

    Profiller:
      - universal : Fotoğraf -> sRGB JPG (%92), Video -> H.264 (yuv420p, avc1) + AAC 48kHz MP4 (faststart)
      - remux     : Video zaten uyumluysa yeniden kodlamadan saniyeler içinde MP4'e paketler (olmazsa universal'e düşer)
      - editing   : Kurgu programları (Premiere / DaVinci / Final Cut) için ProRes 422 MOV + Kayıpsız PNG
      - png       : Fotoğraflar kayıpsız PNG, videolar Evrensel MP4
    """
    dest_root = Path(dest_dir_str).expanduser() if dest_dir_str else (DEFAULT_RESCUE_DIR / "Disa_Aktarilanlar")
    dest_root.mkdir(parents=True, exist_ok=True)

    has_ffmpeg = shutil.which("ffmpeg") is not None
    has_sips = shutil.which("sips") is not None

    # Apple Silicon (VideoToolbox) GPU hızlandırma desteğini bir kez kontrol et
    use_videotoolbox = False
    if IS_MAC and has_ffmpeg:
        rc_enc, out_enc, _ = run_cmd(["ffmpeg", "-hide_banner", "-encoders"], timeout=5)
        if rc_enc == 0 and b"h264_videotoolbox" in out_enc:
            use_videotoolbox = True

    results = {"converted": 0, "failed": 0, "dest_dir": str(dest_root), "profile": profile, "messages": []}

    def preserve_mtime(src_p: Path, dst_p: Path):
        try:
            st = src_p.stat()
            os.utime(dst_p, (st.st_atime, st.st_mtime))
        except OSError:
            pass

    for fid in item_ids:
        item = SCANNER.items_by_id.get(fid)
        if not item:
            continue
        src = Path(item["path"])
        if not src.exists():
            results["failed"] += 1
            continue

        clean_stem = src.stem.lstrip(".") or f"medya_{fid}"

        if item["kind"] == "image":
            out_dir = dest_root
            out_dir.mkdir(parents=True, exist_ok=True)
            want_png = profile in ("editing", "png")
            out_ext = ".png" if want_png else ".jpg"
            sips_fmt = "png" if want_png else "jpeg"
            out_file = out_dir / f"{clean_stem}{out_ext}"
            c = 1
            while out_file.exists():
                out_file = out_dir / f"{clean_stem}_{c}{out_ext}"
                c += 1

            ok_img = False
            last_img_err = ""
            if has_sips:
                cmd = ["sips", "-s", "format", sips_fmt]
                if not want_png:
                    cmd += ["-s", "formatOptions", "92"]
                cmd += [str(src), "--out", str(out_file)]
                rc, _, err = run_cmd(cmd, timeout=30)
                if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                    ok_img = True
                else:
                    last_img_err = err.decode("utf-8", errors="ignore").strip()

            # sips başarısız olduysa (hasarlı EXIF/başlık vb.) ffmpeg hata-toleranslı kurtarma dene
            if not ok_img and has_ffmpeg:
                cmd = ["ffmpeg", "-y", "-err_detect", "ignore_err", "-i", str(src)]
                if not want_png:
                    cmd += ["-q:v", "2"]
                cmd.append(str(out_file))
                rc, _, err = run_cmd(cmd, timeout=30)
                if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                    ok_img = True
                else:
                    last_img_err = err.decode("utf-8", errors="ignore")[-160:].strip()

            if ok_img:
                preserve_mtime(src, out_file)
                results["converted"] += 1
            else:
                results["failed"] += 1
                results["messages"].append(f"{src.name}: {last_img_err or 'Fotoğraf onarılamadı/dönüştürülemedi.'}")

        elif item["kind"] == "video":
            out_dir = dest_root
            out_dir.mkdir(parents=True, exist_ok=True)
            out_ext = ".mov" if profile == "editing" else ".mp4"
            out_file = out_dir / f"{clean_stem}{out_ext}"
            c = 1
            while out_file.exists():
                out_file = out_dir / f"{clean_stem}_{c}{out_ext}"
                c += 1

            if not has_ffmpeg:
                results["failed"] += 1
                results["messages"].append(
                    f"{src.name}: Video dışa aktarma (MKV/AVI/WMV -> MP4/MOV) için Terminal'de 'brew install ffmpeg' kurmanız gerekir."
                )
                continue

            ok = False
            last_err = ""

            # 1) Hızlı Remux seçeneği (yeniden kodlama yapmadan saniyeler içinde MP4'e paketle)
            if profile == "remux":
                rc, _, err = run_cmd(
                    [
                        "ffmpeg", "-y", "-i", str(src),
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                        "-tag:v", "avc1", "-movflags", "+faststart",
                        str(out_file),
                    ],
                    timeout=300,
                )
                if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                    ok = True
                else:
                    # Remux uyumlu değilse temizleyip Evrensel MP4'e düş
                    if out_file.exists():
                        try:
                            out_file.unlink()
                        except OSError:
                            pass

            # 2) Kurgu (Premiere / DaVinci / Final Cut) için ProRes 422 MOV
            if not ok and profile == "editing":
                rc, _, err = run_cmd(
                    [
                        "ffmpeg", "-y", "-i", str(src),
                        "-c:v", "prores_ks", "-profile:v", "2", "-pix_fmt", "yuv422p10le",
                        "-c:a", "pcm_s16le", "-ar", "48000",
                        str(out_file),
                    ],
                    timeout=900,
                )
                if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                    ok = True
                else:
                    last_err = err.decode("utf-8", errors="ignore")[-200:]

            # 3) Evrensel MP4 (H.264 yuv420p avc1 + AAC 48kHz + faststart) — hata toleranslı onarım bayraklarıyla
            repair_in = ["-err_detect", "ignore_err", "-fflags", "+genpts+igndts+discardcorrupt"]
            if not ok and profile != "editing":
                if use_videotoolbox:
                    # Apple Silicon GPU ile 5-10x daha hızlı dönüştürme + hasarlı kareleri atlama
                    rc, _, err = run_cmd(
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
                    rc, _, err = run_cmd(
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
                    else:
                        last_err = err.decode("utf-8", errors="ignore")[-200:]

            if ok:
                preserve_mtime(src, out_file)
                results["converted"] += 1
            else:
                results["failed"] += 1
                results["messages"].append(f"{src.name}: {last_err or 'Dönüştürme başarısız'}")

    return results


class AppHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Terminal çıktısını temiz tut
        pass

    def _send_json(self, data, status=HTTPStatus.OK):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_static(self, rel_path: str):
        target = (UI_DIR / rel_path).resolve()
        if not str(target).startswith(str(UI_DIR.resolve())) or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_file_with_range(self, file_path: Path, force_ctype=None):
        if not file_path.exists() or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        file_size = file_path.stat().st_size
        ctype = force_ctype or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        range_header = self.headers.get("Range")

        if range_header and range_header.startswith("bytes="):
            try:
                byte_range = range_header.replace("bytes=", "").split(",")[0].strip()
                start_str, end_str = byte_range.split("-")
                start = int(start_str) if start_str else 0
                end = int(end_str) if end_str else file_size - 1
                end = min(end, file_size - 1)
                if start > end or start >= file_size:
                    self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    return
                length = end - start + 1
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                with open(file_path, "rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                return
            except Exception:
                pass

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(file_size))
        self.end_headers()
        with open(file_path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except BrokenPipeError:
                    break

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            return self._serve_static("index.html")
        if path.startswith("/ui/"):
            return self._serve_static(path[4:])

        if path == "/api/disks":
            return self._send_json({
                "disks": list_external_disks(),
                "quick_folders": list_quick_folders(),
                "tools": check_available_tools(),
            })

        if path == "/api/scan/status":
            return self._send_json(SCANNER.status())

        if path == "/api/verify/status":
            return self._send_json(VERIFIER.status())

        if path == "/api/extract/status":
            return self._send_json(EXTRACTOR.status())

        if path == "/api/organize/status":
            return self._send_json(ANALYZER.status())

        if path == "/api/organize/plan":
            plan = ANALYZER.get_plan()
            if not plan:
                return self._send_json({"has_plan": False})
            return self._send_json({
                "has_plan": True,
                "summary": plan["summary"],
                "years": plan["years"],
                "clusters": plan["clusters"],
                "exact_groups": plan["exact_groups"],
                "similar_groups": plan["similar_groups"],
                "similar_video_groups": plan.get("similar_video_groups", []),
                "quality_issues": plan.get("quality_issues", []),
                "screenshot_ids": plan.get("screenshot_ids", []),
                "live_pairs": plan.get("live_pairs", []),
                "raw_pairs": plan.get("raw_pairs", []),
                "duplicate_folders": plan["duplicate_folders"],
                "empty_dirs": plan["empty_dirs"],
                "auto_fix_candidates": plan["auto_fix_candidates"],
                "to_delete_map": plan["to_delete_map"],
            })

        if path == "/api/organize/checkpoint":
            dest_dir = qs.get("dest_dir", [""])[0]
            return self._send_json(ArchiveExecutor.inspect_checkpoint(dest_dir))

        if path == "/api/organize/exec/status":
            return self._send_json(ARCHIVER.status())

        if path == "/api/diff/status":
            return self._send_json(DIFFSYNC.status())

        if path == "/api/compress/status":
            return self._send_json(COMPRESSOR.status())

        if path == "/api/master-rescue/status":
            return self._send_json(MASTER_RESCUE.status())

        if path == "/api/threeway/status":
            return self._send_json(THREE_WAY.status())

        if path == "/api/final-check/status":
            return self._send_json(FINAL_CHECK.status())

        if path == "/api/compress/candidates":
            with SCANNER.lock:
                vids = [
                    {
                        "id": i["id"],
                        "name": i["name"],
                        "rel_path": i["rel_path"],
                        "path": i["path"],
                        "ext": i["ext"],
                        "size": i["size"],
                    }
                    for i in SCANNER.items
                    if i["kind"] == "video" and i.get("size", 0) > 0 and not i.get("is_corrupt")
                ]
            vids.sort(key=lambda x: x["size"], reverse=True)
            total_bytes = sum(v["size"] for v in vids)
            return self._send_json({"videos": vids, "total_count": len(vids), "total_bytes": total_bytes})

        if path == "/api/spacemap":
            with SCANNER.lock:
                items_copy = list(SCANNER.items)
            return self._send_json(compute_disk_space_map(items_copy))

        if path == "/api/items":
            flt = qs.get("filter", ["problem"])[0]
            q = qs.get("q", [""])[0].strip().lower()
            sort_by = qs.get("sort", ["default"])[0]
            offset = int(qs.get("offset", ["0"])[0])
            limit = min(int(qs.get("limit", ["120"])[0]), 500)

            with SCANNER.lock:
                items = list(SCANNER.items)

            if flt == "problem":
                items = [i for i in items if i["is_problem"]]
            elif flt == "corrupt":
                items = [i for i in items if i["is_corrupt"]]
            elif flt == "hidden":
                items = [i for i in items if i["is_hidden"]]
            elif flt == "format":
                items = [i for i in items if i["is_format_issue"]]
            elif flt == "image":
                items = [i for i in items if i["kind"] == "image"]
            elif flt == "video":
                items = [i for i in items if i["kind"] == "video"]
            elif flt == "document":
                items = [i for i in items if i["kind"] == "document"]
            elif flt == "archive":
                items = [i for i in items if i["kind"] == "archive"]
            elif flt == "audio":
                items = [i for i in items if i["kind"] == "audio"]
            elif flt == "other":
                items = [i for i in items if i["kind"] == "other"]
            elif flt == "trash":
                items = [i for i in items if "trash_or_recovered" in i["issues"]]

            if q:
                items = [
                    i for i in items
                    if q in i["name"].lower()
                    or q in i["rel_path"].lower()
                    or q in (i.get("place") or "").lower()
                    or q in (i.get("date_str") or "").lower()
                ]

            if sort_by == "date_desc":
                items.sort(key=lambda i: i.get("capture_ts") or i.get("mtime") or 0, reverse=True)
            elif sort_by == "date_asc":
                items.sort(key=lambda i: (0 if (i.get("capture_ts") or i.get("mtime")) else 1, i.get("capture_ts") or i.get("mtime") or 0))
            elif sort_by == "year_desc":
                items.sort(key=lambda i: (i.get("year") or 0, i.get("capture_ts") or 0), reverse=True)
            elif sort_by == "place_asc":
                items.sort(key=lambda i: (0 if i.get("place") else 1, (i.get("place") or "").lower(), -(i.get("capture_ts") or 0)))
            elif sort_by == "problem_first":
                items.sort(key=lambda i: (1 if i.get("is_corrupt") else 0, 1 if i.get("is_problem") else 0, i.get("size") or 0), reverse=True)
            elif sort_by == "size_desc":
                items.sort(key=lambda i: i.get("size") or 0, reverse=True)
            elif sort_by == "name_asc":
                items.sort(key=lambda i: i["name"].lower())

            total = len(items)
            page = items[offset: offset + limit]
            return self._send_json({"total": total, "offset": offset, "items": page})

        if path == "/api/item":
            fid = qs.get("id", [""])[0]
            item = SCANNER.items_by_id.get(fid)
            if not item:
                plan = ANALYZER.get_plan()
                if plan:
                    item = plan["items_snapshot"].get(fid)
            if not item:
                return self._send_json({"error": "Bulunamadı"}, HTTPStatus.NOT_FOUND)
            return self._send_json(item)

        if path == "/api/thumb":
            fid = qs.get("id", [""])[0]
            item = SCANNER.items_by_id.get(fid)
            if not item:
                return self.send_error(HTTPStatus.NOT_FOUND)
            thumb = generate_thumbnail(item)
            if thumb and thumb.exists():
                return self._serve_file_with_range(thumb)
            return self.send_error(HTTPStatus.NOT_FOUND)

        if path == "/api/media":
            fid = qs.get("id", [""])[0]
            item = SCANNER.items_by_id.get(fid)
            if not item:
                return self.send_error(HTTPStatus.NOT_FOUND)
            p = Path(item["path"])
            # HEIC/RAW/TIFF fotoğrafı büyük önizlemede Mac sips ile JPEG olarak sun
            if item["kind"] == "image" and item["ext"] in CONVERT_IMAGE_EXTS:
                preview = CACHE_DIR / f"{fid}_full.jpg"
                if not preview.exists() and shutil.which("sips"):
                    run_cmd(["sips", "-s", "format", "jpeg", "-Z", "1600", str(p), "--out", str(preview)], timeout=20)
                if preview.exists():
                    return self._serve_file_with_range(preview, force_ctype="image/jpeg")
            return self._serve_file_with_range(p)

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()
        except Exception:
            return self._send_json({"error": "Geçersiz JSON"}, HTTPStatus.BAD_REQUEST)

        if path == "/api/pick-folder":
            single = bool(body.get("single", False))
            prompt_text = body.get("prompt")
            picked = pick_folders_native(single=single, prompt_text=prompt_text)
            return self._send_json({"ok": True, "paths": picked})

        if path == "/api/scan/start":
            full_sys = bool(body.get("full_system"))
            if full_sys:
                paths = get_full_system_user_paths()
            else:
                paths = body.get("paths")
                if not paths:
                    single = body.get("path", "").strip()
                    paths = [single] if single else []
            deep_verify = bool(body.get("deep_verify", False))
            ok, msg = SCANNER.start_scan(paths, deep_verify=deep_verify, include_other=(not full_sys))
            return self._send_json({"ok": ok, "message": msg, "paths": paths}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/organize/analyze":
            sensitivity = body.get("sensitivity", "balanced")
            isolate_corrupt = bool(body.get("isolate_corrupt", True))
            with SCANNER.lock:
                items_copy = list(SCANNER.items)
                empty_dirs_copy = list(SCANNER.empty_dirs)
                roots_copy = list(SCANNER.target_paths)
            ok, msg = ANALYZER.start(
                items_copy,
                empty_dirs=empty_dirs_copy,
                scanned_roots=roots_copy,
                sensitivity=sensitivity,
                isolate_corrupt=isolate_corrupt,
            )
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/organize/analyze/cancel":
            ANALYZER.cancel()
            return self._send_json({"ok": True})

        if path == "/api/organize/execute":
            plan = ANALYZER.get_plan()
            ok, msg = ARCHIVER.start(plan, body)
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/organize/execute/cancel":
            ARCHIVER.cancel()
            return self._send_json({"ok": True})

        if path == "/api/organize/undo":
            res = ARCHIVER.undo_last_move()
            return self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)

        if path == "/api/diff/compare":
            ok, msg = DIFFSYNC.start_compare(body.get("path_a", ""), body.get("path_b", ""))
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/diff/sync":
            direction = body.get("direction", "a_to_b")
            verify = bool(body.get("verify_sha256", True))
            ok, msg = DIFFSYNC.start_sync(direction=direction, verify_sha256=verify)
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/diff/cancel":
            DIFFSYNC.cancel()
            return self._send_json({"ok": True})

        if path == "/api/health/analyze":
            target = body.get("path", "").strip() or SCANNER.target_path
            with SCANNER.lock:
                items_copy = list(SCANNER.items)
                errs_copy = list(SCANNER.errors)
            res = analyze_ssd_health(target, items_copy, errs_copy)
            return self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)

        if path == "/api/compress/start":
            ids = set(body.get("ids") or [])
            with SCANNER.lock:
                if body.get("all_videos") or not ids:
                    vids = [i for i in SCANNER.items if i["kind"] == "video" and i.get("size", 0) > 0 and not i.get("is_corrupt")]
                else:
                    vids = [i for i in SCANNER.items if i["id"] in ids]
            ok, msg = COMPRESSOR.start(vids, body)
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/compress/cancel":
            COMPRESSOR.cancel()
            return self._send_json({"ok": True})

        if path == "/api/photos/export":
            archive_dir = body.get("archive_dir", "").strip()
            res = export_to_apple_photos(archive_dir)
            return self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)

        if path == "/api/master-rescue/start":
            scope = body.get("scope", "all")  # all | problems | corrupt | media | selected
            sel_ids = set(body.get("ids") or [])
            with SCANNER.lock:
                all_items = list(SCANNER.items)
                roots_copy = list(SCANNER.target_paths)
            if scope == "problems":
                targets = [i for i in all_items if i["is_problem"]]
            elif scope == "corrupt":
                targets = [i for i in all_items if i["is_corrupt"]]
            elif scope == "media":
                targets = [i for i in all_items if i["kind"] in ("image", "video")]
            elif scope == "selected":
                targets = [i for i in all_items if i["id"] in sel_ids]
            else:
                targets = all_items
            ok, msg = MASTER_RESCUE.start(targets, roots_copy, body)
            return self._send_json({"ok": ok, "message": msg, "count": len(targets)}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/master-rescue/cancel":
            MASTER_RESCUE.cancel()
            return self._send_json({"ok": True})

        if path == "/api/threeway/start":
            cat = body.get("category", "all_three")
            with SCANNER.lock:
                items_copy = list(SCANNER.items)
                roots_copy = list(SCANNER.target_paths)
            ok, msg = THREE_WAY.start(cat, items_copy, roots_copy, body)
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/threeway/cancel":
            THREE_WAY.cancel()
            return self._send_json({"ok": True})

        if path == "/api/final-check/start":
            base_dir = (body.get("base_dir") or "").strip() or THREE_WAY.base_dir
            ok, msg = FINAL_CHECK.start(base_dir)
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/final-check/cancel":
            FINAL_CHECK.cancel()
            return self._send_json({"ok": True})

        if path == "/api/verify/start":
            mode = body.get("mode", "problems")  # problems | all
            ok, msg = VERIFIER.start(mode=mode)
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/verify/cancel":
            VERIFIER.cancel()
            return self._send_json({"ok": True})

        if path == "/api/make-accessible":
            ids = body.get("ids", [])
            if body.get("all_items"):
                with SCANNER.lock:
                    ids = [i["id"] for i in SCANNER.items if i["is_hidden"] or "not_writable" in i["issues"] or "locked" in i["issues"] or "quarantine" in i["issues"] or "permission_denied" in i["issues"]]
                # Hiç işaretli yoksa tüm tarananları garanti erişilebilir yap
                if not ids:
                    with SCANNER.lock:
                        ids = [i["id"] for i in SCANNER.items]
            res = make_items_accessible(ids)
            return self._send_json(res)

        if path == "/api/scan/cancel":
            SCANNER.cancel()
            return self._send_json({"ok": True})

        if path == "/api/unhide":
            ids = body.get("ids", [])
            if body.get("all_hidden"):
                with SCANNER.lock:
                    ids = [i["id"] for i in SCANNER.items if i["is_hidden"]]
            res = unhide_and_fix_items(ids)
            return self._send_json(res)

        if path == "/api/rescue":
            ids = body.get("ids", [])
            if body.get("all_hidden"):
                with SCANNER.lock:
                    ids = [i["id"] for i in SCANNER.items if i["is_hidden"]]
            dest = body.get("dest_dir")
            res = rescue_items_to_mac(ids, dest)
            return self._send_json(res)

        if path == "/api/convert":
            ids = body.get("ids", [])
            dest = body.get("dest_dir")
            profile = body.get("profile", "universal")
            res = convert_items_to_mac_format(ids, dest, profile=profile)
            return self._send_json(res)

        if path == "/api/extract/start":
            ids = body.get("ids", [])
            if body.get("all_problems"):
                with SCANNER.lock:
                    ids = [i["id"] for i in SCANNER.items if i["is_problem"]]
            dest = body.get("dest_dir")
            profile = body.get("profile", "universal")
            force_convert = bool(body.get("force_convert", False))
            ok, msg = EXTRACTOR.start(ids, dest, profile=profile, force_convert=force_convert)
            return self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)

        if path == "/api/extract/cancel":
            EXTRACTOR.cancel()
            return self._send_json({"ok": True})

        if path == "/api/open":
            fid = body.get("id", "")
            mode = body.get("mode", "reveal")  # reveal | play | vlc | iina | dir
            if mode == "dir":
                target_dir = body.get("path", str(DEFAULT_RESCUE_DIR))
                if IS_MAC:
                    run_cmd(["open", target_dir], timeout=5)
                elif IS_WIN:
                    os.startfile(target_dir)
                return self._send_json({"ok": True})

            item = SCANNER.items_by_id.get(fid)
            if not item:
                return self._send_json({"ok": False, "error": "Dosya bulunamadı"}, HTTPStatus.NOT_FOUND)
            p = item["path"]
            if IS_MAC:
                if mode == "reveal":
                    run_cmd(["open", "-R", p], timeout=5)
                elif mode == "vlc":
                    run_cmd(["open", "-a", "VLC", p], timeout=5)
                elif mode == "iina":
                    run_cmd(["open", "-a", "IINA", p], timeout=5)
                else:
                    run_cmd(["open", p], timeout=5)
            elif IS_WIN:
                if mode == "reveal":
                    run_cmd(["explorer", "/select,", p], timeout=5)
                else:
                    os.startfile(p)
            return self._send_json({"ok": True})

        self.send_error(HTTPStatus.NOT_FOUND)


def main():
    port = int(os.environ.get("SSD_APP_PORT", "8765"))
    server = None
    for p in range(port, port + 15):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", p), AppHandler)
            port = p
            break
        except OSError:
            continue

    if server is None:
        print("Hata: Uygun yerel port bulunamadı.")
        sys.exit(1)

    url = f"http://127.0.0.1:{port}"
    print("=" * 56)
    print("  SSD Medya Kurtarıcı & Görüntüleyici çalışıyor!")
    print(f"  Tarayıcı adresi: {url}")
    print("  Kapatmak için bu pencerede Ctrl+C tuşlarına basın.")
    print("=" * 56)

    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nKapatılıyor...")
        server.shutdown()


if __name__ == "__main__":
    main()
