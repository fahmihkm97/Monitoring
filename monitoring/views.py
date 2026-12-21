import csv
import io
import json
import logging
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.urls import reverse

logger = logging.getLogger(__name__)

WIB = timezone(timedelta(hours=7))

# Ubah 3 konstanta ini jika tabel Supabase Anda memakai "waktu", "status", dan "jam_stres".
TS_COL = getattr(settings, "SUPABASE_TS_COL", "timestamp")
STATUS_COL = getattr(settings, "SUPABASE_STATUS_COL", "status_sistem")
STRESS_COL = getattr(settings, "SUPABASE_STRESS_COL", "")

LIVE_FETCH_MAX_ROWS = 1500
WINDOW_MINUTES = 45
TIME_FILTER_MAX_ROWS = 25000
CSV_MAX_ROWS = 50000
MAX_STRESS_GAP_SECONDS = 300.0
ONLINE_MAX_SECONDS = 60
DELAYED_MAX_SECONDS = 300

STATUS_IN_MAP = {
    "Aman": f"{STATUS_COL}=in.(Aman,AMAN,Normal,NORMAL)",
    "Waspada": f"{STATUS_COL}=in.(Waspada,WASPADA,Ringan,RINGAN,Peringatan,PERINGATAN)",
    "Bahaya": f"{STATUS_COL}=in.(Bahaya,BAHAYA,Kritis,KRITIS)",
}

CSS_VERSION = "20261222-noscroll"
JS_VERSION = "20261222-noscroll"
PWA_ICON_VERSION = "bgn1"
PNG_SIG = b"\x89PNG\r\n\x1a\n"
BGN_LOGO_FALLBACK_URLS = (
    "https://images.seeklogo.com/logo-png/62/1/badan-gizi-nasional-logo-png_seeklogo-621679.png",
    "https://images.seeklogo.com/logo-png/62/2/badan-gizi-nasional-logo-png_seeklogo-621679.png",
)
_REMOTE_BGN_CACHE = {"bytes": None}


def _build_select_cols():
    cols = ["id", TS_COL, "suhu", "kelembapan", "gas", "debu", STATUS_COL]
    if STRESS_COL and STRESS_COL not in cols:
        cols.append(STRESS_COL)
    return ",".join(cols)


SELECT_COLS = _build_select_cols()


def _get_supabase_config():
    url = (
        getattr(settings, "SUPABASE_URL", None)
        or os.environ.get("SUPABASE_URL", "")
    ).strip().rstrip("/")
    if url.endswith("/rest/v1"):
        url = url[:-8].rstrip("/")

    key = (
        getattr(settings, "SUPABASE_KEY", None)
        or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
        or os.environ.get("SUPABASE_ANON_KEY", "")
        or os.environ.get("SUPABASE_KEY", "")
    ).strip()
    table = (
        getattr(settings, "SUPABASE_TABLE", None)
        or os.environ.get("SUPABASE_TABLE", "sensor_history")
    ).strip()
    return url, key, table


def _to_float_or_none(val):
    if val is None or val == "":
        return None
    try:
        num = float(val)
        return None if math.isnan(num) or math.isinf(num) else num
    except (TypeError, ValueError):
        return None


def _to_int_or_none(val):
    num = _to_float_or_none(val)
    return None if num is None else int(round(num))


def _to_bool_or_default(val, default=True):
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "on", "aktif"):
        return True
    if s in ("false", "0", "no", "off", "nonaktif"):
        return False
    return default


def _compute_dew_point_margin(suhu, kelembapan):
    if suhu is None or kelembapan is None or kelembapan <= 0:
        return None, None
    rh = max(1.0, min(100.0, kelembapan))
    a, b = 17.625, 243.04
    alpha = math.log(rh / 100.0) + (a * suhu) / (b + suhu)
    if abs(a - alpha) < 1e-9:
        return None, None
    dew_point = (b * alpha) / (a - alpha)
    return dew_point, suhu - dew_point


def _classify_status(suhu, kelembapan, gas, debu, dew_margin=None):
    severity = 0  # 0=Aman, 1=Waspada, 2=Bahaya

    if suhu is not None:
        if suhu < 15.0 or suhu > 32.0:
            severity = max(severity, 2)
        elif suhu < 18.0 or suhu > 28.0:
            severity = max(severity, 1)

    if kelembapan is not None:
        if kelembapan > 75.0:
            severity = max(severity, 2)
        elif kelembapan > 68.0:
            severity = max(severity, 1)

    if gas is not None:
        if gas > 2200:
            severity = max(severity, 2)
        elif gas > 1600:
            severity = max(severity, 1)

    if debu is not None:
        if debu > 3.0:
            severity = max(severity, 2)
        elif debu > 1.5:
            severity = max(severity, 1)

    if dew_margin is None:
        _, dew_margin = _compute_dew_point_margin(suhu, kelembapan)

    if dew_margin is not None:
        if dew_margin < 1.5:
            severity = max(severity, 2)
        elif dew_margin < 3.0:
            severity = max(severity, 1)

    return ("Aman", "Waspada", "Bahaya")[severity]


