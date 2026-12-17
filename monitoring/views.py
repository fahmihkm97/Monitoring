import csv
import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render

WIB = timezone(timedelta(hours=7))

DEFAULT_CONTROLS = {
    "auto_mode": True,
    "exhaust_fan": False,
    "dehumidifier": False,
    "air_purifier": False,
    "buzzer": False,
}

STATUS_IN_MAP = {
    "Aman": "status_sistem=in.(Aman,AMAN,Normal,NORMAL)",
    "Waspada": "status_sistem=in.(Waspada,WASPADA,Ringan,RINGAN,Peringatan,PERINGATAN)",
    "Bahaya": "status_sistem=in.(Bahaya,BAHAYA,Kritis,KRITIS)",
}


def _get_supabase_config():
    url = (
        getattr(settings, "SUPABASE_URL", None)
        or os.environ.get("SUPABASE_URL", "")
    ).strip().rstrip("/")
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


def _classify_status(suhu, kelembapan, gas, debu):
    if suhu >= 28.0 or kelembapan >= 74.0 or gas >= 600 or debu >= 35.0:
        return "Bahaya"
    if suhu >= 26.0 or kelembapan >= 66.0 or gas >= 455 or debu >= 18.0:
        return "Waspada"
    return "Aman"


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
    if not raw_ts:
        return None
    ts_str = str(raw_ts).strip()
    if ts_str.endswith("Z"):
        ts_str = ts_str[:-1] + "+00:00"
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


def _to_float(val, default=0.0):
    try:
        num = float(val)
        return default if math.isnan(num) or math.isinf(num) else num
    except (TypeError, ValueError):
        return default


def _to_int(val, default=0):
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default


def _format_rows(rows):
    records = []
    for row in rows:
        dt_wib = _parse_timestamp_wib(row.get("timestamp"))
        if dt_wib is None:
            continue
        suhu = round(_to_float(row.get("suhu")), 2)
        kelembapan = round(_to_float(row.get("kelembapan")), 1)
        gas = _to_int(row.get("gas"))
        debu = round(_to_float(row.get("debu")), 2)
        status = _normalize_status(row.get("status_sistem"), suhu, kelembapan, gas, debu)

        records.append({
            "id": row.get("id"),
            "timestamp": dt_wib.strftime("%d/%m/%Y, %H.%M.%S"),
            "iso_date": dt_wib.strftime("%Y-%m-%d"),
            "time_short": dt_wib.strftime("%H.%M"),
            "suhu": suhu,
            "kelembapan": kelembapan,
            "gas": gas,
            "debu": debu,
            "status": status,
        })
    return records


def _parse_content_range_total(content_range):
    if content_range and "/" in content_range:
        total_str = content_range.split("/")[-1].strip()
        if total_str.isdigit():
            return int(total_str)
    return None


def _build_date_filters(tanggal_mulai="", tanggal_selesai=""):
    parts = []
    if tanggal_mulai:
        try:
            start_wib = datetime.strptime(tanggal_mulai, "%Y-%m-%d").replace(
                hour=0, minute=0, second=0, microsecond=0, tzinfo=WIB
            )
            start_utc = start_wib.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            parts.append(f"timestamp=gte.{urllib.parse.quote(start_utc)}")
        except ValueError:
            pass

    if tanggal_selesai:
        try:
            end_wib = datetime.strptime(tanggal_selesai, "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, microsecond=999999, tzinfo=WIB
            )
            end_utc = end_wib.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            parts.append(f"timestamp=lte.{urllib.parse.quote(end_utc)}")
        except ValueError:
            pass
    return parts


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
        print(f"[SPPG count error] {exc}")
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


def _fetch_supabase_page(
    page=1,
    page_size=10,
    tanggal_mulai="",
    tanggal_selesai="",
    status="Semua",
    urutan="terbaru",
):
    url, key, table = _get_supabase_config()
    if not url or not key:
        return [], 0, "Konfigurasi SUPABASE_URL / SUPABASE_KEY belum diisi."

    page = max(1, int(page))
    page_size = max(1, min(100, int(page_size)))
    offset = (page - 1) * page_size

    encoded_table = urllib.parse.quote(table)
    order_clause = "order=timestamp.asc,id.asc" if urutan == "terlama" else "order=timestamp.desc,id.desc"
    query_parts = [
        "select=id,timestamp,suhu,kelembapan,gas,debu,status_sistem",
        order_clause,
    ]
    query_parts.extend(_build_date_filters(tanggal_mulai, tanggal_selesai))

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
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        return [], 0, f"Supabase HTTP {exc.code}: {detail}"
    except Exception as exc:
        return [], 0, str(exc)

    records = _format_rows(raw_rows)
    if total_filtered is None:
        total_filtered = offset + len(records)
    return records, total_filtered, None


