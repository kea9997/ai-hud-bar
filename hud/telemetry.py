"""Lightweight read-only telemetry probe: ACPI CPU temperature + active browser/file downloads."""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

THERMAL_COUNTER = r"\Thermal Zone Information(\_TZ.THRM)\High Precision Temperature"
PDH_FMT_DOUBLE = 0x00000200
TEMP_EXTS = {".crdownload", ".part", ".!ut", ".tmp", ".incomplete"}
ACTIVE_FILE_AGE_S = 90


class PDH_FMT_COUNTERVALUE(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]


def read_cpu_temp_c():
    """Read ACPI thermal zone temperature via Win32 PDH without spawning a shell."""
    if sys.platform != "win32":
        return None
    try:
        pdh = ctypes.windll.pdh
        query = wintypes.HANDLE()
        counter = wintypes.HANDLE()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
            return None
        try:
            if pdh.PdhAddEnglishCounterW(query, THERMAL_COUNTER, 0, ctypes.byref(counter)) != 0:
                return None
            if pdh.PdhCollectQueryData(query) != 0:
                return None
            val = PDH_FMT_COUNTERVALUE()
            if pdh.PdhGetFormattedCounterValue(counter, PDH_FMT_DOUBLE, None, ctypes.byref(val)) != 0:
                return None
            raw = val.doubleValue
            if not (2000.0 <= raw <= 4000.0):
                return None
            temp_c = round((raw / 10.0) - 273.15, 1)
            if 20.0 <= temp_c <= 115.0:
                return temp_c
            return None
        finally:
            pdh.PdhCloseQuery(query)
    except Exception:
        return None


def _browser_history_paths():
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    if not local:
        return []
    candidates = [
        ("Edge", local / "Microsoft" / "Edge" / "User Data" / "Default" / "History"),
        ("Chrome", local / "Google" / "Chrome" / "User Data" / "Default" / "History"),
        ("Brave", local / "BraveSoftware" / "Brave-Browser" / "User Data" / "Default" / "History"),
        ("Whale", local / "Naver" / "Naver Whale" / "User Data" / "Default" / "History"),
    ]
    return [(label, p) for label, p in candidates if p.is_file()]


def scan_browser_downloads():
    results = []
    seen_paths = set()
    for label, db_path in _browser_history_paths():
        con = None
        try:
            con = sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0.4)
            rows = con.execute(
                "SELECT current_path, target_path, received_bytes, total_bytes, start_time "
                "FROM downloads WHERE state = 0 ORDER BY start_time DESC LIMIT 4"
            ).fetchall()
            for cur_path, tgt_path, recv_bytes, total_bytes, start_time in rows:
                p_str = cur_path or tgt_path or ""
                name = Path(tgt_path or cur_path).name if (tgt_path or cur_path) else "Download"
                recv = int(recv_bytes or 0)
                if cur_path:
                    try:
                        st = Path(cur_path).stat()
                        recv = max(recv, st.st_size)
                        seen_paths.add(str(Path(cur_path).resolve()).lower())
                    except OSError:
                        pass
                total = int(total_bytes) if (total_bytes is not None and int(total_bytes) > 0) else None
                key = f"{label}:{start_time}:{p_str}"
                results.append(
                    {
                        "key": key,
                        "name": name,
                        "receivedBytes": recv,
                        "totalBytes": total,
                        "source": label,
                    }
                )
        except Exception:
            continue
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    return results, seen_paths


def scan_temp_files(downloads_dir, seen_paths, max_age_s=ACTIVE_FILE_AGE_S):
    results = []
    if not downloads_dir:
        return results
    downloads_dir = Path(downloads_dir)
    if not downloads_dir.is_dir():
        return results
    now = time.time()

    def walk(folder, depth):
        if depth > 2:
            return
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for ent in entries:
            try:
                if ent.is_dir(follow_symlinks=False):
                    walk(Path(ent.path), depth + 1)
                elif ent.is_file(follow_symlinks=False):
                    p = Path(ent.path)
                    suf = p.suffix.lower()
                    if suf not in TEMP_EXTS:
                        continue
                    resolved = str(p.resolve()).lower()
                    if resolved in seen_paths:
                        continue
                    st = ent.stat(follow_symlinks=False)
                    if now - st.st_mtime > max_age_s:
                        continue
                    display = p.stem if suf in (".crdownload", ".part", ".!ut", ".incomplete") and p.stem else p.name
                    results.append(
                        {
                            "key": f"file:{resolved}",
                            "name": display,
                            "receivedBytes": int(st.st_size),
                            "totalBytes": None,
                            "source": "File",
                        }
                    )
            except OSError:
                continue

    walk(downloads_dir, 0)
    return results


def scan_downloads(downloads_dir=None, include_browsers=True):
    browser_items, seen = scan_browser_downloads() if include_browsers else ([], set())
    if downloads_dir is None:
        downloads_dir = Path.home() / "Downloads"
    file_items = scan_temp_files(downloads_dir, seen)
    return (browser_items + file_items)[:3]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only telemetry probe for AI HUD Bar")
    parser.add_argument("--downloads-dir", default="", help="Optional custom downloads directory")
    parser.add_argument("--no-cpu-temp", action="store_true")
    parser.add_argument("--no-downloads", action="store_true")
    args = parser.parse_args(argv)

    dl_dir = Path(args.downloads_dir) if args.downloads_dir else None
    payload = {
        "cpuTempC": None if args.no_cpu_temp else read_cpu_temp_c(),
        "downloads": [] if args.no_downloads else scan_downloads(downloads_dir=dl_dir),
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