def _normalize_status(raw_status, suhu, kelembapan, gas, debu):
    if raw_status:
        s = str(raw_status).strip().upper()
        if s in ("AMAN", "NORMAL"):
            return "Aman"
        if s in ("WASPADA", "RINGAN", "PERINGATAN"):
            return "Waspada"
        if s in ("BAHAYA", "KRITIS"):
            return "Bahaya"
    return _classify_status(suhu, kelembapan, gas, debu)


def _parse_timestamp_wib(raw_ts):
    if raw_ts is None or raw_ts == "":
        return None

    if isinstance(raw_ts, (int, float)):
        ts_val = float(raw_ts)
        if ts_val > 1e12:
            ts_val /= 1000.0
        try:
            return datetime.fromtimestamp(ts_val, tz=timezone.utc).astimezone(WIB)
        except (OSError, OverflowError, ValueError):
            return None

    ts_str = str(raw_ts).strip()
    if ts_str.endswith("Z"):
        ts_str = ts_str[:-1] + "+00:00"

    dt = None
    try:
        dt = datetime.fromisoformat(ts_str)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(ts_str, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(WIB)


def _format_rows(rows):
    records = []
    for row in rows:
        dt_wib = _parse_timestamp_wib(row.get(TS_COL))
        if dt_wib is None:
            continue

        raw_suhu = _to_float_or_none(row.get("suhu"))
        raw_rh = _to_float_or_none(row.get("kelembapan"))
        raw_gas = _to_int_or_none(row.get("gas"))
        raw_debu = _to_float_or_none(row.get("debu"))

        suhu = round(raw_suhu, 2) if raw_suhu is not None else None
        kelembapan = round(raw_rh, 1) if raw_rh is not None else None
        gas = raw_gas
        debu = round(raw_debu, 3) if raw_debu is not None else None
        status = _normalize_status(row.get(STATUS_COL), suhu, kelembapan, gas, debu)

        item = {
            "id": row.get("id"),
            "timestamp": dt_wib.strftime("%d/%m/%Y, %H.%M.%S"),
            "iso_date": dt_wib.strftime("%Y-%m-%d"),
            "time_short": dt_wib.strftime("%H.%M"),
            "time_hms": dt_wib.strftime("%H.%M.%S"),
            "time_colon": dt_wib.strftime("%H:%M"),
            "ts_ms": int(dt_wib.timestamp() * 1000),
            "suhu": suhu,
            "kelembapan": kelembapan,
            "gas": gas,
            "debu": debu,
            "status": status,
        }
        if STRESS_COL:
            item["jam_stres"] = _to_float_or_none(row.get(STRESS_COL))
        records.append(item)
    return records


def _parse_content_range_total(content_range):
    if content_range and "/" in content_range:
        total_str = content_range.split("/")[-1].strip()
        if total_str.isdigit():
            return int(total_str)
    return None


def _is_valid_date(date_str):
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _is_valid_time(time_str):
    try:
        datetime.strptime(time_str, "%H:%M")
        return True
    except ValueError:
        return False


def _build_date_filters(tanggal_mulai="", tanggal_selesai=""):
    parts = []
    if tanggal_mulai and _is_valid_date(tanggal_mulai):
        start_wib = datetime.strptime(tanggal_mulai, "%Y-%m-%d").replace(
            hour=0, minute=0, second=0, microsecond=0, tzinfo=WIB
        )
        start_utc = start_wib.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        parts.append(f"{TS_COL}=gte.{urllib.parse.quote(start_utc)}")

    if tanggal_selesai and _is_valid_date(tanggal_selesai):
        end_wib = datetime.strptime(tanggal_selesai, "%Y-%m-%d").replace(
            hour=23, minute=59, second=59, microsecond=999999, tzinfo=WIB
        )
        end_utc = end_wib.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        parts.append(f"{TS_COL}=lte.{urllib.parse.quote(end_utc)}")
    return parts


def _build_range_filters(tanggal_mulai="", tanggal_selesai="", jam_mulai="", jam_selesai=""):
    jm = jam_mulai if jam_mulai and _is_valid_time(jam_mulai) else ""
    js = jam_selesai if jam_selesai and _is_valid_time(jam_selesai) else ""

    same_day = (
        bool(tanggal_mulai)
        and tanggal_mulai == tanggal_selesai
        and _is_valid_date(tanggal_mulai)
    )
    can_push_time = bool(jm or js) and same_day and not (jm and js and jm > js)
    if can_push_time:
        start_str = f"{tanggal_mulai} {jm or '00:00'}"
        end_str = f"{tanggal_selesai} {js or '23:59'}"
        start_wib = datetime.strptime(start_str, "%Y-%m-%d %H:%M").replace(
            second=0, microsecond=0, tzinfo=WIB
        )
        end_wib = datetime.strptime(end_str, "%Y-%m-%d %H:%M").replace(
            second=59, microsecond=999999, tzinfo=WIB
        )
        start_utc = start_wib.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_utc = end_wib.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        return [
            f"{TS_COL}=gte.{urllib.parse.quote(start_utc)}",
            f"{TS_COL}=lte.{urllib.parse.quote(end_utc)}",
        ], True

    return _build_date_filters(tanggal_mulai, tanggal_selesai), False


def _extract_error_msg(exc, context_label):
    if isinstance(exc, TimeoutError):
        logger.error("%s timeout", context_label)
        return "Koneksi ke Supabase timeout."
    if isinstance(exc, urllib.error.HTTPError):
        detail = exc.read().decode("utf-8", errors="ignore")
        logger.error("%s HTTP %s: %s", context_label, exc.code, detail[:500])
        return "Gagal mengambil data dari Supabase."
    if isinstance(exc, urllib.error.URLError):
        logger.error("%s URLError: %s", context_label, exc.reason)
        return "Tidak dapat terhubung ke server Supabase."
    logger.exception("%s unexpected error", context_label)
    return "Terjadi kesalahan saat memproses data Supabase."


def _count_supabase_exact(url, key, table, extra_filters=None):
    encoded_table = urllib.parse.quote(table)
    query_parts = ["select=id", "limit=1"]
    if extra_filters:
        query_parts.extend(extra_filters)

    endpoint = f"{url}/rest/v1/{encoded_table}?{'&'.join(query_parts)}"
    req = urllib.request.Request(
        endpoint,
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "Prefer": "count=exact",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()
            return _parse_content_range_total(resp.headers.get("Content-Range", ""))
    except Exception as exc:
        logger.error("SPPG count error: %s", exc)
        return None


def _fetch_supabase_counts(tanggal_mulai="", tanggal_selesai=""):
    url, key, table = _get_supabase_config()
    if not url or not key:
        return None

    date_parts = _build_date_filters(tanggal_mulai, tanggal_selesai)
    queries = {
        "total": date_parts,
        "aman": date_parts + [STATUS_IN_MAP["Aman"]],
        "waspada": date_parts + [STATUS_IN_MAP["Waspada"]],
        "bahaya": date_parts + [STATUS_IN_MAP["Bahaya"]],
    }

    results = {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            name: executor.submit(_count_supabase_exact, url, key, table, filters)
            for name, filters in queries.items()
        }
        for name, fut in futures.items():
            results[name] = fut.result()

    if any(v is None for v in results.values()):
        return None
    return results


def _fetch_controls_state():
    url, key, _ = _get_supabase_config()
    if not url or not key:
        return {
            "loaded": False,
            "power": None,
            "any_sensor": None,
            "active": None,
            "reason": "konfigurasi Supabase belum lengkap",
        }

    endpoint = f"{url}/rest/v1/controls?id=eq.1&select=power,sht30,mq135,sharp&limit=1"
    req = urllib.request.Request(
        endpoint,
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
        if isinstance(rows, list) and rows:
            row = rows[0]
            power = _to_bool_or_default(row.get("power"), True)
            any_sensor = any(
                _to_bool_or_default(row.get(col), True)
                for col in ("sht30", "mq135", "sharp")
            )
            return {
                "loaded": True,
                "power": power,
                "any_sensor": any_sensor,
                "active": power and any_sensor,
                "reason": "",
            }
        return {
            "loaded": False,
            "power": None,
            "any_sensor": None,
            "active": None,
            "reason": "baris controls id=1 tidak ditemukan",
        }
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        logger.warning("Gagal membaca status controls HTTP %s: %s", exc.code, detail[:250])
        return {
            "loaded": False,
            "power": None,
            "any_sensor": None,
            "active": None,
            "reason": f"HTTP {exc.code} pada tabel controls",
        }
    except TimeoutError:
        logger.warning("Gagal membaca status controls: timeout")
        return {
            "loaded": False,
            "power": None,
            "any_sensor": None,
            "active": None,
            "reason": "timeout membaca tabel controls",
        }
    except Exception as exc:
        logger.warning("Gagal membaca status controls: %s", exc)
        return {
            "loaded": False,
            "power": None,
            "any_sensor": None,
            "active": None,
            "reason": "tabel controls gagal dibaca",
        }


def _fetch_supabase_page(
    page=1,
    page_size=50,
    extra_filters=None,
    status="Semua",
    urutan="terbaru",
):
    url, key, table = _get_supabase_config()
    if not url or not key:
        return [], 0, "Konfigurasi Supabase belum tersedia."

    page = max(1, int(page))
    page_size = max(1, min(100, int(page_size)))
    offset = (page - 1) * page_size

    encoded_table = urllib.parse.quote(table)
    order_clause = f"order={TS_COL}.asc,id.asc" if urutan == "terlama" else f"order={TS_COL}.desc,id.desc"
    query_parts = [f"select={SELECT_COLS}", order_clause]
    if extra_filters:
        query_parts.extend(extra_filters)
    if status in STATUS_IN_MAP:
        query_parts.append(STATUS_IN_MAP[status])

    endpoint = f"{url}/rest/v1/{encoded_table}?{'&'.join(query_parts)}&limit={page_size}&offset={offset}"
    req = urllib.request.Request(
        endpoint,
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "Prefer": "count=exact",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw_rows = json.loads(resp.read().decode("utf-8"))
            total_filtered = _parse_content_range_total(resp.headers.get("Content-Range", ""))
    except Exception as exc:
        return [], 0, _extract_error_msg(exc, "SPPG page fetch")

    records = _format_rows(raw_rows)
    if total_filtered is None:
        total_filtered = offset + len(records)
    return records, total_filtered, None


def _fetch_supabase_records(
    extra_filters=None,
    status="Semua",
    urutan="terbaru",
    max_rows=LIVE_FETCH_MAX_ROWS,
    detect_truncation=False,
    stop_after_window_minutes=None,
):
    url, key, table = _get_supabase_config()
    if not url or not key:
        return [], False, "Konfigurasi Supabase belum tersedia."

    encoded_table = urllib.parse.quote(table)
    order_clause = f"order={TS_COL}.asc,id.asc" if urutan == "terlama" else f"order={TS_COL}.desc,id.desc"
    query_parts = [f"select={SELECT_COLS}", order_clause]
    if extra_filters:
        query_parts.extend(extra_filters)
    if status in STATUS_IN_MAP:
        query_parts.append(STATUS_IN_MAP[status])

    target_rows = max_rows + 1 if detect_truncation else max_rows
    batch_size = min(1000, target_rows)
    all_rows = []
    offset = 0

    while len(all_rows) < target_rows:
        limit = min(batch_size, target_rows - len(all_rows))
        endpoint = f"{url}/rest/v1/{encoded_table}?{'&'.join(query_parts)}&limit={limit}&offset={offset}"
        req = urllib.request.Request(
            endpoint,
            headers={
                "apikey": key,
                "Authorization": f"Bearer {key}",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                chunk = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return [], False, _extract_error_msg(exc, "SPPG records fetch")

        if not chunk:
            break
        all_rows.extend(chunk)
        offset += len(chunk)

        if len(chunk) < limit:
            break

        if stop_after_window_minutes and urutan == "terbaru":
            newest_dt = _parse_timestamp_wib(all_rows[0].get(TS_COL))
            oldest_dt = _parse_timestamp_wib(all_rows[-1].get(TS_COL))
            if (
                newest_dt
                and oldest_dt
                and (newest_dt - oldest_dt).total_seconds() >= (stop_after_window_minutes * 60)
            ):
                break

    truncated = False
    if detect_truncation and len(all_rows) > max_rows:
        truncated = True
        all_rows = all_rows[:max_rows]

    return _format_rows(all_rows), truncated, None


def _filter_records(records, jam_mulai="", jam_selesai=""):
    jm = jam_mulai if jam_mulai and _is_valid_time(jam_mulai) else ""
    js = jam_selesai if jam_selesai and _is_valid_time(jam_selesai) else ""
    if not jm and not js:
        return records

    filtered = []
    for r in records:
        t_colon = r["time_colon"]
        if jm and js and jm > js:
            if not (t_colon >= jm or t_colon <= js):
                continue
        else:
            if jm and t_colon < jm:
                continue
            if js and t_colon > js:
                continue
        filtered.append(r)
    return filtered


def _extract_last_window(records, minutes=WINDOW_MINUTES):
    if not records:
        return []
    cutoff_ms = records[0]["ts_ms"] - (minutes * 60 * 1000)
    return [r for r in records if r["ts_ms"] >= cutoff_ms]


def _compute_stress_hours(records):
    if not records:
        return 0.0
    if STRESS_COL and records[0].get("jam_stres") is not None:
        return round(float(records[0]["jam_stres"]), 2)

    asc = sorted(records, key=lambda r: r["ts_ms"])
    total_seconds = 0.0
    for i in range(len(asc) - 1):
        if asc[i]["status"] in ("Waspada", "Bahaya"):
            delta_s = (asc[i + 1]["ts_ms"] - asc[i]["ts_ms"]) / 1000.0
            if 0.0 < delta_s <= MAX_STRESS_GAP_SECONDS:
                total_seconds += delta_s
    return round(total_seconds / 3600.0, 2)


def _compute_metrics(window_records, latest_record=None):
    top = latest_record or (window_records[0] if window_records else None)
    if top is None:
        return {
            "has_data": False,
            "latest": {
                "suhu": None,
                "kelembapan": None,
                "gas": None,
                "debu": None,
                "suhu_text": "–",
                "kelembapan_text": "–",
                "gas_text": "–",
                "debu_text": "–",
                "status": "Aman",
            },
            "dew_point": "–",
            "dew_margin": "–",
            "dew_margin_num": None,
            "stress_hours": "–",
            "updated_label": "Belum ada data",
            "updated_at": "--.--.--",
            "updated_at_full": "--.--.--",
            "updated_iso_date": "",
        }

    dew_point, dew_margin = _compute_dew_point_margin(top["suhu"], top["kelembapan"])
    stress_hours = _compute_stress_hours(window_records or [top])

    return {
        "has_data": True,
        "latest": {
            "suhu": top["suhu"],
            "kelembapan": top["kelembapan"],
            "gas": top["gas"],
            "debu": top["debu"],
            "suhu_text": f"{top['suhu']:.2f}" if top["suhu"] is not None else "–",
            "kelembapan_text": f"{top['kelembapan']:.1f}" if top["kelembapan"] is not None else "–",
            "gas_text": str(top["gas"]) if top["gas"] is not None else "–",
            "debu_text": f"{top['debu']:.3f}" if top["debu"] is not None else "–",
            "status": top["status"],
        },
        "dew_point": f"{dew_point:.1f}" if dew_point is not None else "–",
        "dew_margin": f"{dew_margin:.1f}" if dew_margin is not None else "–",
        "dew_margin_num": round(dew_margin, 2) if dew_margin is not None else None,
        "stress_hours": f"{stress_hours:.2f}",
        "updated_label": "Diperbarui pukul",
        "updated_at": top["time_hms"],
        "updated_at_full": f"{top['timestamp']} WIB",
        "updated_iso_date": top["iso_date"],
    }


def _compute_device_status(latest_record, controls_state):
    ctrl_loaded = bool(controls_state and controls_state.get("loaded"))
    power_active = controls_state.get("active") if ctrl_loaded else None
    ctrl_reason = (controls_state or {}).get("reason", "")

    if latest_record is None:
        if ctrl_loaded and power_active is False:
            reason = (
                "Power utama mati."
                if controls_state.get("power") is False
                else "Semua sensor nonaktif."
            )
            return {
                "state": "standby",
                "label": "Standby · Power OFF",
                "age_seconds": None,
                "last_seen": "--.--.--",
                "detail": f"Belum ada data. {reason}",
            }
        note = f" ({ctrl_reason})" if ctrl_reason else ""
        return {
            "state": "offline",
            "label": "Offline",
            "age_seconds": None,
            "last_seen": "--.--.--",
            "detail": f"Belum ada data masuk dari perangkat ESP32{note}.",
        }

    now_ms = datetime.now(timezone.utc).timestamp() * 1000.0
    age_seconds = max(0, int((now_ms - latest_record["ts_ms"]) / 1000.0))
    last_time = latest_record["time_hms"]

    if age_seconds <= ONLINE_MAX_SECONDS:
        return {
            "state": "online",
            "label": f"Online · {last_time}",
            "age_seconds": age_seconds,
            "last_seen": last_time,
            "detail": f"Data terakhir masuk {age_seconds} detik lalu ({latest_record['timestamp']} WIB).",
        }

    if ctrl_loaded and power_active is False:
        reason = (
            "Power utama mati"
            if controls_state.get("power") is False
            else "Semua sensor nonaktif"
        )
        return {
            "state": "standby",
            "label": "Standby · Power OFF",
            "age_seconds": age_seconds,
            "last_seen": last_time,
            "detail": f"{reason}. Data terakhir {latest_record['timestamp']} WIB.",
        }

    if age_seconds <= DELAYED_MAX_SECONDS:
        mins = max(1, age_seconds // 60)
        return {
            "state": "delayed",
            "label": f"Tertunda · {last_time}",
            "age_seconds": age_seconds,
            "last_seen": last_time,
            "detail": f"Tidak ada data baru sekitar {mins} menit ({latest_record['timestamp']} WIB).",
        }

    mins = age_seconds // 60
    ctrl_note = (
        f"Status kontrol belum terbaca ({ctrl_reason})"
        if not ctrl_loaded and ctrl_reason
        else "Status kontrol belum terbaca"
        if not ctrl_loaded
        else "Power dan sensor aktif di tabel controls"
    )
    return {
        "state": "offline",
        "label": f"Offline · {last_time}",
        "age_seconds": age_seconds,
        "last_seen": last_time,
        "detail": f"Tidak ada data baru selama {mins} menit. {ctrl_note}. Data terakhir {latest_record['timestamp']} WIB.",
    }


def _sensor_dot_state(sensor_type, val):
    if val is None:
        return "is-muted"
    if sensor_type == "suhu":
        if val < 15.0 or val > 32.0:
            return "is-danger"
        if val < 18.0 or val > 28.0:
            return "is-warn"
        return ""
    if sensor_type == "kelembapan":
        if val > 75.0:
            return "is-danger"
        if val > 68.0:
            return "is-warn"
        return ""
    if sensor_type == "gas":
        if val > 2200:
            return "is-danger"
        if val > 1600:
            return "is-warn"
        return ""
    if sensor_type == "debu":
        if val > 3.0:
            return "is-danger"
        if val > 1.5:
            return "is-warn"
        return ""
    return ""


def _apply_status_display(metrics, device_status):
    state = (device_status or {}).get("state")
    if not metrics.get("has_data"):
        metrics["updated_label"] = "Belum ada data"
        metrics["updated_at"] = "--.--.--"
    else:
        today_iso = datetime.now(WIB).strftime("%Y-%m-%d")
        is_stale_day = metrics.get("updated_iso_date") != today_iso
        if state in ("standby", "offline") or is_stale_day:
            metrics["updated_label"] = "Data terakhir"
            metrics["updated_at"] = metrics["updated_at_full"]
        else:
            metrics["updated_label"] = "Diperbarui pukul"
            metrics["updated_at"] = f"{metrics['updated_at']} WIB"

    if state not in ("standby", "offline"):
        return metrics

    label = "Nonaktif (Power OFF)" if state == "standby" else "Offline"
    metrics["latest"] = {
        **metrics["latest"],
        "suhu_text": "–",
        "kelembapan_text": "–",
        "gas_text": "–",
        "debu_text": "–",
        "status": label,
    }
    metrics["dew_point"] = "–"
    metrics["dew_margin"] = "–"
    metrics["dew_margin_num"] = None
    metrics["stress_hours"] = "–"
    return metrics


def index(request):
    with ThreadPoolExecutor(max_workers=3) as executor:
        fut_records = executor.submit(
            _fetch_supabase_records,
            max_rows=LIVE_FETCH_MAX_ROWS,
            stop_after_window_minutes=WINDOW_MINUTES,
        )
        fut_counts = executor.submit(_fetch_supabase_counts)
        fut_ctrl = executor.submit(_fetch_controls_state)
        records, _, error_msg = fut_records.result()
        counts = fut_counts.result()
        controls_state = fut_ctrl.result()

    chart_records = _extract_last_window(records, WINDOW_MINUTES)
    table_records = records[:50]
    latest_rec = records[0] if records else None
    metrics = _compute_metrics(chart_records, latest_rec)
    device_status = _compute_device_status(latest_rec, controls_state)
    metrics = _apply_status_display(metrics, device_status)

    latest = metrics["latest"]
    if device_status["state"] in ("standby", "offline"):
        sensor_dots = {
            "suhu": "is-muted",
            "kelembapan": "is-muted",
            "gas": "is-muted",
            "debu": "is-muted",
        }
    else:
        sensor_dots = {
            "suhu": _sensor_dot_state("suhu", latest["suhu"]),
            "kelembapan": _sensor_dot_state("kelembapan", latest["kelembapan"]),
            "gas": _sensor_dot_state("gas", latest["gas"]),
            "debu": _sensor_dot_state("debu", latest["debu"]),
        }

    context = {
        "css_version": CSS_VERSION,
        "js_version": JS_VERSION,
        "icon_version": PWA_ICON_VERSION,
        "has_stress_col": bool(STRESS_COL),
        "latest": latest,
        "sensor_dots": sensor_dots,
        "dew_point": metrics["dew_point"],
        "dew_margin": metrics["dew_margin"],
        "stress_hours": metrics["stress_hours"],
        "updated_label": metrics["updated_label"],
        "updated_at": metrics["updated_at"],
        "device_status": device_status,
        "supabase_error": error_msg or "",
        "initial_chart_records": chart_records,
        "initial_table_records": table_records,
        "initial_counts": counts,
        "initial_meta": {
            "supabaseError": error_msg or "",
            "deviceStatus": device_status,
            "latest": latest,
            "dewPoint": metrics["dew_point"],
            "dewMargin": metrics["dew_margin"],
            "stressHours": metrics["stress_hours"],
            "updatedLabel": metrics["updated_label"],
            "updatedAt": metrics["updated_at"],
        },
    }
    return render(request, "monitoring.html", context)


def api_data(request):
    mode = request.GET.get("mode", "riwayat").strip().lower()

    if mode == "monitoring":
        with ThreadPoolExecutor(max_workers=2) as executor:
            fut_records = executor.submit(
                _fetch_supabase_records,
                max_rows=LIVE_FETCH_MAX_ROWS,
                stop_after_window_minutes=WINDOW_MINUTES,
            )
            fut_ctrl = executor.submit(_fetch_controls_state)
            records, _, error_msg = fut_records.result()
            controls_state = fut_ctrl.result()

        if error_msg:
            return JsonResponse({"error": error_msg}, status=502)

        chart_records = _extract_last_window(records, WINDOW_MINUTES)
        latest_rec = records[0] if records else None
        metrics = _compute_metrics(chart_records, latest_rec)
        device_status = _compute_device_status(latest_rec, controls_state)
        metrics = _apply_status_display(metrics, device_status)

        return JsonResponse({
            "mode": "monitoring",
            "chart_records": chart_records,
            "latest": metrics["latest"],
            "dew_point": metrics["dew_point"],
            "dew_margin": metrics["dew_margin"],
            "stress_hours": metrics["stress_hours"],
            "updated_label": metrics["updated_label"],
            "updated_at": metrics["updated_at"],
            "device_status": device_status,
        })

    tanggal_mulai = request.GET.get("tanggal_mulai", "").strip()
    tanggal_selesai = request.GET.get("tanggal_selesai", "").strip()
    jam_mulai = request.GET.get("jam_mulai", "").strip()
    jam_selesai = request.GET.get("jam_selesai", "").strip()
    status = request.GET.get("status", "Semua").strip() or "Semua"
    urutan = request.GET.get("urutan", "terbaru").strip() or "terbaru"
    include_counts = request.GET.get("include_counts", "") == "1"

    try:
        page = max(1, int(request.GET.get("page", "1")))
    except ValueError:
        page = 1
    try:
        page_size = max(1, min(100, int(request.GET.get("page_size", "50"))))
    except ValueError:
        page_size = 50

    range_filters, time_pushed = _build_range_filters(
        tanggal_mulai, tanggal_selesai, jam_mulai, jam_selesai
    )
    need_time_scan = bool(jam_mulai or jam_selesai) and not time_pushed
    truncated = False

    if need_time_scan:
        raw_subset, truncated, error_msg = _fetch_supabase_records(
            extra_filters=range_filters,
            status=status,
            urutan=urutan,
            max_rows=TIME_FILTER_MAX_ROWS,
            detect_truncation=True,
        )
        if error_msg:
            return JsonResponse({"error": error_msg, "records": []}, status=502)

        filtered_subset = _filter_records(raw_subset, jam_mulai=jam_mulai, jam_selesai=jam_selesai)
        total_filtered = len(filtered_subset)
        start = (page - 1) * page_size
        page_records = filtered_subset[start:start + page_size]
    else:
        page_records, total_filtered, error_msg = _fetch_supabase_page(
            page=page,
            page_size=page_size,
            extra_filters=range_filters,
            status=status,
            urutan=urutan,
        )
        if error_msg:
            return JsonResponse({"error": error_msg, "records": []}, status=502)

    counts = (
        _fetch_supabase_counts(tanggal_mulai=tanggal_mulai, tanggal_selesai=tanggal_selesai)
        if include_counts
        else None
    )

    return JsonResponse({
        "mode": "riwayat",
        "records": page_records,
        "total_filtered": total_filtered,
        "page": page,
        "page_size": page_size,
        "counts": counts,
        "truncated": truncated,
        "max_scan_rows": TIME_FILTER_MAX_ROWS if need_time_scan else None,
    })


def download_csv(request):
    tanggal_mulai = request.GET.get("tanggal_mulai", "").strip()
    tanggal_selesai = request.GET.get("tanggal_selesai", "").strip()
    jam_mulai = request.GET.get("jam_mulai", "").strip()
    jam_selesai = request.GET.get("jam_selesai", "").strip()
    status = request.GET.get("status", "Semua").strip() or "Semua"
    urutan = request.GET.get("urutan", "terbaru").strip() or "terbaru"

    range_filters, time_pushed = _build_range_filters(
        tanggal_mulai, tanggal_selesai, jam_mulai, jam_selesai
    )
    records, truncated, error_msg = _fetch_supabase_records(
        extra_filters=range_filters,
        status=status,
        urutan=urutan,
        max_rows=CSV_MAX_ROWS,
        detect_truncation=True,
    )
    if error_msg:
        return HttpResponse(error_msg, status=502, content_type="text/plain; charset=utf-8")

    filtered = (
        records
        if time_pushed or not (jam_mulai or jam_selesai)
        else _filter_records(records, jam_mulai=jam_mulai, jam_selesai=jam_selesai)
    )

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="riwayat_sppg.csv"'
    response["X-SPPG-Row-Count"] = str(len(filtered))
    if truncated:
        response["X-SPPG-Truncated"] = "true"
        response["X-SPPG-Max-Rows"] = str(CSV_MAX_ROWS)

    writer = csv.writer(response)
    writer.writerow(["No", "Tanggal dan Waktu", "Suhu (C)", "Kelembapan (%)", "Gas (ADC)", "Debu (ug/m3)", "Status"])
    for idx, r in enumerate(filtered, start=1):
        writer.writerow([
            idx,
            r["timestamp"],
            f"{r['suhu']:.2f}" if r["suhu"] is not None else "",
            f"{r['kelembapan']:.1f}" if r["kelembapan"] is not None else "",
            r["gas"] if r["gas"] is not None else "",
            f"{r['debu']:.3f}" if r["debu"] is not None else "",
            r["status"],
        ])
    return response


# --- PWA (Manifest, Service Worker, & Ikon Logo BGN) ---

def _find_local_icon_bytes(filename):
    candidate = Path(__file__).resolve().parent / "static" / filename
    if candidate.is_file():
        try:
            return candidate.read_bytes()
        except OSError as exc:
            logger.warning("Gagal membaca ikon lokal %s: %s", candidate, exc)

    found = finders.find(filename)
    if found:
        try:
            return Path(found).read_bytes()
        except OSError as exc:
            logger.warning("Gagal membaca static ikon %s: %s", found, exc)
    return None


def _is_valid_image_bytes(data):
    if not data:
        return False
    return (
        data.startswith(PNG_SIG)
        or data.startswith(b"\xff\xd8\xff")
        or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    )


def _compose_bgn_icon(raw_bytes, size, maskable=False):
    try:
        from PIL import Image
    except ImportError:
        return raw_bytes, False

    try:
        with Image.open(io.BytesIO(raw_bytes)) as src:
            img = src.convert("RGBA")
            bbox = img.getbbox()
            if bbox:
                img = img.crop(bbox)

            # Maskable ±74% agar aman dari crop lingkaran/squircle Android;
            # any ±90% agar logo terlihat penuh dan tajam di home screen & header.
            target_ratio = 0.74 if maskable else 0.90
            max_dim = max(1, int(round(size * target_ratio)))
            scale = max_dim / max(img.width, img.height)
            new_w = max(1, int(round(img.width * scale)))
            new_h = max(1, int(round(img.height * scale)))
            resample = getattr(Image, "Resampling", Image).LANCZOS
            img = img.resize((new_w, new_h), resample)

            canvas = Image.new("RGBA", (size, size), (255, 255, 255, 255))
            offset_x = (size - img.width) // 2
            offset_y = (size - img.height) // 2
            canvas.paste(img, (offset_x, offset_y), img)

            out = io.BytesIO()
            canvas.convert("RGB").save(out, format="PNG", optimize=True)
            return out.getvalue(), True
    except Exception as exc:
        logger.warning("Gagal memproses ukuran ikon BGN: %s", exc)
        return raw_bytes, False


def _download_bgn_logo_fallback():
    if _REMOTE_BGN_CACHE["bytes"]:
        return _REMOTE_BGN_CACHE["bytes"]

    for logo_url in BGN_LOGO_FALLBACK_URLS:
        req = urllib.request.Request(
            logo_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; SPPG-Monitor/1.0)"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                data = resp.read()
            if ("image/" in ctype or not ctype) and _is_valid_image_bytes(data):
                _REMOTE_BGN_CACHE["bytes"] = data
                return data
        except Exception as exc:
            logger.warning("Gagal mengunduh fallback logo BGN dari %s: %s", logo_url, exc)
    return None


def _get_bgn_icon_png(size, maskable=False):
    # 1. File PNG lokal presisi ukuran (tanpa perlu Pillow).
    if maskable:
        exact_maskable = _find_local_icon_bytes(f"logo-bgn-maskable-{size}.png")
        if exact_maskable and exact_maskable.startswith(PNG_SIG):
            return exact_maskable, "local-exact"

    exact_any = _find_local_icon_bytes(f"logo-bgn-{size}.png")
    if exact_any and exact_any.startswith(PNG_SIG):
        if maskable:
            png_bytes, was_composed = _compose_bgn_icon(exact_any, size, maskable=True)
            return png_bytes, ("local-exact-padded" if was_composed else "local-exact")
        return exact_any, "local-exact"

    # 2. Satu file master lokal (monitoring/static/logo-bgn.png).
    master_bytes = _find_local_icon_bytes("logo-bgn.png")
    if master_bytes:
        png_bytes, was_composed = _compose_bgn_icon(master_bytes, size, maskable=maskable)
        if was_composed or png_bytes.startswith(PNG_SIG):
            return png_bytes, ("local-master" if was_composed else "local-master-raw")

    # 3. Fallback sementara dari seeklogo.com.
    remote_bytes = _download_bgn_logo_fallback()
    if remote_bytes:
        png_bytes, was_composed = _compose_bgn_icon(remote_bytes, size, maskable=maskable)
        if was_composed or png_bytes.startswith(PNG_SIG):
            return png_bytes, ("remote-fallback-resized" if was_composed else "remote-fallback")

    return None, "missing"


def _serve_pwa_icon(size, maskable=False):
    if size not in (192, 512):
        return HttpResponse(status=404)

    png_bytes, source = _get_bgn_icon_png(size, maskable=maskable)
    if not png_bytes:
        return HttpResponse(
            "File logo BGN belum tersedia di monitoring/static/.",
            status=404,
            content_type="text/plain; charset=utf-8",
        )

    response = HttpResponse(png_bytes, content_type="image/png")
    response["Cache-Control"] = (
        "public, max-age=86400" if source.startswith("local") else "public, max-age=300"
    )
    response["X-SPPG-Icon-Source"] = source
    return response


def pwa_icon(request, size):
    return _serve_pwa_icon(size, maskable=False)


def pwa_icon_maskable(request, size):
    return _serve_pwa_icon(size, maskable=True)


def pwa_manifest(request):
    start_url = reverse("monitoring:index")
    ver = f"?v={PWA_ICON_VERSION}"
    icon_192 = f"{reverse('monitoring:pwa_icon', args=[192])}{ver}"
    icon_512 = f"{reverse('monitoring:pwa_icon', args=[512])}{ver}"
    maskable_192 = f"{reverse('monitoring:pwa_icon_maskable', args=[192])}{ver}"
    maskable_512 = f"{reverse('monitoring:pwa_icon_maskable', args=[512])}{ver}"

    manifest = {
        "id": start_url,
        "name": "Jaga Pangan — Monitoring Gudang Kering SPPG",
        "short_name": "Jaga Pangan",
        "description": "Sistem monitoring suhu, kelembapan, gas, dan debu gudang kering SPPG.",
        "lang": "id",
        "start_url": start_url,
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait-primary",
        "background_color": "#f4f7fd",
        "theme_color": "#0c2461",
        "icons": [
            {"src": icon_192, "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": maskable_192, "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
            {"src": icon_512, "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": maskable_512, "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    response = JsonResponse(
        manifest,
        content_type="application/manifest+json; charset=utf-8",
    )
    response["Cache-Control"] = "no-cache"
    return response


def pwa_sw(request):
    ver = f"?v={PWA_ICON_VERSION}"
    precache_urls = [
        f"{static('monitoring.css')}?v={CSS_VERSION}",
        f"{static('monitoring.js')}?v={JS_VERSION}",
        f"{reverse('monitoring:pwa_icon', args=[192])}{ver}",
        f"{reverse('monitoring:pwa_icon', args=[512])}{ver}",
        f"{reverse('monitoring:pwa_icon_maskable', args=[192])}{ver}",
        f"{reverse('monitoring:pwa_icon_maskable', args=[512])}{ver}",
    ]
    sw_path = Path(__file__).resolve().parent / "sw.js"
    try:
        sw_script = sw_path.read_text(encoding="utf-8")
    except OSError:
        logger.error("File sw.js tidak ditemukan di %s", sw_path)
        return HttpResponse(
            "Service worker file not found.",
            status=500,
            content_type="text/plain; charset=utf-8",
        )

    sw_script = re.sub(
        r"const PRECACHE_URLS\s*=\s*\[[\s\S]*?\];",
        lambda _: f"const PRECACHE_URLS = {json.dumps(precache_urls)};",
        sw_script,
        count=1,
    )
    response = HttpResponse(sw_script, content_type="application/javascript; charset=utf-8")
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response
