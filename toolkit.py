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

from collections import defaultdict
import hashlib
import json
import os
import platform
import plistlib
import shutil
import subprocess
import threading
import time
from pathlib import Path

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
