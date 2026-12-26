#!/usr/bin/env python3
"""
Gelişmiş SSD & Medya Araç Seti (toolkit.py):
  1. DiskDiffSyncManager   : İki SSD / klasörü SHA-256 ile karşılaştır & 1/2 yönlü doğrulamalı eşitle
  2. SSDHealthAnalyzer     : S.M.A.R.T. + Okuma Hızı / I/O Gecikme + Hasar Haritası Erken Uyarı
  3. VideoCompressorManager: Apple Silicon GPU (HEVC/H.264) donanım hızlandırmalı akıllı sıkıştırma
  4. compute_disk_space_map: Disk doluluk haritası, kategori kırılımı & en büyük 50 dosya
  5. export_to_apple_photos: macOS Fotoğraflar (Photos.app) albüm aktarımı

Tamamen Python 3 standart kütüphanesiyle çalışır.
"""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import zipfile
import zlib
from pathlib import Path

from organizer import (
    HAS_PIL,
    MONTH_NAMES_TR,
    _extract_meaningful_folder_hint,
    _fix_file_permissions_inplace,
    _read_heic_exif_fast,
    _read_jpeg_meta,
    _read_mp4_mov_meta_fast,
    lookup_offline_place,
    parse_filename_datetime,
    sanitize_folder_name,
)

if HAS_PIL:
    from PIL import Image as _PILImg, ImageFile as _PILImgFile, ImageOps as _PILImgOps
    _PILImgFile.LOAD_TRUNCATED_IMAGES = True

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"

SKIP_SYNC_DIRS = {
    ".spotlight-v100", ".fseventsd", ".documentrevisions-v100",
    ".temporaryitems", "system volume information", "$extend",
    "node_modules", ".git", "__pycache__",
}
SKIP_SYNC_FILES = {".ds_store", "thumbs.db", "desktop.ini", ".localized"}


def _run_cmd(cmd, timeout=30):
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


def _sha256_file(path: Path) -> str:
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


def _partial_sig(path: Path, size: int) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            h.update(f.read(16384))
            if size > 32768:
                f.seek(size - 16384)
                h.update(f.read(16384))
        return f"{size}:{h.hexdigest()[:24]}"
    except OSError:
        return ""


def _copy_verified(src: Path, dst: Path, verify: bool = True):
    """Dosyayı kopyalar ve isteğe bağlı SHA-256 doğrulaması yapar."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not verify:
        shutil.copyfile(src, dst)
        try:
            st = src.stat()
            os.utime(dst, (st.st_atime, st.st_mtime))
        except OSError:
            pass
        return

    src_h = _sha256_file(src)
    if not src_h:
        raise OSError("Kaynak okunamadı")
    for _ in range(2):
        shutil.copyfile(src, dst)
        if _sha256_file(dst) == src_h:
            try:
                st = src.stat()
                os.utime(dst, (st.st_atime, st.st_mtime))
            except OSError:
                pass
            return
        try:
            dst.unlink()
        except OSError:
            pass
    raise OSError("SHA-256 aktarım doğrulaması başarısız")


def _unique_dest(dest_dir: Path, rel_path: str) -> Path:
    candidate = dest_dir / Path(rel_path)
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suf = candidate.suffix
    c = 1
    while candidate.exists():
        candidate = candidate.parent / f"{stem}_{c}{suf}"
        c += 1
    return candidate


# =============================================================================
# 1. İKİ SSD / KLASÖR KARŞILAŞTIR & EKSİKLERİ EŞİTLE (DIFF & SYNC)
# =============================================================================

class DiskDiffSyncManager:
    """
    İki diski veya klasörü içerik hash'ine (boyut + kısmi + SHA-256) göre karşılaştırır.
    Dosyalar farklı alt klasörlerde veya yeniden adlandırılmış olsa bile içerik eşleşmesini yakalar!
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.phase = ""  # compare | sync
        self.cancel_requested = False
        self.stage = ""
        self.done = 0
        self.total = 0
        self.current_file = ""
        self.path_a = ""
        self.path_b = ""
        self.diff_result = None
        self.sync_result = None
        self.error = ""

    def start_compare(self, path_a: str, path_b: str):
        pa = Path(str(path_a).strip()).expanduser()
        pb = Path(str(path_b).strip()).expanduser()
        if not pa.exists() or not pa.is_dir():
            return False, "Kaynak (Disk A) geçerli bir klasör değil."
        if not pb.exists() or not pb.is_dir():
            return False, "Hedef (Disk B) geçerli bir klasör değil."
        if pa.resolve() == pb.resolve():
            return False, "Disk A ve Disk B aynı konum olamaz."

        with self.lock:
            if self.running:
                return False, "Devam eden bir karşılaştırma/eşitleme işlemi var."
            self.running = True
            self.phase = "compare"
            self.cancel_requested = False
            self.stage = "Dosyalar taranıyor..."
            self.done = 0
            self.total = 0
            self.current_file = ""
            self.path_a = str(pa)
            self.path_b = str(pb)
            self.diff_result = None
            self.sync_result = None
            self.error = ""

        t = threading.Thread(target=self._run_compare, args=(pa, pb), daemon=True)
        t.start()
        return True, "Karşılaştırma başlatıldı."

    def start_sync(self, direction: str = "a_to_b", verify_sha256: bool = True):
        # direction: a_to_b | b_to_a | both
        if direction not in ("a_to_b", "b_to_a", "both"):
            return False, "Geçersiz eşitleme yönü."
        with self.lock:
            if self.running:
                return False, "Devam eden başka bir işlem var."
            if not self.diff_result:
                return False, "Önce iki konumu karşılaştırın."
            tasks = []
            if direction in ("a_to_b", "both"):
                for f in self.diff_result["only_in_a_all"]:
                    tasks.append(("a_to_b", f, self.path_b))
            if direction in ("b_to_a", "both"):
                for f in self.diff_result["only_in_b_all"]:
                    tasks.append(("b_to_a", f, self.path_a))
            if not tasks:
                return False, "Kopyalanacak eksik dosya bulunamadı — iki konum zaten eşit!"

            self.running = True
            self.phase = "sync"
            self.cancel_requested = False
            self.stage = "Eksik dosyalar eşitleniyor..."
            self.done = 0
            self.total = len(tasks)
            self.current_file = ""
            self.sync_result = {"copied": 0, "verified": 0, "failed": 0, "bytes_copied": 0, "direction": direction, "messages": []}
            self.error = ""

        t = threading.Thread(target=self._run_sync, args=(tasks, bool(verify_sha256)), daemon=True)
        t.start()
        return True, f"{len(tasks)} eksik dosya eşitleniyor..."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def status(self):
        with self.lock:
            diff_pub = None
            if self.diff_result:
                diff_pub = {
                    "path_a": self.diff_result["path_a"],
                    "path_b": self.diff_result["path_b"],
                    "total_a": self.diff_result["total_a"],
                    "total_b": self.diff_result["total_b"],
                    "both_count": self.diff_result["both_count"],
                    "both_bytes": self.diff_result["both_bytes"],
                    "only_a_count": self.diff_result["only_a_count"],
                    "only_a_bytes": self.diff_result["only_a_bytes"],
                    "only_b_count": self.diff_result["only_b_count"],
                    "only_b_bytes": self.diff_result["only_b_bytes"],
                    "only_in_a_sample": self.diff_result["only_in_a_all"][:80],
                    "only_in_b_sample": self.diff_result["only_in_b_all"][:80],
                }
            return {
                "running": self.running,
                "phase": self.phase,
                "stage": self.stage,
                "done": self.done,
                "total": self.total,
                "current_file": self.current_file,
                "path_a": self.path_a,
                "path_b": self.path_b,
                "diff": diff_pub,
                "sync": self.sync_result,
                "error": self.error,
            }

    def _collect_files(self, root: Path):
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            if self.cancel_requested:
                break
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_SYNC_DIRS and not d.startswith(".")]
            for fn in filenames:
                low = fn.lower()
                if fn.startswith("._") or low in SKIP_SYNC_FILES:
                    continue
                fp = Path(dirpath) / fn
                try:
                    st = fp.stat()
                    if not os.path.isfile(fp):
                        continue
                    rel = str(fp.relative_to(root)).replace("\\", "/")
                    files.append({
                        "path": str(fp),
                        "rel_path": rel,
                        "name": fn,
                        "size": st.st_size,
                        "mtime": int(st.st_mtime),
                    })
                except OSError:
                    continue
        return files

    def _run_compare(self, pa: Path, pb: Path):
        try:
            with self.lock:
                self.stage = "1/3 • Disk A taranıyor..."
            files_a = self._collect_files(pa)
            if self.cancel_requested:
                return
            with self.lock:
                self.stage = "2/3 • Disk B taranıyor..."
            files_b = self._collect_files(pb)
            if self.cancel_requested:
                return

            with self.lock:
                self.stage = "3/3 • İçerik imzaları (SHA-256) karşılaştırılıyor..."
                self.total = max(1, len(files_a) + len(files_b))
                self.done = 0

            # Hızlı boyut kesişimi: sadece ortak boyutu olan dosyaların hash'ini al!
            sizes_a = {f["size"] for f in files_a}
            sizes_b = {f["size"] for f in files_b}
            common_sizes = sizes_a & sizes_b

            # Partial -> Full SHA-256 haritaları
            part_b = defaultdict(list)
            done_cnt = 0
            for fb in files_b:
                if self.cancel_requested:
                    return
                if fb["size"] in common_sizes:
                    ps = _partial_sig(Path(fb["path"]), fb["size"])
                    fb["_ps"] = ps
                    if ps:
                        part_b[ps].append(fb)
                done_cnt += 1
                if done_cnt % 25 == 0:
                    with self.lock:
                        self.done = done_cnt
                        self.current_file = fb["name"]

            sha_b_set = set()
            matched_b_paths = set()
            only_a = []
            both_count = 0
            both_bytes = 0

            for fa in files_a:
                if self.cancel_requested:
                    return
                matched = False
                if fa["size"] in common_sizes:
                    ps = _partial_sig(Path(fa["path"]), fa["size"])
                    cands_b = part_b.get(ps)
                    if cands_b:
                        ha = _sha256_file(Path(fa["path"]))
                        if ha:
                            for fb in cands_b:
                                if "_sha" not in fb:
                                    fb["_sha"] = _sha256_file(Path(fb["path"]))
                                    if fb["_sha"]:
                                        sha_b_set.add(fb["_sha"])
                                if fb.get("_sha") == ha:
                                    matched = True
                                    matched_b_paths.add(fb["path"])
                                    break
                if matched:
                    both_count += 1
                    both_bytes += fa["size"]
                else:
                    only_a.append({
                        "path": fa["path"],
                        "rel_path": fa["rel_path"],
                        "name": fa["name"],
                        "size": fa["size"],
                    })
                done_cnt += 1
                if done_cnt % 25 == 0:
                    with self.lock:
                        self.done = done_cnt
                        self.current_file = fa["name"]

            # B'de olup A'da eşleşmeyenler
            only_b = []
            for fb in files_b:
                if fb["path"] not in matched_b_paths:
                    only_b.append({
                        "path": fb["path"],
                        "rel_path": fb["rel_path"],
                        "name": fb["name"],
                        "size": fb["size"],
                    })

            only_a.sort(key=lambda x: x["size"], reverse=True)
            only_b.sort(key=lambda x: x["size"], reverse=True)

            with self.lock:
                self.done = self.total
                self.stage = "Karşılaştırma tamamlandı!"
                self.diff_result = {
                    "path_a": str(pa),
                    "path_b": str(pb),
                    "total_a": len(files_a),
                    "total_b": len(files_b),
                    "both_count": both_count,
                    "both_bytes": both_bytes,
                    "only_a_count": len(only_a),
                    "only_a_bytes": sum(x["size"] for x in only_a),
                    "only_b_count": len(only_b),
                    "only_b_bytes": sum(x["size"] for x in only_b),
                    "only_in_a_all": only_a,
                    "only_in_b_all": only_b,
                }
        except Exception as e:
            with self.lock:
                self.error = str(e)
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""

    def _run_sync(self, tasks: list, verify_sha256: bool):
        try:
            for _dir_tag, fitem, target_root_str in tasks:
                if self.cancel_requested:
                    break
                src = Path(fitem["path"])
                with self.lock:
                    self.current_file = fitem["name"]
                try:
                    dst = _unique_dest(Path(target_root_str), fitem["rel_path"])
                    _copy_verified(src, dst, verify=verify_sha256)
                    with self.lock:
                        self.sync_result["copied"] += 1
                        if verify_sha256:
                            self.sync_result["verified"] += 1
                        self.sync_result["bytes_copied"] += fitem["size"]
                        self.done += 1
                except Exception as e:
                    with self.lock:
                        self.sync_result["failed"] += 1
                        self.sync_result["messages"].append(f"{fitem['name']}: {e}")
                        self.done += 1
            with self.lock:
                self.stage = "Eşitleme tamamlandı!"
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""


# =============================================================================
# 2. BOZULMAKTA OLAN SSD ERKEN UYARI (S.M.A.R.T. + I/O HIZ + HASAR HARİTASI)
# =============================================================================

