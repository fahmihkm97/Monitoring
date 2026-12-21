import csv
import json
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from monitoring.views import (
    _compute_device_status,
    _fetch_controls_state,
    _fetch_supabase_records,
)

from .services import run_sppg_ml_analysis

APP_DIR = Path(__file__).resolve().parent
CACHE_TTL_SECONDS = 300
LAST_RESULTS_CACHE = {}
CACHE_LOCK = threading.Lock()

TIER_NAMES = [
    "Aman (Normal)",
    "Anomali Ringan (Waspada)",
    "Anomali Kritis (Bahaya)",
]


def _get_device_status():
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            fut_records = executor.submit(
                _fetch_supabase_records,
                max_rows=1,
                urutan="terbaru",
            )
            fut_ctrl = executor.submit(_fetch_controls_state)
            records, _, error_msg = fut_records.result()
            controls_state = fut_ctrl.result()

        if error_msg:
            return {
                "state": "offline",
                "label": "Offline",
                "age_seconds": None,
                "last_seen": "--.--.--",
                "detail": error_msg,
            }

        latest_rec = records[0] if records else None
        return _compute_device_status(latest_rec, controls_state)
    except Exception:
        return {
            "state": "offline",
            "label": "Offline",
            "age_seconds": None,
            "last_seen": "--.--.--",
            "detail": "Gagal menghubungi Supabase.",
        }


def _normalize_features(raw_features):
    if isinstance(raw_features, str):
        features = [f.strip() for f in raw_features.split(",") if f.strip()]
    elif isinstance(raw_features, list):
        features = [str(f).strip() for f in raw_features if str(f).strip()]
    else:
        features = []
    return features if features else ["suhu", "kelembapan", "gas", "debu"]


def _get_cached_result(cache_key):
    now = time.time()
    with CACHE_LOCK:
        entry = LAST_RESULTS_CACHE.get(cache_key)
        if not entry:
            return None
        if now - entry["ts"] > CACHE_TTL_SECONDS:
            LAST_RESULTS_CACHE.pop(cache_key, None)
            return None
        return entry["result"]


def _set_cached_result(cache_key, result):
    with CACHE_LOCK:
        LAST_RESULTS_CACHE[cache_key] = {
            "ts": time.time(),
            "result": result,
        }


def index(request):
    return render(
        request,
        "analisis.html",
        {
            "active_page": "analisis",
            "device_status": _get_device_status(),
        },
    )


def serve_css(request):
    css_content = (APP_DIR / "analisis.css").read_text(encoding="utf-8")
    return HttpResponse(css_content, content_type="text/css; charset=utf-8")


def serve_js(request):
    js_content = (APP_DIR / "analisis.js").read_text(encoding="utf-8")
    return HttpResponse(js_content, content_type="application/javascript; charset=utf-8")


@require_POST
def api_run(request):
    try:
        payload = json.loads(request.body.decode("utf-8"))
        if not isinstance(payload, dict):
            payload = {}
    except (ValueError, UnicodeDecodeError):
        payload = {}

    features = _normalize_features(payload.get("features"))
    force = bool(payload.get("force", False))
    cache_key = tuple(sorted(features))

    if not force:
        cached = _get_cached_result(cache_key)
        if cached is not None:
            return JsonResponse({
                "ok": True,
                "cached": True,
                "percent": 100,
                "elapsed_ms": 0,
                "result": cached,
            })

    t0 = time.perf_counter()
    try:
        result = run_sppg_ml_analysis(selected_features=features)
    except Exception as exc:
        traceback.print_exc()
        return JsonResponse(
            {
                "ok": False,
                "status": "error",
                "error": str(exc) or "Terjadi kesalahan saat memproses analisis.",
            },
            status=500,
        )

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    _set_cached_result(cache_key, result)

    return JsonResponse({
        "ok": True,
        "cached": False,
        "percent": 100,
        "elapsed_ms": elapsed_ms,
        "result": result,
    })


def api_latest(request):
    features = _normalize_features(request.GET.get("features", "suhu,kelembapan,gas,debu"))
    cache_key = tuple(sorted(features))
    cached = _get_cached_result(cache_key)
    if cached is not None:
        return JsonResponse({
            "ok": True,
            "status": "done",
            "percent": 100,
            "result": cached,
        })
    return JsonResponse({"ok": True, "status": "idle"})


def api_status(request, job_id):
    return JsonResponse(
        {"ok": False, "status": "error", "error": "Mode job background dinonaktifkan."},
        status=404,
    )


def download_csv(request):
    features = _normalize_features(request.GET.get("features", "suhu,kelembapan,gas,debu"))
    cache_key = tuple(sorted(features))
    result = _get_cached_result(cache_key)

    if result is None:
        result = run_sppg_ml_analysis(selected_features=features)
        _set_cached_result(cache_key, result)

    response = HttpResponse(content_type="text/csv; charset=utf-8-sig")
    response["Content-Disposition"] = 'attachment; filename="sppg_analisis_ml.csv"'
    writer = csv.writer(response)
    writer.writerow([
        "Kunci_Data",
        "Waktu",
        "Data_Uji_30_Persen",
        "Suhu_C",
        "Kelembapan_Persen",
        "Kadar_Gas_ADC",
        "Debu_PM25",
        "IF_Tingkat_Risiko",
        "Skor_IF",
        "OCSVM_Tingkat_Risiko",
        "Skor_SVM",
    ])
    for r in result["records"]:
        writer.writerow([
            r[9],
            r[0],
            r[10],
            r[1],
            r[2],
            r[3],
            r[4],
            TIER_NAMES[r[5]],
            r[6],
            TIER_NAMES[r[7]],
            r[8],
        ])
    return response