def _fetch_supabase_records(tanggal_mulai="", tanggal_selesai="", max_rows=120):
    url, key, table = _get_supabase_config()
    if not url or not key:
        return [], "Konfigurasi SUPABASE_URL / SUPABASE_KEY belum diisi."

    encoded_table = urllib.parse.quote(table)
    query_parts = [
        "select=id,timestamp,suhu,kelembapan,gas,debu,status_sistem",
        "order=timestamp.desc,id.desc",
    ]
    query_parts.extend(_build_date_filters(tanggal_mulai, tanggal_selesai))

    page_size = min(1000, max_rows)
    all_rows = []
    offset = 0

    while len(all_rows) < max_rows:
        limit = min(page_size, max_rows - len(all_rows))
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
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            return [], f"Supabase HTTP {exc.code}: {detail}"
        except Exception as exc:
            return [], str(exc)

        if not chunk:
            break
        all_rows.extend(chunk)
        if len(chunk) < limit:
            break
        offset += len(chunk)

    return _format_rows(all_rows), None


def _generate_sensor_records(max_rows=120):
    records, _ = _fetch_supabase_records(max_rows=max_rows)
    return records


def _get_controls(request):
    stored = request.session.get("sppg_controls")
    if not isinstance(stored, dict):
        stored = DEFAULT_CONTROLS.copy()
        request.session["sppg_controls"] = stored
    return {**DEFAULT_CONTROLS, **stored}


def _filter_records(records, tanggal_mulai="", tanggal_selesai="", jam_mulai="", jam_selesai="", status="Semua", urutan="terbaru"):
    filtered = []
    for r in records:
        if status and status != "Semua" and r["status"] != status:
            continue
        if tanggal_mulai and r["iso_date"] < tanggal_mulai:
            continue
        if tanggal_selesai and r["iso_date"] > tanggal_selesai:
            continue
        t_colon = r["time_short"].replace(".", ":")
        if jam_mulai and t_colon < jam_mulai:
            continue
        if jam_selesai and t_colon > jam_selesai:
            continue
        filtered.append(r)

    if urutan == "terlama":
        filtered.reverse()
    return filtered


def _compute_metrics(records):
    if not records:
        return {
            "latest": {
                "suhu": "0.00",
                "kelembapan": "0.0",
                "gas": 0,
                "debu": "0.00",
                "status": "Aman",
            },
            "dew_point": "0.0",
            "dew_margin": "0.0",
            "stress_hours": "0.00",
            "updated_at": "--.--.--",
        }

    top = records[0]
    suhu = top["suhu"]
    rh = max(1.0, min(100.0, top["kelembapan"]))

    a, b = 17.625, 243.04
    alpha = math.log(rh / 100.0) + (a * suhu) / (b + suhu)
    dew_point = (b * alpha) / (a - alpha)
    dew_margin = suhu - dew_point

    stress_count = sum(1 for r in records if r["status"] in ("Waspada", "Bahaya"))
    stress_hours = round(stress_count * (5.0 / 60.0), 2)

    updated_at = top["timestamp"].split(", ")[-1] if ", " in top["timestamp"] else top["time_short"]

    return {
        "latest": {
            "suhu": f"{top['suhu']:.2f}",
            "kelembapan": f"{top['kelembapan']:.1f}",
            "gas": top["gas"],
            "debu": f"{top['debu']:.2f}",
            "status": top["status"],
        },
        "dew_point": f"{dew_point:.1f}",
        "dew_margin": f"{dew_margin:.1f}",
        "stress_hours": f"{stress_hours:.2f}",
        "updated_at": updated_at,
    }


def index(request):
    records, error_msg = _fetch_supabase_records(max_rows=120)
    counts = _fetch_supabase_counts()
    metrics = _compute_metrics(records)
    context = {
        "latest": metrics["latest"],
        "dew_point": metrics["dew_point"],
        "dew_margin": metrics["dew_margin"],
        "stress_hours": metrics["stress_hours"],
        "updated_at": metrics["updated_at"],
        "initial_records_json": json.dumps(records),
        "initial_counts_json": json.dumps(counts) if counts else "null",
        "supabase_error": error_msg or "",
    }
    return render(request, "monitoring.html", context)