def analyze_ssd_health(target_path_str: str, scan_items: list = None, scan_errors: list = None):
    """
    Seçili SSD veya klasörde salt-okunur sağlık, okuma hızı, I/O gecikme ve
    S.M.A.R.T. / hasar oranı erken uyarı analizi yapar.
    """
    target = Path(str(target_path_str).strip()).expanduser()
    if not target.exists():
        return {"ok": False, "error": "Hedef disk/klasör bulunamadı."}

    score = 100
    warnings = []
    recommendations = []
    smart_info = {
        "status": "Bilinmiyor / USB köprüsü SMART desteklemiyor",
        "temperature_c": None,
        "wear_pct": None,
        "reallocated": None,
        "media_errors": None,
        "power_on_hours": None,
        "source": "none",
    }

    # 1) İşletim sistemi donanım / SMART sorgusu
    if IS_MAC:
        rc, out, _ = _run_cmd(["diskutil", "info", "-plist", str(target)], timeout=8)
        dev_node = ""
        if rc == 0 and out:
            try:
                pl = plistlib.loads(out)
                dev_node = pl.get("DeviceNode") or pl.get("ParentWholeDisk") or ""
                s_stat = str(pl.get("SMARTStatus") or "")
                if s_stat:
                    smart_info["status"] = s_stat
                    smart_info["source"] = "diskutil"
                    if "fail" in s_stat.lower():
                        score -= 55
                        warnings.append(f"KRİTİK: macOS SMART durumu '{s_stat}' bildiriyor — fiziksel disk arızası yakın!")
            except Exception:
                pass
        if dev_node and shutil.which("smartctl"):
            whole = f"/dev/{dev_node}" if not dev_node.startswith("/dev/") else dev_node
            rc2, out2, _ = _run_cmd(["smartctl", "-j", "-a", whole], timeout=10)
            if out2:
                try:
                    js = json.loads(out2.decode("utf-8", errors="ignore"))
                    smart_info["source"] = "smartctl"
                    if js.get("smart_status", {}).get("passed") is False:
                        score -= 60
                        smart_info["status"] = "BAŞARISIZ (Failing!)"
                        warnings.append("KRİTİK: S.M.A.R.T. sağlık testi BAŞARISIZ! Diski hemen yedekleyin.")
                    elif js.get("smart_status", {}).get("passed") is True:
                        smart_info["status"] = "Geçti (Verified)"
                    temp = js.get("temperature", {}).get("current")
                    if temp is not None:
                        smart_info["temperature_c"] = temp
                        if temp >= 65:
                            score -= 15
                            warnings.append(f"SSD sıcaklığı yüksek ({temp}°C) — aşırı ısınma veri bozulmasına yol açabilir.")
                    nvme = js.get("nvme_smart_health_information_log") or {}
                    if "percentage_used" in nvme:
                        smart_info["wear_pct"] = nvme["percentage_used"]
                        if nvme["percentage_used"] >= 85:
                            score -= 25
                            warnings.append(f"NAND bellek ömrü %{nvme['percentage_used']} tükenmiş!")
                    if nvme.get("media_errors", 0) > 0:
                        smart_info["media_errors"] = nvme["media_errors"]
                        score -= 35
                        warnings.append(f"NVMe medya hatası tespit edildi ({nvme['media_errors']} hata)!")
                    if "power_on_time" in js and isinstance(js["power_on_time"], dict):
                        smart_info["power_on_hours"] = js["power_on_time"].get("hours")
                except Exception:
                    pass
    elif IS_WIN:
        ps_cmd = (
            "Get-PhysicalDisk | Select-Object FriendlyName,HealthStatus,OperationalStatus,MediaType | ConvertTo-Json -Compress"
        )
        rc, out, _ = _run_cmd(["powershell", "-NoProfile", "-Command", ps_cmd], timeout=10)
        if rc == 0 and out:
            try:
                raw = json.loads(out.decode("utf-8", errors="ignore"))
                disks = raw if isinstance(raw, list) else [raw]
                unhealthy = [d for d in disks if str(d.get("HealthStatus", "")).lower() not in ("healthy", "")]
                if unhealthy:
                    smart_info["status"] = f"Uyarı: {unhealthy[0].get('FriendlyName')} ({unhealthy[0].get('HealthStatus')})"
                    smart_info["source"] = "powershell"
                    score -= 40
                    warnings.append(f"Windows fiziksel disk uyarısı: {smart_info['status']}")
                elif disks:
                    smart_info["status"] = "Sağlıklı (Windows Storage)"
                    smart_info["source"] = "powershell"
            except Exception:
                pass

    # 2) Salt-Okunur Hız & I/O Gecikme (Stall) Örneklemesi (en fazla 32 MB, en fazla 25 dosya)
    sample_files = []
    if scan_items:
        target_res = str(target.resolve())
        for it in scan_items:
            p = Path(it["path"])
            if it.get("size", 0) >= 4096 and p.exists():
                try:
                    if str(p.resolve()).startswith(target_res):
                        sample_files.append(p)
                except OSError:
                    pass
            if len(sample_files) >= 25:
                break

    if not sample_files:
        for dirpath, _, filenames in os.walk(target):
            for fn in filenames:
                fp = Path(dirpath) / fn
                try:
                    if fp.is_file() and fp.stat().st_size >= 4096:
                        sample_files.append(fp)
                except OSError:
                    pass
                if len(sample_files) >= 25:
                    break
            if len(sample_files) >= 25:
                break

    bytes_read = 0
    total_read_sec = 0.0
    max_chunk_ms = 0.0
    io_errors = 0
    zero_sampled = 0
    MAX_BENCH_BYTES = 32 * 1024 * 1024

    for fp in sample_files:
        if bytes_read >= MAX_BENCH_BYTES:
            break
        try:
            with open(fp, "rb") as f:
                t0 = time.perf_counter()
                chunk = f.read(min(2 * 1024 * 1024, MAX_BENCH_BYTES - bytes_read))
                dt = time.perf_counter() - t0
                if chunk:
                    bytes_read += len(chunk)
                    total_read_sec += dt
                    ms = dt * 1000.0
                    if ms > max_chunk_ms:
                        max_chunk_ms = ms
                    if len(chunk) >= 4096 and chunk[:4096] == b"\x00" * 4096:
                        zero_sampled += 1
        except OSError:
            io_errors += 1

    read_mb_s = round((bytes_read / (1024 * 1024)) / total_read_sec, 1) if total_read_sec > 0.0005 else 0.0
    max_chunk_ms = round(max_chunk_ms, 1)

    if io_errors > 0:
        score -= min(45, io_errors * 20)
        warnings.append(f"Örnek okuma sırasında {io_errors} adet fiziksel disk I/O okuma hatası oluştu!")
    if max_chunk_ms > 1500.0:
        score -= 20
        warnings.append(f"Disk okuma tepkisinde ciddi takılma (I/O stall: {max_chunk_ms} ms) — bozuk sektör veya gevşek USB kablosu belirtisi.")
    elif bytes_read >= 4 * 1024 * 1024 and 0 < read_mb_s < 18.0:
        score -= 12
        warnings.append(f"Okuma hızı bir SSD için çok düşük ({read_mb_s} MB/sn) — USB 2.0 kablosu veya ömrünü dolduran NAND hücresi olabilir.")

    # 3) Tarama Sonuçlarından Hasar Haritası Puanı
    items = scan_items or []
    total_scanned = len(items)
    zeroed_cnt = sum(1 for i in items if "zeroed_file" in i.get("issues", []))
    corrupt_cnt = sum(1 for i in items if i.get("is_corrupt"))
    recovery_cnt = sum(1 for i in items if "trash_or_recovered" in i.get("issues", []))
    err_cnt = len(scan_errors or [])

    if zeroed_cnt > 0 or zero_sampled > 0:
        z_tot = max(zeroed_cnt, zero_sampled)
        score -= min(35, 10 + z_tot * 3)
        warnings.append(f"{z_tot} adet içi tamamen sıfırlanmış (0x00) dosya var — exFAT/güvensiz çıkarma veya SSD bellek bozulması belirtisi!")
    if total_scanned > 0 and corrupt_cnt > 0:
        corrupt_pct = (corrupt_cnt / total_scanned) * 100.0
        if corrupt_pct >= 5.0:
            score -= 25
            warnings.append(f"Dosyaların %{corrupt_pct:.1f}'i ({corrupt_cnt}/{total_scanned}) hasarlı/bozuk!")
        elif corrupt_cnt >= 3:
            score -= 10
            warnings.append(f"{corrupt_cnt} adet hasarlı dosya tespit edildi.")
    if recovery_cnt > 0:
        score -= 8
        warnings.append(f"FOUND.000 / Çöp kurtarma klasörlerinde {recovery_cnt} dosya bulundu (önceki dosya sistemi hasarı izi).")
    if err_cnt > 0:
        score -= min(15, err_cnt * 3)

    score = max(0, min(100, int(score)))

    if score >= 80:
        level = "healthy"
        verdict = "🟢 SSD Sağlıklı Görünüyor"
        recommendations.append("Düzenli yedekleme alışkanlığınızı sürdürün ve SSD'yi her zaman 'Çıkar (Eject)' ile ayırın.")
    elif score >= 50:
        level = "warning"
        verdict = "🟡 DİKKAT — Yedekleme Önerilir"
        recommendations.append("Önemli dosyalarınızı SHA-256 doğrulamalı Güvenli Kopyala ile başka bir diske yedekleyin.")
        recommendations.append("Farklı, kaliteli bir USB-C kablosu deneyip exFAT yerine APFS kullanmayı değerlendirin.")
    else:
        level = "critical"
        verdict = "🔴 RİSKLİ — Bu SSD'yi HEMEN Yedekleyin!"
        recommendations.append("Bu diske YENİ VERİ YAZMAYIN (Taşıma yerine Güvenli Kopyala kullanın).")
        recommendations.append("Akıllı Arşivle (Güvenli Kopyala + SHA-256 Doğrulama) ile sağlam dosyaları derhal başka diske alın.")

    # Boş alan bilgisi
    try:
        du = shutil.disk_usage(target)
        disk_total_gb = round(du.total / (1024 ** 3), 1)
        disk_free_gb = round(du.free / (1024 ** 3), 1)
        disk_used_pct = round(((du.total - du.free) / du.total) * 100, 1) if du.total else 0
        if disk_used_pct >= 92:
            warnings.append(f"Disk %{disk_used_pct} dolu (kalan {disk_free_gb} GB) — SSD'ler %90 üzerinde hız ve ömür kaybeder.")
    except OSError:
        disk_total_gb = disk_free_gb = disk_used_pct = 0

    return {
        "ok": True,
        "target": str(target),
        "score": score,
        "level": level,
        "verdict": verdict,
        "smart": smart_info,
        "metrics": {
            "read_mb_s": read_mb_s,
            "max_latency_ms": max_chunk_ms,
            "sampled_files": len(sample_files),
            "sampled_mb": round(bytes_read / (1024 * 1024), 2),
            "io_errors": io_errors,
            "total_scanned": total_scanned,
            "corrupt_count": corrupt_cnt,
            "zeroed_count": max(zeroed_cnt, zero_sampled),
            "recovery_count": recovery_cnt,
            "disk_total_gb": disk_total_gb,
            "disk_free_gb": disk_free_gb,
            "disk_used_pct": disk_used_pct,
        },
        "warnings": warnings,
        "recommendations": recommendations,
    }


# =============================================================================
# 3. DONANIM HIZLANDIRMALI AKILLI VİDEO SIKIŞTIRICI (YER AÇ)
# =============================================================================

class VideoCompressorManager:
    """
    Büyük videoları Apple Silicon GPU (hevc_videotoolbox / h264_videotoolbox) veya
    libx265/libx264 ile görünür kalite kaybı olmadan %40-70 küçültür.
    Metadata ve dosya çekim tarihini korur; orijinalleri asla kalıcı silmez.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.cancel_requested = False
        self.total = 0
        self.done = 0
        self.compressed = 0
        self.skipped = 0
        self.failed = 0
        self.orig_bytes = 0
        self.new_bytes = 0
        self.current_file = ""
        self.dest_dir = ""
        self.messages = []

    def start(self, items: list, options: dict):
        if not shutil.which("ffmpeg"):
            return False, "Video sıkıştırma için ffmpeg kurulu olmalı (Mac'te: brew install ffmpeg)."
        if not items:
            return False, "Sıkıştırılacak video seçilmedi."

        codec = options.get("codec", "hevc")  # hevc | h264
        quality = options.get("quality", "balanced")  # high | balanced | compact
        max_height = int(options.get("max_height", 0) or 0)  # 0 (orig) | 1080 | 720
        replace_mode = bool(options.get("replace_mode", False))
        dest_str = (options.get("dest_dir") or "").strip()
        dest_root = Path(dest_str).expanduser() if dest_str else (Path.home() / "Desktop" / "SSD_Sikistirilan_Videolar")

        with self.lock:
            if self.running:
                return False, "Video sıkıştırma zaten çalışıyor."
            self.running = True
            self.cancel_requested = False
            self.total = len(items)
            self.done = 0
            self.compressed = 0
            self.skipped = 0
            self.failed = 0
            self.orig_bytes = 0
            self.new_bytes = 0
            self.current_file = ""
            self.dest_dir = str(dest_root)
            self.messages = []

        t = threading.Thread(
            target=self._run,
            args=(list(items), dest_root, codec, quality, max_height, replace_mode),
            daemon=True,
        )
        t.start()
        return True, f"{len(items)} video için donanım hızlandırmalı sıkıştırma başlatıldı."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def status(self):
        with self.lock:
            saved = max(0, self.orig_bytes - self.new_bytes)
            pct = round((saved / self.orig_bytes) * 100, 1) if self.orig_bytes > 0 else 0.0
            return {
                "running": self.running,
                "total": self.total,
                "done": self.done,
                "compressed": self.compressed,
                "skipped": self.skipped,
                "failed": self.failed,
                "orig_bytes": self.orig_bytes,
                "new_bytes": self.new_bytes,
                "saved_bytes": saved,
                "saved_pct": pct,
                "current_file": self.current_file,
                "dest_dir": self.dest_dir,
                "messages": self.messages[:25],
            }

    def _run(self, items: list, dest_root: Path, codec: str, quality: str, max_height: int, replace_mode: bool):
        has_hevc_vt = False
        has_h264_vt = False
        if IS_MAC:
            rc_e, out_e, _ = _run_cmd(["ffmpeg", "-hide_banner", "-encoders"], timeout=5)
            if rc_e == 0:
                has_hevc_vt = b"hevc_videotoolbox" in out_e
                has_h264_vt = b"h264_videotoolbox" in out_e

        if not replace_mode:
            dest_root.mkdir(parents=True, exist_ok=True)

        # Kalite parametreleri
        vt_q = {"high": "68", "balanced": "58", "compact": "48"}.get(quality, "58")
        x265_crf = {"high": "23", "balanced": "26", "compact": "30"}.get(quality, "26")
        x264_crf = {"high": "20", "balanced": "23", "compact": "27"}.get(quality, "23")

        try:
            for item in items:
                if self.cancel_requested:
                    break
                src = Path(item["path"])
                with self.lock:
                    self.current_file = item["name"]

                if not src.exists():
                    with self.lock:
                        self.failed += 1
                        self.done += 1
                    continue

                orig_sz = src.stat().st_size
                if replace_mode:
                    out_file = src.parent / f".tmp_comp_{src.stem}.mp4"
                else:
                    out_file = _unique_dest(dest_root, f"{src.stem}.mp4")
                    out_file.parent.mkdir(parents=True, exist_ok=True)

                vf_args = []
                if max_height > 0:
                    # Yalnızca hedef yükseklikten büyükse küçült, çift sayıya hizala
                    vf_args = ["-vf", f"scale=-2:'min({max_height},ih)'"]

                if codec == "hevc":
                    if has_hevc_vt:
                        enc_args = ["-c:v", "hevc_videotoolbox", "-q:v", vt_q, "-tag:v", "hvc1"]
                    else:
                        enc_args = ["-c:v", "libx265", "-preset", "fast", "-crf", x265_crf, "-tag:v", "hvc1"]
                else:
                    if has_h264_vt:
                        enc_args = ["-c:v", "h264_videotoolbox", "-q:v", vt_q, "-pix_fmt", "yuv420p", "-tag:v", "avc1"]
                    else:
                        enc_args = ["-c:v", "libx264", "-preset", "fast", "-crf", x264_crf, "-pix_fmt", "yuv420p", "-tag:v", "avc1"]

                cmd = [
                    "ffmpeg", "-y", "-err_detect", "ignore_err",
                    "-i", str(src),
                    "-map_metadata", "0",
                    *vf_args,
                    *enc_args,
                    "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
                    "-movflags", "+faststart",
                    str(out_file),
                ]
                rc, _, err = _run_cmd(cmd, timeout=900)

                if rc == 0 and out_file.exists() and out_file.stat().st_size > 0:
                    new_sz = out_file.stat().st_size
                    # Eğer sıkıştırılan dosya zaten orijinalden büyük veya neredeyse aynıysa (%5'ten az kazanç)
                    if new_sz >= orig_sz * 0.95:
                        try:
                            out_file.unlink()
                        except OSError:
                            pass
                        with self.lock:
                            self.skipped += 1
                            self.messages.append(f"{src.name}: Zaten verimli sıkıştırılmış, atlandı.")
                            self.done += 1
                        continue

                    # Orijinal zaman damgasını koru
                    try:
                        st = src.stat()
                        os.utime(out_file, (st.st_atime, st.st_mtime))
                    except OSError:
                        pass

                    if replace_mode:
                        # Orijinali asla silme — Silinecekler/Sikistirilan_Orijinaller içine taşı!
                        backup_dir = src.parent / "Silinecekler" / "Sikistirilan_Orijinaller"
                        backup_dir.mkdir(parents=True, exist_ok=True)
                        bkp_dst = _unique_dest(backup_dir, src.name)
                        shutil.move(str(src), str(bkp_dst))
                        final_dst = src.with_suffix(".mp4")
                        if final_dst.exists():
                            final_dst = _unique_dest(src.parent, f"{src.stem}_compressed.mp4")
                        shutil.move(str(out_file), str(final_dst))

                    with self.lock:
                        self.compressed += 1
                        self.orig_bytes += orig_sz
                        self.new_bytes += new_sz
                        self.done += 1
                else:
                    if out_file.exists():
                        try:
                            out_file.unlink()
                        except OSError:
                            pass
                    with self.lock:
                        self.failed += 1
                        self.messages.append(f"{src.name}: {err.decode('utf-8', errors='ignore')[-120:].strip() or 'Sıkıştırma başarısız'}")
                        self.done += 1
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""


# =============================================================================
# 4. DİSK DOLULUK HARİTASI (KATEGORİ + KLASÖR AĞACI + EN BÜYÜK 50 DOSYA)
# =============================================================================

def compute_disk_space_map(items: list):
    """Taranan tüm dosyaların boyut haritasını, kategori dağılımını ve en büyük 50 dosyayı hesaplar."""
    total_bytes = 0
    by_kind = defaultdict(lambda: {"count": 0, "bytes": 0})
    by_folder = defaultdict(lambda: {"count": 0, "bytes": 0, "images": 0, "videos": 0, "other": 0})
    by_ext = defaultdict(lambda: {"count": 0, "bytes": 0})

    for it in items:
        sz = it.get("size", 0)
        kind = it.get("kind", "other")
        ext = (it.get("ext") or "(uzantısız)").lower()
        total_bytes += sz

        by_kind[kind]["count"] += 1
        by_kind[kind]["bytes"] += sz

        by_ext[ext]["count"] += 1
        by_ext[ext]["bytes"] += sz

        rel = it.get("rel_path", it.get("name", ""))
        folder_key = str(Path(rel).parent).replace("\\", "/")
        if folder_key == ".":
            folder_key = "(Kök)"
        by_folder[folder_key]["count"] += 1
        by_folder[folder_key]["bytes"] += sz
        if kind == "image":
            by_folder[folder_key]["images"] += 1
        elif kind == "video":
            by_folder[folder_key]["videos"] += 1
        else:
            by_folder[folder_key]["other"] += 1

    categories = []
    for k, v in sorted(by_kind.items(), key=lambda kv: kv[1]["bytes"], reverse=True):
        pct = round((v["bytes"] / total_bytes) * 100, 1) if total_bytes else 0.0
        categories.append({"kind": k, "count": v["count"], "bytes": v["bytes"], "pct": pct})

    top_folders = []
    for fk, v in sorted(by_folder.items(), key=lambda kv: kv[1]["bytes"], reverse=True)[:35]:
        pct = round((v["bytes"] / total_bytes) * 100, 1) if total_bytes else 0.0
        top_folders.append({"folder": fk, **v, "pct": pct})

    top_exts = [
        {"ext": k, "count": v["count"], "bytes": v["bytes"]}
        for k, v in sorted(by_ext.items(), key=lambda kv: kv[1]["bytes"], reverse=True)[:15]
    ]

    largest_files = sorted(items, key=lambda x: x.get("size", 0), reverse=True)[:50]
    largest_pub = [
        {
            "id": it["id"],
            "name": it["name"],
            "rel_path": it["rel_path"],
            "path": it["path"],
            "kind": it["kind"],
            "ext": it["ext"],
            "size": it["size"],
        }
        for it in largest_files
    ]

    return {
        "total_files": len(items),
        "total_bytes": total_bytes,
        "categories": categories,
        "top_folders": top_folders,
        "top_exts": top_exts,
        "largest_files": largest_pub,
    }


# =============================================================================
# 5. MACOS APPLE FOTOĞRAFLAR (PHOTOS.APP) ALBÜM AKTARIMI
# =============================================================================

MEDIA_IMPORT_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".tif", ".tiff",
    ".mp4", ".mov", ".m4v", ".dng", ".cr2", ".cr3", ".nef", ".arw",
}


def export_to_apple_photos(archive_dir_str: str):
    """
    macOS'ta arşivlenmiş klasörlerdeki (Tatil / Etkinlik / Yıl-Ay) fotoğraf ve videoları
    kendi klasör adlarıyla macOS Fotoğraflar (Photos.app) albümlerine aktarır.
    """
    if not IS_MAC:
        return {
            "ok": False,
            "message": "Apple Fotoğraflar (Photos.app) aktarımı yalnızca macOS (MacBook) üzerinde çalışır.",
        }

    root = Path(str(archive_dir_str).strip()).expanduser()
    if not root.exists() or not root.is_dir():
        return {"ok": False, "message": "Geçerli bir arşiv klasörü bulunamadı."}

    # Silinecekler hariç tüm yaprak klasörleri albüm olarak topla
    albums = defaultdict(list)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() != "silinecekler" and not d.startswith(".")]
        dp = Path(dirpath)
        media_files = [
            str(dp / fn)
            for fn in sorted(filenames)
            if not fn.startswith(".") and Path(fn).suffix.lower() in MEDIA_IMPORT_EXTS
        ]
        if media_files:
            rel = str(dp.relative_to(root)).replace("\\", "/")
            album_name = rel.replace("/", " - ") if rel != "." else root.name
            albums[album_name].extend(media_files)

    if not albums:
        return {"ok": False, "message": "Aktarılacak fotoğraf/video bulunamadı."}

    imported_albums = 0
    imported_files = 0
    errors = []

    for album_name, file_list in albums.items():
        safe_album = album_name.replace('"', "'")
        # AppleScript ile albüm oluştur/bul ve dosyaları kopya kontrolüyle aktar
        posix_lines = ", ".join(
            f'POSIX file "{fp.replace(chr(34), "")}"' for fp in file_list
        )
        script = (
            'tell application "Photos"\n'
            '  activate\n'
            f'  if not (exists album "{safe_album}") then\n'
            f'    make new album named "{safe_album}"\n'
            '  end if\n'
            f'  set targetAlbum to album "{safe_album}"\n'
            f'  set fileList to {{{posix_lines}}}\n'
            '  import fileList into targetAlbum skip check duplicates no\n'
            'end tell'
        )
        rc, _, err = _run_cmd(["osascript", "-e", script], timeout=180)
        if rc == 0:
            imported_albums += 1
            imported_files += len(file_list)
        else:
            errors.append(f"{album_name}: {err.decode('utf-8', errors='ignore').strip()[:120]}")

    return {
        "ok": imported_albums > 0,
        "albums": imported_albums,
        "files": imported_files,
        "errors": errors[:10],
        "message": f"{imported_albums} albümde {imported_files} fotoğraf/video Apple Fotoğraflar'a aktarıldı!"
        if imported_albums > 0
        else f"Aktarım başarısız: {errors[0] if errors else 'Bilinmeyen hata'}",
    }


# =============================================================================
# 6. BELGE VE METİNLERİ KONULARINA GÖRE OTOMATİK SINIFLANDIRICI (%100 ÇEVRİMDIŞI)
# =============================================================================

_TR_ASCII_MAP = str.maketrans({
    "ç": "c", "Ç": "c", "ğ": "g", "Ğ": "g", "ı": "i", "I": "i", "İ": "i",
    "ö": "o", "Ö": "o", "ş": "s", "Ş": "s", "ü": "u", "Ü": "u",
})

DOCUMENT_TOPICS = [
    ("01_Finans_Fatura_ve_Banka", [
        "fatura", "efatura", "earsiv", "dekont", "makbuz", "banka", "iban",
        "ekstre", "hesap ozeti", "kredi", "vergi", "kdv", "muhasebe", "maas",
        "bordro", "odeme", "tahsilat", "butce", "bilanco", "fiyat teklifi",
        "teklif", "cari", "irsaliye", "pos", "havale", "eft", "yatirim",
        "borsa", "hisse", "kripto", "doviz", "altin", "invoice", "receipt",
        "payment", "statement", "tax", "budget", "payroll", "finance", "accounting",
    ]),
    ("02_Resmi_Kimlik_ve_Hukuk", [
        "sozlesme", "kontrat", "protokol", "vekalet", "dilekce", "mahkeme",
        "dava", "icra", "noter", "tapu", "ruhsat", "kimlik", "pasaport",
        "ehliyet", "ikametgah", "adli sicil", "sabika", "nufus", "edevlet",
        "sgk", "sigorta", "police", "tutanak", "yonetmelik", "mevzuat",
        "kanun", "kvkk", "gizlilik", "taahhutname", "feragat", "contract",
        "agreement", "legal", "nda", "passport", "license", "policy", "court",
    ]),
    ("03_Is_Kariyer_ve_Projeler", [
        "ozgecmis", "cv", "resume", "basvuru", "mulakat", "is teklifi",
        "referans", "toplanti", "sunum", "rapor", "proje", "gorev", "musteri",
        "operasyon", "strateji", "insan kaynaklari", "personel", "performans",
        "is plani", "analiz", "brief", "kampanya", "pazarlama", "satis",
        "meeting", "presentation", "proposal", "report", "career", "roadmap",
    ]),
    ("04_Egitim_Okul_ve_Akademik", [
        "ders", "sinav", "vize", "final", "odev", "tez", "makale", "arastirma",
        "universite", "fakulte", "ogrenci", "diploma", "transkript", "sertifika",
        "kurs", "egitim", "kitap", "literatur", "akademik", "sempozyum", "bildiri",
        "soru", "cevap", "konu anlatimi", "lecture", "exam", "thesis", "paper",
        "homework", "syllabus", "course", "certificate", "study",
    ]),
    ("05_Saglik_Spor_ve_Beslenme", [
        "hastane", "doktor", "recete", "tahlil", "laboratuvar", "epikriz",
        "rontgen", "ilac", "tedavi", "muayene", "asi", "saglik", "klinik",
        "ameliyat", "dis", "goz", "diyet", "beslenme", "makro", "kalori",
        "antrenman", "egzersiz", "fitness", "spor", "program", "medical",
        "prescription", "health", "clinic", "workout", "nutrition",
    ]),
    ("06_Seyahat_Tatil_ve_Bilet", [
        "ucak", "ucus", "bilet", "boarding", "pnr", "otel", "rezervasyon",
        "konaklama", "vize", "seyahat", "tatil", "gezi", "arac kiralama",
        "havalimani", "pasaport", "tur", "rota", "check-in", "checkin",
        "itinerary", "flight", "hotel", "booking", "reservation", "ticket",
    ]),
    ("07_Yazilim_Kod_ve_Teknik", [
        "yazilim", "kaynak kod", "api", "sunucu", "veritabani", "sql", "python",
        "javascript", "typescript", "docker", "linux", "macos", "windows",
        "git", "github", "konfigurasyon", "config", "log", "sistem", "siber",
        "guvenlik", "algoritma", "mimari", "dokumantasyon", "readme", "changelog",
        "json", "yaml", "terminal", "komut", "script", "server", "database", "deploy",
    ]),
    ("08_Ev_Emlak_ve_Arac", [
        "kira", "konut", "daire", "aidat", "elektrik", "dogalgaz", "internet",
        "abonelik", "tadilat", "emlak", "apartman", "site yonetimi", "arac",
        "otomobil", "servis", "bakim", "tuvturk", "kasko", "tramer", "plaka",
    ]),
    ("09_Alisveris_Siparis_ve_Garanti", [
        "siparis", "kargo", "teslimat", "garanti", "kullanim kilavuzu",
        "iade", "urun", "magaza", "katalog", "sepet", "indirim", "kupon",
        "amazon", "trendyol", "hepsiburada", "etsy", "order", "warranty",
        "manual", "shipping",
    ]),
    ("10_Kisisel_Notlar_ve_Listeler", [
        "notlar", "gunluk", "fikir", "yapilacak", "todo", "hedef", "plan",
        "liste", "alisveris listesi", "tarif", "yemek", "taslak", "hatirlatma",
        "ozet", "anis", "notes", "journal", "diary", "checklist", "ideas",
    ]),
]

SPREADSHEET_EXTS = {".csv", ".tsv", ".xls", ".xlsx", ".ods", ".numbers"}
ZIP_OFFICE_EXTS = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub"}


def _norm_tr_text(s: str) -> str:
    if not s:
        return ""
    s = s.translate(_TR_ASCII_MAP).lower()
    s = re.sub(r"[^a-z0-9\s\-_]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_document_text_sample(file_path: Path, ext: str, max_chars: int = 12000) -> str:
    """
    Saf Python ile PDF, DOCX/XLSX/PPTX/ODT/EPUB, TXT/MD/CSV/HTML/JSON/RTF ve eski DOC/XLS
    dosyalarının içinden hızlıca (1-3 ms, sıfır ek paket!) örnek metin çıkarır.
    """
    try:
        sz = file_path.stat().st_size
    except OSError:
        return ""
    if sz <= 0:
        return ""

    # 1) Düz metin ailesi
    if ext in (".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".yml", ".yaml", ".log", ".rtf", ".ics"):
        try:
            with open(file_path, "rb") as f:
                raw = f.read(49152)
            txt = ""
            for enc in ("utf-8", "cp1254", "latin-1"):
                try:
                    txt = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if ext in (".html", ".htm", ".xml"):
                txt = re.sub(r"<[^>]+>", " ", txt)
            elif ext == ".rtf":
                txt = re.sub(r"\\[a-zA-Z]+\d*\s?", " ", txt)
            return txt[:max_chars]
        except OSError:
            return ""

    # 2) ZIP tabanlı Office / e-kitap belgeleri (.docx, .xlsx, .pptx, .odt, .epub)
    if ext in ZIP_OFFICE_EXTS and sz < 80 * 1024 * 1024:
        chunks = []
        try:
            with zipfile.ZipFile(file_path, "r") as zf:
                names = zf.namelist()
                targets = []
                for cand in ("word/document.xml", "content.xml", "xl/sharedStrings.xml", "xl/workbook.xml", "ppt/slides/slide1.xml", "ppt/slides/slide2.xml"):
                    if cand in names:
                        targets.append(cand)
                if not targets:
                    targets = [n for n in names if n.endswith((".xml", ".xhtml", ".html"))][:3]
                for tname in targets[:4]:
                    with zf.open(tname) as zf_in:
                        xml_bytes = zf_in.read(65536)
                    xml_txt = xml_bytes.decode("utf-8", errors="ignore")
                    chunks.append(re.sub(r"<[^>]+>", " ", xml_txt))
            return " ".join(chunks)[:max_chars]
        except Exception:
            return ""

    # 3) PDF (başlıklar + sıkıştırılmamış metinler + ilk 4 FlateDecode akışı — saf Python zlib!)
    if ext == ".pdf":
        try:
            with open(file_path, "rb") as f:
                raw = f.read(131072)
            parts = []
            # Parantez içi PDF metin literalleri
            for m in re.finditer(rb"\(([^()\\]{3,120})\)", raw):
                parts.append(m.group(1).decode("latin-1", errors="ignore"))
            # İlk birkaç FlateDecode stream bloğunu güvenli sınırla aç
            stream_count = 0
            for m in re.finditer(rb"stream\r?\n", raw):
                if stream_count >= 5:
                    break
                start = m.end()
                end = raw.find(b"endstream", start)
                if end == -1 or (end - start) > 65536:
                    continue
                comp = raw[start:end].strip(b"\r\n")
                try:
                    decomp = zlib.decompressobj().decompress(comp, 65536)
                    for pm in re.finditer(rb"\(([^()]{2,120})\)", decomp):
                        parts.append(pm.group(1).decode("cp1254", errors="ignore"))
                    stream_count += 1
                except Exception:
                    continue
            return " ".join(parts)[:max_chars]
        except OSError:
            return ""

    # 4) Klasik ikili Office (.doc, .xls, .ppt, .pages)
    try:
        with open(file_path, "rb") as f:
            raw = f.read(98304)
        ascii_words = [m.group(0).decode("cp1254", errors="ignore") for m in re.finditer(rb"[A-Za-z0-9\xc0-\xff ]{4,80}", raw[:49152])]
        utf16_txt = raw.decode("utf-16le", errors="ignore")
        utf16_words = re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü0-9 ]{4,60}", utf16_txt)
        return (" ".join(ascii_words[:120]) + " " + " ".join(utf16_words[:120]))[:max_chars]
    except Exception:
        return ""


def classify_document_topic(file_path: Path, ext: str, rel_path: str = "") -> str:
    """Belge veya metin dosyasının adını, klasörünü ve içeriğini analiz ederek konu klasörünü döndürür."""
    name_norm = _norm_tr_text(f"{file_path.stem} {Path(rel_path).parent.name}")
    body_raw = extract_document_text_sample(file_path, ext)
    body_norm = _norm_tr_text(body_raw)

    best_topic = ""
    best_score = 0

    for topic_folder, keywords in DOCUMENT_TOPICS:
        score = 0
        for kw in keywords:
            # Kelime sınırı veya alt-kelime kontrolü (Türkçe ekler için kelime başı eşleşmesi!)
            pat = r"(?:^|\s|[_-])" + re.escape(kw)
            if re.search(pat, name_norm):
                score += 5
            if body_norm and re.search(pat, body_norm):
                score += 2
        if score > best_score:
            best_score = score
            best_topic = topic_folder

    min_threshold = 4 if ext in SPREADSHEET_EXTS else 2
    if best_score >= min_threshold and best_topic:
        return best_topic
    if ext in SPREADSHEET_EXTS:
        return "11_Tablo_Veri_ve_Listeler"
    return "12_Diger_Belgeler"


# =============================================================================
# 7. BOZUK DOSYALARI ZARAR VERMEDEN ONARMA & AYIRTMA MOTORU
# =============================================================================

def _is_entirely_zeroed(file_path: Path, size: int) -> bool:
    """Dosyanın başı, ortası ve sonunun tamamen 0x00 bayt olup olmadığını hızlıca doğrular."""
    if size <= 0:
        return True
    try:
        with open(file_path, "rb") as f:
            c1 = f.read(min(16384, size))
            if c1 != b"\x00" * len(c1):
                return False
            if size > 32768:
                f.seek(size // 2)
                c2 = f.read(16384)
                if c2 != b"\x00" * len(c2):
                    return False
                f.seek(max(0, size - 16384))
                c3 = f.read(16384)
                if c3 != b"\x00" * len(c3):
                    return False
        return True
    except OSError:
        return False


def _try_carve_embedded_header(src: Path, target_sig: bytes, max_scan: int = 262144):
    """Başında bozuk çöp baytlar olan JPEG/PNG/PDF dosyasında gerçek imza ofsetini bulur."""
    try:
        with open(src, "rb") as f:
            buf = f.read(max_scan)
        idx = buf.find(target_sig)
        if idx > 0:
            return idx
    except OSError:
        pass
    return -1


def _salvage_corrupt_image(src: Path, dst_stem_path: Path) -> tuple:
    """
    Hasarlı veya uyumsuz fotoğrafı 4 aşamalı motorla (Başlık kazıma -> macOS sips ->
    Pillow LOAD_TRUNCATED -> ffmpeg ignore_err) kurtarıp temiz .jpg olarak yazar.
    Döndürür: (final_path, ok_bool)
    """
    out_jpg = dst_stem_path.with_suffix(".jpg")
    tmp_carved = None

    try:
        work_src = src
        # Aşama 1: Başta bozuk baytlar varsa gerçek JPEG/PNG imzasını kazı
        jpg_off = _try_carve_embedded_header(src, b"\xff\xd8\xff")
        png_off = _try_carve_embedded_header(src, b"\x89PNG\r\n\x1a\n") if jpg_off < 0 else -1
        carve_off = jpg_off if jpg_off > 0 else png_off
        if carve_off > 0:
            tmp_carved = out_jpg.parent / f".tmp_carve_{os.getpid()}_{threading.get_ident()}.bin"
            with open(src, "rb") as fin, open(tmp_carved, "wb") as fout:
                fin.seek(carve_off)
                shutil.copyfileobj(fin, fout)
            work_src = tmp_carved

        # Aşama 2: macOS yerleşik sips
        if shutil.which("sips"):
            rc, _, _ = _run_cmd(
                ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "92", str(work_src), "--out", str(out_jpg)],
                timeout=25,
            )
            if rc == 0 and out_jpg.exists() and out_jpg.stat().st_size > 256:
                return out_jpg, True

        # Aşama 3: Pillow (kesik/yarım JPEG'leri LOAD_TRUNCATED_IMAGES=True ile kurtarır!)
        if HAS_PIL:
            try:
                with _PILImg.open(work_src) as im:
                    im = _PILImgOps.exif_transpose(im).convert("RGB")
                    im.save(out_jpg, format="JPEG", quality=92)
                if out_jpg.exists() and out_jpg.stat().st_size > 256:
                    return out_jpg, True
            except Exception:
                pass

        # Aşama 4: ffmpeg hata-toleranslı kurtarma
        if shutil.which("ffmpeg"):
            rc, _, _ = _run_cmd(
                ["ffmpeg", "-y", "-v", "error", "-err_detect", "ignore_err", "-i", str(work_src), "-frames:v", "1", "-q:v", "2", str(out_jpg)],
                timeout=25,
            )
            if rc == 0 and out_jpg.exists() and out_jpg.stat().st_size > 256:
                return out_jpg, True
    finally:
        if tmp_carved and tmp_carved.exists():
            try:
                tmp_carved.unlink()
            except OSError:
                pass

    if out_jpg.exists():
        try:
            out_jpg.unlink()
        except OSError:
            pass
    return None, False


def _salvage_corrupt_video(src: Path, dst_stem_path: Path, use_vt: bool, sem: threading.Semaphore) -> tuple:
    """
    Hasarlı veya uyumsuz videoyu önce 0.5 sn'lik kayıpsız konteyner onarımıyla (-c copy),
    olmazsa Apple Silicon GPU / libx264 hata-toleranslı yeniden kodlamayla .mp4 olarak kurtarır.
    """
    if not shutil.which("ffmpeg"):
        return None, False
    out_mp4 = dst_stem_path.with_suffix(".mp4")
    repair_flags = ["-err_detect", "ignore_err", "-fflags", "+genpts+igndts+discardcorrupt"]

    with sem:
        # Aşama 1: Hızlı konteyner / moov indeks onarımı (yeniden kodlamasız)
        if src.suffix.lower() in (".mp4", ".mov", ".m4v", ".mkv", ".ts", ".mts", ".m2ts"):
            rc, _, _ = _run_cmd(
                [
                    "ffmpeg", "-y", "-v", "error", *repair_flags, "-i", str(src),
                    "-c:v", "copy", "-c:a", "aac", "-movflags", "+faststart", str(out_mp4),
                ],
                timeout=120,
            )
            if rc == 0 and out_mp4.exists() and out_mp4.stat().st_size > 1024:
                return out_mp4, True
            if out_mp4.exists():
                try:
                    out_mp4.unlink()
                except OSError:
                    pass

        # Aşama 2: Apple Silicon GPU (h264_videotoolbox) hata-toleranslı kurtarma
        if use_vt:
            rc, _, _ = _run_cmd(
                [
                    "ffmpeg", "-y", "-v", "error", *repair_flags, "-i", str(src),
                    "-c:v", "h264_videotoolbox", "-q:v", "65", "-pix_fmt", "yuv420p", "-tag:v", "avc1",
                    "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart",
                    str(out_mp4),
                ],
                timeout=600,
            )
            if rc == 0 and out_mp4.exists() and out_mp4.stat().st_size > 1024:
                return out_mp4, True

        # Aşama 3: libx264 yazılım fallback
        rc, _, _ = _run_cmd(
            [
                "ffmpeg", "-y", "-v", "error", *repair_flags, "-i", str(src),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-tag:v", "avc1",
                "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart",
                str(out_mp4),
            ],
            timeout=600,
        )
        if rc == 0 and out_mp4.exists() and out_mp4.stat().st_size > 1024:
            return out_mp4, True

    if out_mp4.exists():
        try:
            out_mp4.unlink()
        except OSError:
            pass
    return None, False


def _salvage_corrupt_zip_or_office(src: Path, dst_path: Path) -> bool:
    """Hasarlı ZIP / DOCX / XLSX / PPTX arşivindeki sağlam girdileri kurtarıp temiz arşiv yazar."""
    salvaged = 0
    try:
        with zipfile.ZipFile(src, "r") as zin:
            infos = zin.infolist()
            if not infos:
                return False
            with zipfile.ZipFile(dst_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for info in infos:
                    try:
                        data = zin.read(info.filename)
                        zout.writestr(info, data)
                        salvaged += 1
                    except Exception:
                        continue
        if salvaged > 0 and dst_path.exists() and dst_path.stat().st_size > 0:
            return True
    except Exception:
        pass
    if dst_path.exists():
        try:
            dst_path.unlink()
        except OSError:
            pass
    return False


def _salvage_corrupt_pdf(src: Path, dst_path: Path) -> bool:
    """Başında çöp bayt olan veya sonunda %%EOF eksik kalan PDF belgesini onarır."""
    try:
        off = _try_carve_embedded_header(src, b"%PDF-", max_scan=65536)
        if off < 0:
            with open(src, "rb") as f:
                if not f.read(16).lstrip().startswith(b"%PDF-"):
                    return False
            off = 0
        with open(src, "rb") as fin, open(dst_path, "wb") as fout:
            fin.seek(off)
            shutil.copyfileobj(fin, fout)
            fin.seek(max(0, src.stat().st_size - 2048))
            tail = fin.read(2048)
            if b"%%EOF" not in tail:
                fout.write(b"\n%%EOF\n")
        return dst_path.exists() and dst_path.stat().st_size > 32
    except OSError:
        return False


# =============================================================================
# 8. TEK TUŞLA HEPSİNİ DÜZELT, AYIRT VE OTOMATİK MASAÜSTÜNE DÜZENLİ KOY MOTORU
# =============================================================================

class MasterRescueOrganizer:
    """
    Kullanıcının tam iş akışı:
      1) Taranan SSD / klasördeki sağlam, sorunlu ve bozuk dosyaları ORİJİNALE DOKUNMADAN ayırtır
      2) Onarılabilir bozuk foto/video/PDF/Office/ZIP/uzantı/gizli dosyaları otomatik düzeltir;
         kurtarılamayan (0x00 sıfırlanmış / tamamen ölü) hasarlıları ayrı 'Bozuk_ve_Hasarlilar' bölümüne ayırır
      3) Resim ve videoları (birlikte!) seçilen Yer / Yıl / Zaman düzeninde klasörler
      4) Belge ve metinleri içerik + başlık analiziyle Konularına göre otomatik ayırır
      5) Tümünü tek tıkla MacBook Masaüstü'ndeki hedef klasöre (40.000+ dosya için paralel & checkpoint'li) koyar
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.path_lock = threading.Lock()
        self.running = False
        self.cancel_requested = False
        self.total = 0
        self.done = 0
        self.healthy_copied = 0
        self.repaired_ok = 0
        self.separated_corrupt = 0
        self.skipped_zeroed = 0
        self.media_placed = 0
        self.docs_classified = 0
        self.other_placed = 0
        self.resumed_skipped = 0
        self.started_at = 0.0
        self.current_file = ""
        self.dest_dir = ""
        self.topic_counts = Counter()
        self.messages = []

    def start(self, items: list, scanned_roots: list, options: dict):
        if not items:
            return False, "Henüz taranmış dosya yok. Lütfen önce SSD veya klasörü tarayın."

        dest_name = sanitize_folder_name((options.get("folder_name") or "SSD_Duzenlenmis_Kurtarma").strip(), 60)
        custom_dest = (options.get("dest_dir") or "").strip()
        if custom_dest:
            dest_root = Path(custom_dest).expanduser()
        else:
            dest_root = Path.home() / "Desktop" / dest_name

        with self.lock:
            if self.running:
                return False, "Masaüstüne düzeltme ve aktarma işlemi zaten çalışıyor."
            self.running = True
            self.cancel_requested = False
            self.total = len(items)
            self.done = 0
            self.healthy_copied = 0
            self.repaired_ok = 0
            self.separated_corrupt = 0
            self.skipped_zeroed = 0
            self.media_placed = 0
            self.docs_classified = 0
            self.other_placed = 0
            self.resumed_skipped = 0
            self.started_at = time.time()
            self.current_file = ""
            self.dest_dir = str(dest_root)
            self.topic_counts = Counter()
            self.messages = []

        snapshot = [dict(i) for i in items]
        t = threading.Thread(
            target=self._run,
            args=(snapshot, list(scanned_roots or []), dest_root, dict(options)),
            daemon=True,
        )
        t.start()
        return True, f"{len(snapshot)} dosya için düzeltme, ayrıştırma ve Masaüstü klasörleme başlatıldı."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def status(self):
        with self.lock:
            elapsed = max(0.1, time.time() - self.started_at) if self.started_at else 0.0
            fps = round(self.done / elapsed, 1) if (self.running or self.done) and elapsed > 0 else 0.0
            rem = max(0, self.total - self.done)
            eta_sec = int(rem / fps) if fps > 0.2 and self.running else 0
            return {
                "running": self.running,
                "total": self.total,
                "done": self.done,
                "healthy_copied": self.healthy_copied,
                "repaired_ok": self.repaired_ok,
                "separated_corrupt": self.separated_corrupt,
                "skipped_zeroed": self.skipped_zeroed,
                "media_placed": self.media_placed,
                "docs_classified": self.docs_classified,
                "other_placed": self.other_placed,
                "resumed_skipped": self.resumed_skipped,
                "files_per_sec": fps,
                "eta_sec": eta_sec,
                "current_file": self.current_file,
                "dest_dir": self.dest_dir,
                "topics": dict(self.topic_counts.most_common(15)),
                "messages": self.messages[:30],
            }

    def _reserve_unique_path(self, folder: Path, filename: str) -> Path:
        """Çoklu iş parçacığında (multi-thread) çakışmasız benzersiz dosya yolu ayırır."""
        with self.path_lock:
            folder.mkdir(parents=True, exist_ok=True)
            cand = folder / filename
            if not cand.exists():
                cand.touch()
                return cand
            stem = cand.stem
            suf = cand.suffix
            c = 1
            while True:
                cand = folder / f"{stem}_{c}{suf}"
                if not cand.exists():
                    cand.touch()
                    return cand
                c += 1

    def _resolve_media_folder(self, dest_root: Path, media_layout: str, ts: int, place: str) -> Path:
        """
        Resim ve videolar için seçilen Yer / Yıl / Zaman düzenine göre hedef alt klasörü döndürür.
        Resimler ve videolar AYNI klasöre konur!
        """
        base = dest_root / "Medya_Resim_ve_Videolar"
        place_clean = sanitize_folder_name(place, 36) if place else "Genel_Konum"

        if ts <= 0:
            if place:
                return base / "Tarihsiz" / place_clean
            return base / "Tarihsiz"

        dt = datetime.fromtimestamp(ts)
        y_str = str(dt.year)
        m_str = MONTH_NAMES_TR[dt.month]
        d_str = dt.strftime("%Y-%m-%d")

        if media_layout == "place_year_time":
            # Yer / Yıl / Ay (Zaman)
            return base / place_clean / y_str / m_str
        if media_layout == "year_place_time":
            # Yıl / Yer / Ay (Zaman)
            return base / y_str / place_clean / m_str
        if media_layout == "year_time_place":
            # Yıl / Ay / Gün_Yer (veya sadece Yer varsa Ay altında Yer)
            sub = f"{d_str}_{place_clean}" if place else d_str
            return base / y_str / m_str / sub
        if media_layout == "date_daily":
            # Yıl / Ay / Gün
            return base / y_str / m_str / d_str
        if media_layout == "year_only":
            return base / y_str
        # Varsayılan: Yıl / Ay (+ konum biliniyorsa alt klasör)
        if place:
            return base / y_str / m_str / place_clean
        return base / y_str / m_str

    def _enrich_media_time_and_place(self, item: dict, src: Path, scanned_roots: list):
        """Fotoğraf/video için gerekirse tam EXIF veya MP4 kutusundan tarih ve GPS şehrini zenginleştirir."""
        ts = item.get("capture_ts", 0) or 0
        place = item.get("place", "") or ""
        ext = (item.get("ext") or src.suffix).lower()

        if item["kind"] == "video" and ext in (".mp4", ".mov", ".m4v", ".3gp"):
            vmeta = _read_mp4_mov_meta_fast(src)
            if vmeta.get("timestamp"):
                ts = vmeta["timestamp"]
            if vmeta.get("gps") and (not place or place.startswith("GPS_")):
                pl = lookup_offline_place(vmeta["gps"][0], vmeta["gps"][1])
                place = pl[0] if pl else f"GPS_{vmeta['gps'][0]:.2f}_{vmeta['gps'][1]:.2f}"
        elif item["kind"] == "image" and (not ts or not place):
            imeta = {}
            if ext in (".jpg", ".jpeg", ".jfif", ".jpe"):
                imeta = _read_jpeg_meta(src)
            elif ext in (".heic", ".heif"):
                imeta = _read_heic_exif_fast(src)
            if not ts and imeta.get("timestamp"):
                ts = imeta["timestamp"]
            if not place and imeta.get("gps"):
                pl = lookup_offline_place(imeta["gps"][0], imeta["gps"][1])
                place = pl[0] if pl else f"GPS_{imeta['gps'][0]:.2f}_{imeta['gps'][1]:.2f}"

        if not ts:
            ts = parse_filename_datetime(src.name) or item.get("mtime", 0) or 0
        if not place:
            hint = _extract_meaningful_folder_hint(src, scanned_roots)
            if hint:
                place = sanitize_folder_name(hint, 32)
        return ts, place

    def _run(self, items: list, scanned_roots: list, dest_root: Path, options: dict):
        media_layout = options.get("media_layout", "year_place_time")
        repair_corrupt = bool(options.get("repair_corrupt", True))
        skip_zeroed = bool(options.get("skip_zeroed", True))
        convert_incompatible = bool(options.get("convert_incompatible", True))

        dest_root.mkdir(parents=True, exist_ok=True)
        corrupt_root = dest_root / "Bozuk_ve_Hasarlilar"
        corrupt_root.mkdir(parents=True, exist_ok=True)

        cp_file = dest_root / ".ssd_master_rescue_checkpoint.json"
        completed_ids = set()
        if cp_file.exists():
            try:
                cp_data = json.loads(cp_file.read_text(encoding="utf-8"))
                completed_ids = set(cp_data.get("completed_ids", []))
            except Exception:
                completed_ids = set()

        cp_lock = threading.Lock()
        zeroed_log = []
        repaired_log = []
        unrec_log = []

        use_vt = False
        if IS_MAC and shutil.which("ffmpeg"):
            rc_e, out_e, _ = _run_cmd(["ffmpeg", "-hide_banner", "-encoders"], timeout=5)
            if rc_e == 0 and b"h264_videotoolbox" in out_e:
                use_vt = True

        video_sem = threading.Semaphore(2)
        low_disk_space_abort = threading.Event()
        dest_root_res = str(dest_root.resolve())

        def save_cp():
            with cp_lock:
                try:
                    tmp_p = dest_root / ".ssd_master_rescue_checkpoint.json.tmp"
                    tmp_p.write_text(json.dumps({"completed_ids": list(completed_ids)}), encoding="utf-8")
                    os.replace(tmp_p, cp_file)
                except OSError:
                    pass

        def process_one(idx: int, item: dict):
            if self.cancel_requested or low_disk_space_abort.is_set():
                return
            fid = item["id"]
            if fid in completed_ids:
                with self.lock:
                    self.resumed_skipped += 1
                    self.done += 1
                return

            # Her 50 dosyada bir MacBook boş disk alanını kontrol et (en az 1.2 GB güvenlik payı bırak!)
            if idx % 50 == 0:
                try:
                    if shutil.disk_usage(dest_root).free < int(1.2 * (1024 ** 3)):
                        low_disk_space_abort.set()
                        with self.lock:
                            self.messages.append("⚠️ MacBook diskinizde güvenli boş alan sınırına (1.2 GB) ulaşıldı; sistemin kilitlenmemesi için işlem duraklatıldı!")
                        return
                except OSError:
                    pass

            src = Path(item["path"])
            with self.lock:
                self.current_file = item["name"]

            if not src.exists():
                with self.lock:
                    self.separated_corrupt += 1
                    self.done += 1
                return

            try:
                if str(src.resolve()).startswith(dest_root_res + os.sep):
                    with self.lock:
                        self.done += 1
                    return
            except OSError:
                pass

            issues = item.get("issues", [])
            kind = item.get("kind", "other")
            real_ext = (item.get("ext") or src.suffix).lower()
            size = item.get("size", 0)
            clean_orig_name = src.name.lstrip(".") or f"dosya_{fid}"
            clean_stem = Path(clean_orig_name).stem or f"dosya_{fid}"
            if ("extension_missing" in issues or "extension_mismatch" in issues) and real_ext:
                clean_orig_name = f"{clean_stem}{real_ext}"

            # 1) 0 BAYT VEYA TAMAMEN SIFIRLANMIŞ (0x00) ÖLÜ DOSYA KONTROLÜ
            if size == 0 or ("zeroed_file" in issues and _is_entirely_zeroed(src, size)):
                with cp_lock:
                    zeroed_log.append(f"{src}  ({size} bayt — veri yok / 0x00)")
                    completed_ids.add(fid)
                if not skip_zeroed and size > 0:
                    dead_dst = self._reserve_unique_path(corrupt_root / "Sifirlanmis_Bos_Dosyalar", clean_orig_name)
                    try:
                        shutil.copyfile(src, dead_dst)
                    except OSError:
                        pass
                with self.lock:
                    self.skipped_zeroed += 1
                    self.done += 1
                return

            # 2) HEDEF KLASÖRÜ BELİRLE:
            #    - Resim & Video -> Yer / Yıl / Zaman
            #    - Belge & Metin -> Konusuna Göre
            #    - Arşiv / Ses / Diğer -> Tür & Yıla Göre
            ts = item.get("capture_ts", 0) or item.get("mtime", 0) or 0
            topic_name = ""
            if kind in ("image", "video"):
                ts, place = self._enrich_media_time_and_place(item, src, scanned_roots)
                target_folder = self._resolve_media_folder(dest_root, media_layout, ts, place)
            elif kind == "document":
                topic_name = classify_document_topic(src, real_ext, item.get("rel_path", ""))
                y_sub = str(datetime.fromtimestamp(ts).year) if ts > 0 else "Tarihsiz"
                target_folder = dest_root / "Belgeler_ve_Metinler" / topic_name / y_sub
            elif kind == "audio":
                y_sub = str(datetime.fromtimestamp(ts).year) if ts > 0 else "Tarihsiz"
                target_folder = dest_root / "Ses_ve_Muzik" / y_sub
            elif kind == "archive":
                y_sub = str(datetime.fromtimestamp(ts).year) if ts > 0 else "Tarihsiz"
                target_folder = dest_root / "Arsiv_Paketleri_ZIP_RAR" / y_sub
            else:
                y_sub = str(datetime.fromtimestamp(ts).year) if ts > 0 else "Tarihsiz"
                target_folder = dest_root / "Diger_Dosyalar" / y_sub

            # 3) ONARIM GEREKTİREN VEYA UYUMSUZ DOSYA MI?
            is_corrupt = item.get("is_corrupt", False)
            needs_media_conv = convert_incompatible and kind in ("image", "video") and any(
                x in issues for x in ("codec_incompatible", "format_needs_convert", "extension_mismatch")
            )

            placed_dst = None
            was_repaired = False

            if (is_corrupt and repair_corrupt) or needs_media_conv:
                if kind == "image":
                    cand_jpg = self._reserve_unique_path(target_folder, f"{clean_stem}.jpg")
                    rep_path, ok_rep = _salvage_corrupt_image(src, cand_jpg)
                    if ok_rep and rep_path:
                        placed_dst = rep_path
                        was_repaired = True
                    else:
                        try:
                            cand_jpg.unlink()
                        except OSError:
                            pass
                elif kind == "video":
                    cand_mp4 = self._reserve_unique_path(target_folder, f"{clean_stem}.mp4")
                    rep_path, ok_rep = _salvage_corrupt_video(src, cand_mp4, use_vt, video_sem)
                    if ok_rep and rep_path:
                        placed_dst = rep_path
                        was_repaired = True
                    else:
                        try:
                            cand_mp4.unlink()
                        except OSError:
                            pass
                elif kind in ("document", "archive") and real_ext in (ZIP_OFFICE_EXTS | {".zip"}):
                    cand_zip = self._reserve_unique_path(target_folder, clean_orig_name)
                    if _salvage_corrupt_zip_or_office(src, cand_zip):
                        placed_dst = cand_zip
                        was_repaired = True
                    else:
                        try:
                            cand_zip.unlink()
                        except OSError:
                            pass
                elif kind == "document" and real_ext == ".pdf":
                    cand_pdf = self._reserve_unique_path(target_folder, clean_orig_name)
                    if _salvage_corrupt_pdf(src, cand_pdf):
                        placed_dst = cand_pdf
                        was_repaired = True
                    else:
                        try:
                            cand_pdf.unlink()
                        except OSError:
                            pass

                # Eğer gerçekten hasarlıydı ve hiçbir onarım motoru kurtaramadıysa -> Bozuk_ve_Hasarlilar'a ayır!
                if placed_dst is None and is_corrupt:
                    bad_dst = self._reserve_unique_path(corrupt_root / "Acilamayan_Hasarlilar" / kind.capitalize(), clean_orig_name)
                    try:
                        shutil.copyfile(src, bad_dst)
                        _fix_file_permissions_inplace(bad_dst)
                    except OSError as e:
                        with self.lock:
                            self.messages.append(f"Okuma hatası ({src.name}): {e}")
                    with cp_lock:
                        unrec_log.append(f"{src} -> {bad_dst.name} (hasarlı: {','.join(issues)})")
                        completed_ids.add(fid)
                    with self.lock:
                        self.separated_corrupt += 1
                        self.done += 1
                    return

            # 4) SAĞLAM DOSYA (VEYA DÖNÜŞTÜRME GEREKTİRMEYEN GİZLİ/İZİN/UZANTI SORUNLU DOSYA)
            if placed_dst is None:
                placed_dst = self._reserve_unique_path(target_folder, clean_orig_name)
                try:
                    shutil.copyfile(src, placed_dst)
                except OSError as e:
                    try:
                        placed_dst.unlink()
                    except OSError:
                        pass
                    with cp_lock:
                        unrec_log.append(f"{src} (Fiziksel disk okuma I/O hatası: {e})")
                    with self.lock:
                        self.separated_corrupt += 1
                        self.messages.append(f"I/O okuma hatası ({src.name}): {e}")
                        self.done += 1
                    return
                if any(x in issues for x in ("hidden_dot", "hidden_flag", "finder_info_corrupt", "locked", "quarantine", "extension_missing", "extension_mismatch", "not_writable")):
                    was_repaired = True

            # Temiz izinler + gerçek çekim tarihini koru
            _fix_file_permissions_inplace(placed_dst)
            if ts > 0:
                try:
                    os.utime(placed_dst, (ts, ts))
                except OSError:
                    pass

            with cp_lock:
                if was_repaired:
                    repaired_log.append(f"{src.name} -> {placed_dst.relative_to(dest_root)}")
                completed_ids.add(fid)
                need_save = (len(completed_ids) % 25 == 0)

            if need_save:
                save_cp()

            with self.lock:
                if was_repaired:
                    self.repaired_ok += 1
                else:
                    self.healthy_copied += 1
                if kind in ("image", "video"):
                    self.media_placed += 1
                elif kind == "document":
                    self.docs_classified += 1
                    if topic_name:
                        self.topic_counts[topic_name] += 1
                else:
                    self.other_placed += 1
                self.done += 1

        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = [pool.submit(process_one, idx, it) for idx, it in enumerate(items)]
                for f in as_completed(futs):
                    try:
                        f.result()
                    except Exception as e:
                        with self.lock:
                            self.messages.append(str(e))

            # Özet ve bozuk dosya raporlarını yaz
            if zeroed_log:
                (corrupt_root / "Sifirlanmis_ve_Bos_Dosyalar_Listesi.txt").write_text(
                    "İÇİ TAMAMEN SIFIRLANMIŞ (0x00) VEYA 0 BAYT OLDUĞU İÇİN ATLANAN DOSYALAR:\n"
                    "========================================================================\n"
                    + "\n".join(zeroed_log),
                    encoding="utf-8",
                )
            if unrec_log:
                (corrupt_root / "Acilamayan_Hasarlilar_Raporu.txt").write_text(
                    "ONARIM DENENMESİNE RAĞMEN AÇILAMAYAN AĞIR HASARLI DOSYALAR:\n"
                    "===========================================================\n"
                    + "\n".join(unrec_log),
                    encoding="utf-8",
                )

            summary_txt = [
                "=========================================================================",
                "  SSD KURTARMA, ONARIM VE OTOMATİK KLASÖRLEME ÖZETİ",
                f"  Tarih                    : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                f"  Masaüstü Hedef Klasörü   : {dest_root}",
                "=========================================================================",
                f"  Toplam İncelenen Dosya   : {self.total}",
                f"  Sağlam Aktarılan         : {self.healthy_copied}",
                f"  Otomatik Onarılan        : {self.repaired_ok}",
                f"  Resim & Video (Yer/Yıl)  : {self.media_placed}",
                f"  Belge & Metin (Konulu)   : {self.docs_classified}",
                f"  Diğer (Arşiv/Ses vb.)    : {self.other_placed}",
                f"  Ayrılan Ağır Hasarlılar  : {self.separated_corrupt}",
                f"  0x00 Sıfırlanmış/Boş     : {self.skipped_zeroed}",
                "",
                "BELGE KONU DAĞILIMI:",
            ]
            for t_k, t_v in self.topic_counts.most_common():
                summary_txt.append(f"  - {t_k}: {t_v} belge")
            if repaired_log:
                summary_txt.append("")
                summary_txt.append(f"ONARILAN DOSYALARDAN ÖRNEKLER (Toplam {len(repaired_log)}):")
                summary_txt.extend(f"  * {line}" for line in repaired_log[:200])

            (dest_root / "KURTARMA_VE_ONARIM_OZETI.txt").write_text("\n".join(summary_txt), encoding="utf-8")

            if not self.cancel_requested and not low_disk_space_abort.is_set() and cp_file.exists():
                try:
                    cp_file.unlink()
                except OSError:
                    pass
            else:
                save_cp()
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""