def api_data(request):
    tanggal_mulai = request.GET.get("tanggal_mulai", "").strip()
    tanggal_selesai = request.GET.get("tanggal_selesai", "").strip()
    jam_mulai = request.GET.get("jam_mulai", "").strip()
    jam_selesai = request.GET.get("jam_selesai", "").strip()
    status = request.GET.get("status", "Semua").strip() or "Semua"
    urutan = request.GET.get("urutan", "terbaru").strip() or "terbaru"

    try:
        page = max(1, int(request.GET.get("page", "1")))
    except ValueError:
        page = 1
    try:
        page_size = max(1, min(100, int(request.GET.get("page_size", "10"))))
    except ValueError:
        page_size = 10

    page_records, total_filtered, error_msg = _fetch_supabase_page(
        page=page,
        page_size=page_size,
        tanggal_mulai=tanggal_mulai,
        tanggal_selesai=tanggal_selesai,
        status=status,
        urutan=urutan,
    )
    if error_msg:
        return JsonResponse({"error": error_msg, "records": []}, status=500)

    if jam_mulai or jam_selesai:
        max_rows = 5000 if (tanggal_mulai or tanggal_selesai) else 1000
        raw_subset, sub_err = _fetch_supabase_records(
            tanggal_mulai=tanggal_mulai,
            tanggal_selesai=tanggal_selesai,
            max_rows=max_rows,
        )
        if not sub_err:
            filtered_subset = _filter_records(
                raw_subset,
                tanggal_mulai=tanggal_mulai,
                tanggal_selesai=tanggal_selesai,
                jam_mulai=jam_mulai,
                jam_selesai=jam_selesai,
                status=status,
                urutan=urutan,
            )
            total_filtered = len(filtered_subset)
            start = (page - 1) * page_size
            page_records = filtered_subset[start:start + page_size]

    counts = _fetch_supabase_counts(
        tanggal_mulai=tanggal_mulai,
        tanggal_selesai=tanggal_selesai,
    )
    latest_rows, _ = _fetch_supabase_records(max_rows=12) if page == 1 and not tanggal_mulai and not tanggal_selesai else ([], None)
    metrics = _compute_metrics(latest_rows or page_records)

    return JsonResponse({
        "records": page_records,
        "total_filtered": total_filtered,
        "page": page,
        "page_size": page_size,
        "counts": counts,
        "latest": metrics["latest"],
        "dew_point": metrics["dew_point"],
        "dew_margin": metrics["dew_margin"],
        "stress_hours": metrics["stress_hours"],
        "updated_at": metrics["updated_at"],
    })


def api_control(request):
    controls = _get_controls(request)
    if request.method == "POST":
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            payload = {}
        key = payload.get("key")
        if key in DEFAULT_CONTROLS:
            controls[key] = bool(payload.get("value"))
            request.session["sppg_controls"] = controls
        elif isinstance(payload.get("controls"), dict):
            for k, v in payload["controls"].items():
                if k in DEFAULT_CONTROLS:
                    controls[k] = bool(v)
            request.session["sppg_controls"] = controls
    return JsonResponse({"status": "ok", "controls": controls})


def download_csv(request):
    tanggal_mulai = request.GET.get("tanggal_mulai", "").strip()
    tanggal_selesai = request.GET.get("tanggal_selesai", "").strip()
    jam_mulai = request.GET.get("jam_mulai", "").strip()
    jam_selesai = request.GET.get("jam_selesai", "").strip()
    status = request.GET.get("status", "Semua").strip()
    urutan = request.GET.get("urutan", "terbaru").strip()

    max_rows = 5000 if (tanggal_mulai or tanggal_selesai) else 1000
    records, _ = _fetch_supabase_records(
        tanggal_mulai=tanggal_mulai,
        tanggal_selesai=tanggal_selesai,
        max_rows=max_rows,
    )
    filtered = _filter_records(
        records,
        tanggal_mulai=tanggal_mulai,
        tanggal_selesai=tanggal_selesai,
        jam_mulai=jam_mulai,
        jam_selesai=jam_selesai,
        status=status,
        urutan=urutan,
    )

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="riwayat_sppg.csv"'
    writer = csv.writer(response)
    writer.writerow(["No", "Tanggal dan Waktu", "Suhu (C)", "Kelembapan (%)", "Gas (ADC)", "Debu (ug/m3)", "Status"])
    for idx, r in enumerate(filtered, start=1):
        writer.writerow([
            idx,
            r["timestamp"],
            f"{r['suhu']:.2f}",
            f"{r['kelembapan']:.1f}",
            r["gas"],
            f"{r['debu']:.2f}",
            r["status"],
        ])
    return response