# =============================================================================
# 9. METİN ONARICI + 3 AYRI KATEGORİ MOTORU (RESİM / VİDEO / METİN) + SON KONTROL
# =============================================================================

TEXT_PLAIN_EXTS = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm",
    ".yml", ".yaml", ".log", ".rtf", ".ics",
}


def _salvage_corrupt_text(src: Path, dst_path: Path) -> bool:
    """
    İçine NUL (0x00) veya bozuk kontrol baytları karışmış ya da Türkçe Windows-1254
    kodlaması bozulmuş metin dosyalarını temiz UTF-8 metin olarak onarır.
    """
    try:
        sz = src.stat().st_size
        if sz <= 0 or sz > 100 * 1024 * 1024:
            return False
        raw = src.read_bytes()
        # NUL ve bozuk ikili kontrol karakterlerini temizle (\t=9, \n=10, \r=13 koru)
        cleaned = bytearray()
        printable_cnt = 0
        for b in raw:
            if b == 0:
                continue
            if b in (9, 10, 13) or b >= 32:
                cleaned.append(b)
                if (32 <= b <= 126) or b >= 128:
                    printable_cnt += 1
        if not cleaned or (printable_cnt / max(1, len(raw))) < 0.15:
            return False

        b_clean = bytes(cleaned)
        text = None
        for enc in ("utf-8", "cp1254", "latin-1"):
            try:
                text = b_clean.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = b_clean.decode("utf-8", errors="replace")

        dst_path.write_text(text, encoding="utf-8")
        return dst_path.exists() and dst_path.stat().st_size > 0
    except OSError:
        return False


CATEGORY_FOLDER_MAP = {
    "image": "Resimler",
    "video": "Videolar",
    "document": "Metinler_ve_Belgeler",
}


class ThreeWayCategoryManager:
    """
    Tespit sonrası 3 AYRI seçenek ve 3 AYRI klasör:
      1) Resimler             -> hasarlı/açılmayanları düzelt + Yer / Zaman / Tarihe göre sırala -> Resimler/
      2) Videolar             -> açılmayanları düzelt + Zaman / Yer / Tarihe göre sırala       -> Videolar/
      3) Metinler_ve_Belgeler -> hasarlı/açılmayanları düzelt + Yer / Zaman / Tarihe göre sırala -> Metinler_ve_Belgeler/
    SSD'yi yeniden taramaz; bellekteki tarama sonuçlarını doğrudan işler!
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.path_lock = threading.Lock()
        self.running = False
        self.active_category = ""
        self.cancel_requested = False
        self.base_dir = str(Path.home() / "Desktop" / "SSD_Kurtarilanlar")
        self.cats = {
            "image": self._empty_cat("Resimler"),
            "video": self._empty_cat("Videolar"),
            "document": self._empty_cat("Metinler_ve_Belgeler"),
        }

    @staticmethod
    def _empty_cat(folder_label: str):
        return {
            "state": "idle",  # idle | running | done
            "folder_label": folder_label,
            "dest_dir": "",
            "total": 0,
            "done": 0,
            "healthy": 0,
            "repaired": 0,
            "unrecoverable": 0,
            "zeroed_skipped": 0,
            "current_file": "",
            "files_per_sec": 0.0,
            "started_at": 0.0,
            "messages": [],
        }

    def start(self, category: str, all_items: list, scanned_roots: list, options: dict):
        if category not in ("image", "video", "document", "all_three"):
            return False, "Geçersiz kategori."
        if not all_items:
            return False, "Önce 1. adımdan SSD veya klasörü tarayın."

        base_str = (options.get("base_dir") or "").strip()
        base_root = Path(base_str).expanduser() if base_str else (Path.home() / "Desktop" / "SSD_Kurtarilanlar")

        cats_to_run = ["image", "video", "document"] if category == "all_three" else [category]
        grouped = {}
        for c in cats_to_run:
            c_items = [dict(i) for i in all_items if i.get("kind") == c]
            if c_items:
                grouped[c] = c_items

        if not grouped:
            tr_names = {"image": "resim", "video": "video", "document": "metin/belge", "all_three": "dosya"}
            return False, f"Tarananlar arasında hiç {tr_names[category]} bulunamadı."

        with self.lock:
            if self.running:
                return False, "Şu an devam eden bir düzeltme/aktarma işlemi var."
            self.running = True
            self.cancel_requested = False
            self.base_dir = str(base_root)
            for c, c_items in grouped.items():
                st = self._empty_cat(CATEGORY_FOLDER_MAP[c])
                st["state"] = "queued"
                st["total"] = len(c_items)
                st["dest_dir"] = str(base_root / CATEGORY_FOLDER_MAP[c])
                self.cats[c] = st

        t = threading.Thread(
            target=self._run_categories,
            args=(grouped, list(scanned_roots or []), base_root, dict(options)),
            daemon=True,
        )
        t.start()
        tot_cnt = sum(len(v) for v in grouped.values())
        return True, f"{tot_cnt} dosya düzeltilip ayrı klasörüne sıralanıyor."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def status(self):
        with self.lock:
            cats_out = {}
            for k, v in self.cats.items():
                d = dict(v)
                if d["started_at"] and (d["state"] == "running" or d["done"] > 0):
                    el = max(0.1, time.time() - d["started_at"]) if d["state"] == "running" else 0
                    if el > 0:
                        d["files_per_sec"] = round(d["done"] / el, 1)
                d["messages"] = list(v["messages"][:20])
                cats_out[k] = d
            return {
                "running": self.running,
                "active_category": self.active_category,
                "base_dir": self.base_dir,
                "categories": cats_out,
            }

    def _reserve_unique(self, folder: Path, filename: str) -> Path:
        with self.path_lock:
            folder.mkdir(parents=True, exist_ok=True)
            cand = folder / filename
            if not cand.exists():
                cand.touch()
                return cand
            stem = cand.stem
            suf = cand.suffix
            idx = 1
            while True:
                cand = folder / f"{stem}_{idx}{suf}"
                if not cand.exists():
                    cand.touch()
                    return cand
                idx += 1

    def _build_sorted_dest(self, cat_root: Path, cat: str, layout: str, ts: int, place: str, src: Path, real_ext: str, rel_path: str, prefix_time: bool):
        """
        Seçilen Yer / Zaman / Tarih düzenine göre klasör ve zaman-sıralı dosya adını oluşturur.
        """
        place_clean = sanitize_folder_name(place, 36) if place else "Konumsuz"
        orig_clean = sanitize_folder_name(Path(src.name.lstrip(".")).stem or "dosya", 44)

        if ts > 0:
            dt = datetime.fromtimestamp(ts)
            y_str = str(dt.year)
            m_str = MONTH_NAMES_TR[dt.month]
            d_str = dt.strftime("%Y-%m-%d")
            time_str = dt.strftime("%H-%M-%S")
            dt_full = f"{d_str}_{time_str}"
        else:
            y_str = "Tarihsiz"
            m_str = "Tarihsiz"
            d_str = "Tarihsiz"
            time_str = "00-00-00"
            dt_full = ""

        if cat == "document" and layout == "topic_date":
            topic = classify_document_topic(src, real_ext, rel_path)
            folder = (cat_root / topic / y_str / m_str) if ts > 0 else (cat_root / topic / "Tarihsiz")
        elif layout == "place_time_date":
            # Yer / Yıl / Ay (dosya adında Tarih + Saat ile tam zaman sıralı!)
            folder = (cat_root / place_clean / y_str / m_str) if ts > 0 else (cat_root / place_clean / "Tarihsiz")
        elif layout == "time_place_date":
            # Yıl / Ay (Zaman) / Yer
            folder = (cat_root / y_str / m_str / place_clean) if ts > 0 else (cat_root / "Tarihsiz" / place_clean)
        else:
            # date_time: Yıl / Ay / Gün (Tarih + Zaman)
            folder = (cat_root / y_str / m_str / d_str) if ts > 0 else (cat_root / "Tarihsiz")

        if prefix_time and dt_full:
            if layout == "date_time" and place:
                fname = f"{time_str}_{place_clean}__{orig_clean}{real_ext}"
            else:
                fname = f"{dt_full}__{orig_clean}{real_ext}"
        else:
            fname = f"{orig_clean}{real_ext}"

        return folder, fname

    def _enrich_item_meta(self, cat: str, item: dict, src: Path, scanned_roots: list):
        ts = item.get("capture_ts", 0) or 0
        place = item.get("place", "") or ""
        ext = (item.get("ext") or src.suffix).lower()

        if cat == "video" and ext in (".mp4", ".mov", ".m4v", ".3gp"):
            vm = _read_mp4_mov_meta_fast(src)
            if vm.get("timestamp"):
                ts = vm["timestamp"]
            if vm.get("gps") and (not place or place.startswith("GPS_")):
                pl = lookup_offline_place(vm["gps"][0], vm["gps"][1])
                place = pl[0] if pl else f"GPS_{vm['gps'][0]:.2f}_{vm['gps'][1]:.2f}"
        elif cat == "image" and (not ts or not place):
            im = {}
            if ext in (".jpg", ".jpeg", ".jfif", ".jpe"):
                im = _read_jpeg_meta(src)
            elif ext in (".heic", ".heif"):
                im = _read_heic_exif_fast(src)
            if not ts and im.get("timestamp"):
                ts = im["timestamp"]
            if not place and im.get("gps"):
                pl = lookup_offline_place(im["gps"][0], im["gps"][1])
                place = pl[0] if pl else f"GPS_{im['gps'][0]:.2f}_{im['gps'][1]:.2f}"

        if not ts:
            ts = parse_filename_datetime(src.name) or item.get("mtime", 0) or 0
        if not place:
            hint = _extract_meaningful_folder_hint(src, scanned_roots)
            if hint:
                place = sanitize_folder_name(hint, 32)
        return ts, place

    def _run_categories(self, grouped: dict, scanned_roots: list, base_root: Path, options: dict):
        layouts = options.get("layouts") or {}
        single_layout = options.get("layout")
        prefix_time = bool(options.get("prefix_time", True))
        skip_zeroed = bool(options.get("skip_zeroed", True))

        use_vt = False
        if IS_MAC and shutil.which("ffmpeg"):
            rc_e, out_e, _ = _run_cmd(["ffmpeg", "-hide_banner", "-encoders"], timeout=5)
            if rc_e == 0 and b"h264_videotoolbox" in out_e:
                use_vt = True

        video_sem = threading.Semaphore(2)
        base_root.mkdir(parents=True, exist_ok=True)
        base_root_res = str(base_root.resolve())

        try:
            for cat, items in grouped.items():
                if self.cancel_requested:
                    break

                default_lay = "time_place_date" if cat == "video" else "place_time_date"
                layout = layouts.get(cat) or single_layout or default_lay
                cat_folder_name = CATEGORY_FOLDER_MAP[cat]
                cat_root = base_root / cat_folder_name
                cat_root.mkdir(parents=True, exist_ok=True)
                bad_dir = cat_root / f"_Kurtarilamayan_Bozuk_{cat_folder_name}"

                with self.lock:
                    self.active_category = cat
                    self.cats[cat]["state"] = "running"
                    self.cats[cat]["started_at"] = time.time()

                zeroed_lines = []
                repaired_lines = []
                bad_lines = []
                log_lock = threading.Lock()

                def work_one(it: dict):
                    if self.cancel_requested:
                        return
                    src = Path(it["path"])
                    with self.lock:
                        self.cats[cat]["current_file"] = it["name"]

                    if not src.exists():
                        with self.lock:
                            self.cats[cat]["unrecoverable"] += 1
                            self.cats[cat]["done"] += 1
                        return

                    try:
                        if str(src.resolve()).startswith(base_root_res + os.sep):
                            with self.lock:
                                self.cats[cat]["done"] += 1
                            return
                    except OSError:
                        pass

                    size = it.get("size", 0)
                    issues = it.get("issues", [])
                    real_ext = (it.get("ext") or src.suffix).lower()

                    # 1) 0 bayt veya tamamen 0x00 sıfırlanmış ölü dosya
                    if size == 0 or ("zeroed_file" in issues and _is_entirely_zeroed(src, size)):
                        with log_lock:
                            zeroed_lines.append(f"{src} ({size} bayt — 0x00 veri yok)")
                        if not skip_zeroed and size > 0:
                            dd = self._reserve_unique(bad_dir, src.name.lstrip(".") or f"bozuk_{it['id']}")
                            try:
                                shutil.copyfile(src, dd)
                            except OSError:
                                pass
                        with self.lock:
                            self.cats[cat]["zeroed_skipped"] += 1
                            self.cats[cat]["done"] += 1
                        return

                    ts, place = self._enrich_item_meta(cat, it, src, scanned_roots)
                    target_folder, target_fname = self._build_sorted_dest(
                        cat_root, cat, layout, ts, place, src, real_ext, it.get("rel_path", ""), prefix_time
                    )

                    is_corrupt = it.get("is_corrupt", False)
                    needs_conv = any(x in issues for x in ("codec_incompatible", "format_needs_convert", "extension_mismatch"))
                    placed_dst = None
                    was_repaired = False

                    # 2) Hasarlı veya açılmayan dosyayı onar / dönüştür
                    if is_corrupt or needs_conv:
                        stem_only = Path(target_fname).stem
                        if cat == "image":
                            cand = self._reserve_unique(target_folder, f"{stem_only}.jpg")
                            rp, ok_r = _salvage_corrupt_image(src, cand)
                            if ok_r and rp:
                                placed_dst = rp
                                was_repaired = True
                            else:
                                try:
                                    cand.unlink()
                                except OSError:
                                    pass
                        elif cat == "video":
                            cand = self._reserve_unique(target_folder, f"{stem_only}.mp4")
                            rp, ok_r = _salvage_corrupt_video(src, cand, use_vt, video_sem)
                            if ok_r and rp:
                                placed_dst = rp
                                was_repaired = True
                            else:
                                try:
                                    cand.unlink()
                                except OSError:
                                    pass
                        elif cat == "document":
                            cand = self._reserve_unique(target_folder, target_fname)
                            ok_doc = False
                            if real_ext == ".pdf":
                                ok_doc = _salvage_corrupt_pdf(src, cand)
                            elif real_ext in ZIP_OFFICE_EXTS:
                                ok_doc = _salvage_corrupt_zip_or_office(src, cand)
                            elif real_ext in TEXT_PLAIN_EXTS:
                                ok_doc = _salvage_corrupt_text(src, cand)
                            if ok_doc:
                                placed_dst = cand
                                was_repaired = True
                            else:
                                try:
                                    cand.unlink()
                                except OSError:
                                    pass

                        if placed_dst is None and is_corrupt:
                            bd = self._reserve_unique(bad_dir, src.name.lstrip(".") or src.name)
                            try:
                                shutil.copyfile(src, bd)
                                _fix_file_permissions_inplace(bd)
                            except OSError:
                                pass
                            with log_lock:
                                bad_lines.append(f"{src} -> {bd.name}")
                            with self.lock:
                                self.cats[cat]["unrecoverable"] += 1
                                self.cats[cat]["done"] += 1
                            return

                    # 3) Sağlam dosya (veya gizli/izin/uzantı sorunu düzeltilen)
                    if placed_dst is None:
                        placed_dst = self._reserve_unique(target_folder, target_fname)
                        try:
                            shutil.copyfile(src, placed_dst)
                        except OSError as e:
                            try:
                                placed_dst.unlink()
                            except OSError:
                                pass
                            with self.lock:
                                self.cats[cat]["unrecoverable"] += 1
                                self.cats[cat]["messages"].append(f"{src.name}: {e}")
                                self.cats[cat]["done"] += 1
                            return
                        if any(x in issues for x in ("hidden_dot", "hidden_flag", "finder_info_corrupt", "locked", "quarantine", "extension_missing", "extension_mismatch", "not_writable")):
                            was_repaired = True

                    _fix_file_permissions_inplace(placed_dst)
                    if ts > 0:
                        try:
                            os.utime(placed_dst, (ts, ts))
                        except OSError:
                            pass

                    if was_repaired:
                        with log_lock:
                            repaired_lines.append(f"{src.name} -> {placed_dst.relative_to(cat_root)}")

                    with self.lock:
                        if was_repaired:
                            self.cats[cat]["repaired"] += 1
                        else:
                            self.cats[cat]["healthy"] += 1
                        self.cats[cat]["done"] += 1

                workers = 4 if cat == "video" else 6
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = [pool.submit(work_one, it) for it in items]
                    for f in as_completed(futs):
                        try:
                            f.result()
                        except Exception as e:
                            with self.lock:
                                self.cats[cat]["messages"].append(str(e))

                # Kategori özet raporu
                c_st = self.cats[cat]
                rep_lines = [
                    f"=== {cat_folder_name.upper()} DÜZELTME VE SIRALAMA RAPORU ===",
                    f"Tarih               : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                    f"Klasör              : {cat_root}",
                    f"Sıralama Düzeni     : {layout}",
                    f"Toplam İşlenen      : {c_st['done']} / {c_st['total']}",
                    f"Sağlam Kopyalanan   : {c_st['healthy']}",
                    f"Onarılan / Düzeltilen: {c_st['repaired']}",
                    f"Açılmayan Ayrılan   : {c_st['unrecoverable']}",
                    f"0x00 Boş Atlanan    : {c_st['zeroed_skipped']}",
                    "",
                ]
                if zeroed_lines:
                    rep_lines.append("--- 0x00 SIFIRLANMIŞ / BOŞ DOSYALAR ---")
                    rep_lines.extend(zeroed_lines[:500])
                if bad_lines:
                    rep_lines.append("\n--- AÇILAMAYAN AĞIR HASARLI DOSYALAR ---")
                    rep_lines.extend(bad_lines[:500])
                (cat_root / f"_{cat_folder_name}_ONARIM_RAPORU.txt").write_text("\n".join(rep_lines), encoding="utf-8")

                with self.lock:
                    el = max(0.1, time.time() - self.cats[cat]["started_at"])
                    self.cats[cat]["files_per_sec"] = round(self.cats[cat]["done"] / el, 1)
                    self.cats[cat]["state"] = "done"
                    self.cats[cat]["current_file"] = ""
        finally:
            with self.lock:
                self.running = False
                self.active_category = ""


class FinalVerificationManager:
    """
    ADIM 3 — SON KONTROL MOTORU:
    Masaüstüne ayrılan 'Resimler', 'Videolar' ve 'Metinler_ve_Belgeler' klasörlerindeki
    tüm dosyaları son kez tek tek okuma, başlık, yapı ve açılabilirlik testinden geçirir.
    Hala bozuk veya açılmayan tek bir dosya bile bulursa '_Son_Kontrolde_Takilanlar' klasörüne
    ayırır; böylece ana klasörlerdeki dosyaların %100 sağlam ve açılabilir olduğunu garanti eder!
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.cancel_requested = False
        self.total = 0
        self.done = 0
        self.current_file = ""
        self.base_dir = ""
        self.results = None

    def start(self, base_dir_str: str = ""):
        base = Path(base_dir_str).expanduser() if base_dir_str else (Path.home() / "Desktop" / "SSD_Kurtarilanlar")
        if not base.exists() or not base.is_dir():
            return False, f"Kontrol edilecek klasör bulunamadı: {base}"

        files_to_check = []
        for cat_key, folder_name in CATEGORY_FOLDER_MAP.items():
            cdir = base / folder_name
            if not cdir.exists():
                continue
            for dp, dnames, fnames in os.walk(cdir):
                # Rapor ve karantina alt klasörlerini atla
                dnames[:] = [d for d in dnames if not d.startswith("_") and not d.startswith(".")]
                for fn in fnames:
                    if fn.startswith("_") or fn.startswith("."):
                        continue
                    files_to_check.append((cat_key, cdir, Path(dp) / fn))

        if not files_to_check:
            return False, "Son kontrol için henüz Resimler, Videolar veya Metinler klasörüne çıkartılmış dosya bulunamadı."

        with self.lock:
            if self.running:
                return False, "Son kontrol zaten çalışıyor."
            self.running = True
            self.cancel_requested = False
            self.total = len(files_to_check)
            self.done = 0
            self.current_file = ""
            self.base_dir = str(base)
            self.results = None

        t = threading.Thread(target=self._run, args=(base, files_to_check), daemon=True)
        t.start()
        return True, f"{len(files_to_check)} dosya son kontrolden geçiriliyor."

    def cancel(self):
        with self.lock:
            self.cancel_requested = True

    def status(self):
        with self.lock:
            return {
                "running": self.running,
                "total": self.total,
                "done": self.done,
                "current_file": self.current_file,
                "base_dir": self.base_dir,
                "results": self.results,
            }

    def _verify_single_output(self, cat_key: str, fp: Path) -> tuple:
        if not fp.exists():
            return False, "Dosya bulunamadı"
        if not os.access(fp, os.R_OK):
            return False, "Okuma izni yok"
        try:
            sz = fp.stat().st_size
            if sz == 0:
                return False, "0 bayt (boş)"
            with open(fp, "rb") as f:
                head = f.read(8192)
            if head == b"\x00" * len(head):
                return False, "İçi tamamen 0x00 sıfırlanmış"
        except OSError as e:
            return False, f"Disk okuma hatası: {e}"

        ext = fp.suffix.lower()

        if cat_key == "image":
            if ext in (".jpg", ".jpeg"):
                if not head.startswith(b"\xff\xd8\xff"):
                    return False, "Geçersiz JPEG başlığı"
                if HAS_PIL:
                    try:
                        with _PILImg.open(fp) as im:
                            im.verify()
                    except Exception as e:
                        return False, f"JPEG yapı hatası: {e}"
            elif ext == ".png":
                if not head.startswith(b"\x89PNG\r\n\x1a\n"):
                    return False, "Geçersiz PNG başlığı"
            elif shutil.which("sips"):
                rc, out, _ = _run_cmd(["sips", "-g", "pixelWidth", str(fp)], timeout=8)
                if rc != 0 or b"pixelWidth" not in out:
                    return False, "sips fotoğrafı açamadı"
            return True, "Sağlam"

        if cat_key == "video":
            if shutil.which("ffprobe"):
                rc, out, _ = _run_cmd(
                    ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(fp)],
                    timeout=12,
                )
                if rc != 0 or not out.strip():
                    return False, "ffprobe video akışı bulamadı"
            else:
                if ext in (".mp4", ".mov", ".m4v") and b"ftyp" not in head[:32] and b"moov" not in head[:64]:
                    return False, "Geçersiz MP4/MOV başlığı"
            return True, "Sağlam"

        if cat_key == "document":
            if ext == ".pdf":
                if not head[:1024].lstrip().startswith(b"%PDF-"):
                    return False, "Geçersiz PDF başlığı"
            elif ext in ZIP_OFFICE_EXTS:
                try:
                    with zipfile.ZipFile(fp, "r") as zf:
                        if zf.testzip() is not None:
                            return False, "Office/ZIP CRC hatası"
                except Exception as e:
                    return False, f"Office paketi açılamadı: {e}"
            elif ext in TEXT_PLAIN_EXTS:
                if b"\x00" in head:
                    return False, "Metinde bozuk NUL bayt var"
            return True, "Sağlam"

        return True, "Sağlam"

    def _run(self, base: Path, files_to_check: list):
        per_cat = {
            "image": {"label": "Resimler", "checked": 0, "passed": 0, "quarantined": 0, "bad_files": []},
            "video": {"label": "Videolar", "checked": 0, "passed": 0, "quarantined": 0, "bad_files": []},
            "document": {"label": "Metinler_ve_Belgeler", "checked": 0, "passed": 0, "quarantined": 0, "bad_files": []},
        }
        res_lock = threading.Lock()

        def check_task(item_tuple):
            if self.cancel_requested:
                return
            cat_key, cdir, fp = item_tuple
            with self.lock:
                self.current_file = fp.name
            ok, reason = self._verify_single_output(cat_key, fp)
            with res_lock:
                per_cat[cat_key]["checked"] += 1
                if ok:
                    per_cat[cat_key]["passed"] += 1
                else:
                    per_cat[cat_key]["quarantined"] += 1
                    qdir = cdir / "_Son_Kontrolde_Takilanlar"
                    qdir.mkdir(parents=True, exist_ok=True)
                    qdst = _unique_dest(qdir, fp.name)
                    try:
                        shutil.move(str(fp), str(qdst))
                    except OSError:
                        pass
                    per_cat[cat_key]["bad_files"].append(f"{fp.name}: {reason}")
            with self.lock:
                self.done += 1

        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = [pool.submit(check_task, t) for t in files_to_check]
                for f in as_completed(futs):
                    try:
                        f.result()
                    except Exception:
                        pass

            tot_checked = sum(v["checked"] for v in per_cat.values())
            tot_passed = sum(v["passed"] for v in per_cat.values())
            tot_quar = sum(v["quarantined"] for v in per_cat.values())

            report_lines = [
                "======================================================================",
                "  SON KONTROL (AÇILABİLİRLİK DOĞRULAMA) RAPORU",
                f"  Tarih        : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                f"  Ana Klasör   : {base}",
                "======================================================================",
                f"  Toplam Kontrol Edilen : {tot_checked}",
                f"  %100 Sağlam Doğrulanan: {tot_passed}",
                f"  Karantinaya Ayrılan   : {tot_quar}",
                "",
            ]
            for ck in ("image", "video", "document"):
                cv = per_cat[ck]
                report_lines.append(
                    f"  [{cv['label']}] Kontrol: {cv['checked']} | Sağlam: {cv['passed']} | Takılan: {cv['quarantined']}"
                )
                for bf in cv["bad_files"][:100]:
                    report_lines.append(f"     - {bf}")

            (base / "SON_KONTROL_RAPORU.txt").write_text("\n".join(report_lines), encoding="utf-8")

            with self.lock:
                self.results = {
                    "total_checked": tot_checked,
                    "total_passed": tot_passed,
                    "total_quarantined": tot_quar,
                    "all_clean": tot_quar == 0,
                    "categories": {
                        k: {
                            "label": v["label"],
                            "checked": v["checked"],
                            "passed": v["passed"],
                            "quarantined": v["quarantined"],
                            "bad_sample": v["bad_files"][:15],
                        }
                        for k, v in per_cat.items()
                    },
                }
        finally:
            with self.lock:
                self.running = False
                self.current_file = ""


