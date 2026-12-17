import csv
import json
import threading
import time
import traceback
import uuid
from pathlib import Path
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST
from .services import run_sppg_ml_analysis

APP_DIR = Path(__file__).resolve().parent
ANALYSIS_JOBS = {}
LAST_RESULTS_CACHE = {}
JOBS_LOCK = threading.Lock()

TIER_NAMES = [
    "Aman (Normal)",
    "Anomali Ringan (Waspada)",
    "Anomali Kritis (Bahaya)",
]


def _cleanup_old_jobs():
    now = time.time()
    expired = [jid for jid, job in ANALYSIS_JOBS.items() if now - job.get("created_at", now) > 900]
    for jid in expired:
        ANALYSIS_JOBS.pop(jid, None)


def _worker_run_analysis(job_id: str, features: list):
    def update_progress(percent: int, message: str):
        with JOBS_LOCK:
            if job_id in ANALYSIS_JOBS:
                ANALYSIS_JOBS[job_id]["percent"] = percent

    try:
        result = run_sppg_ml_analysis(selected_features=features, progress_callback=update_progress)
        cache_key = tuple(sorted(features))
        with JOBS_LOCK:
            LAST_RESULTS_CACHE[cache_key] = result
            if job_id in ANALYSIS_JOBS:
                ANALYSIS_JOBS[job_id]["status"] = "done"
                ANALYSIS_JOBS[job_id]["percent"] = 100
                ANALYSIS_JOBS[job_id]["result"] = result
    except Exception as exc:
        traceback.print_exc()
        with JOBS_LOCK:
            if job_id in ANALYSIS_JOBS:
                ANALYSIS_JOBS[job_id]["status"] = "error"
                ANALYSIS_JOBS[job_id]["error"] = str(exc)


def index(request):
    return render(request, "analisis.html", {"active_page": "analisis"})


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
        features = payload.get("features", ["suhu", "kelembapan", "gas", "debu"])
        force = bool(payload.get("force", False))
    except (ValueError, UnicodeDecodeError):
        features = ["suhu", "kelembapan", "gas", "debu"]
        force = False

    if not features:
        features = ["suhu", "kelembapan", "gas", "debu"]

    cache_key = tuple(sorted(features))
    with JOBS_LOCK:
        _cleanup_old_jobs()

        for jid, job in ANALYSIS_JOBS.items():
            if job.get("status") == "running" and job.get("cache_key") == cache_key:
                return JsonResponse({
                    "ok": True,
                    "cached": False,
                    "resumed": True,
                    "job_id": jid,
                    "percent": job.get("percent", 1),
                })

        if not force:
            cached = LAST_RESULTS_CACHE.get(cache_key)
            if cached is not None:
                return JsonResponse({
                    "ok": True,
                    "cached": True,
                    "percent": 100,
                    "result": cached,
                })

        job_id = uuid.uuid4().hex
        ANALYSIS_JOBS[job_id] = {
            "status": "running",
            "percent": 1,
            "result": None,
            "error": None,
            "cache_key": cache_key,
            "created_at": time.time(),
        }

    thread = threading.Thread(target=_worker_run_analysis, args=(job_id, features), daemon=True)
    thread.start()

    return JsonResponse({"ok": True, "cached": False, "job_id": job_id, "percent": 1})


def api_latest(request):
    features_param = request.GET.get("features", "suhu,kelembapan,gas,debu")
    features = [f.strip() for f in features_param.split(",") if f.strip()]
    if not features:
        features = ["suhu", "kelembapan", "gas", "debu"]
    cache_key = tuple(sorted(features))

    with JOBS_LOCK:
        _cleanup_old_jobs()

        for jid, job in sorted(
            ANALYSIS_JOBS.items(),
            key=lambda kv: kv[1].get("created_at", 0),
            reverse=True,
        ):
            if job.get("status") == "running" and job.get("cache_key") == cache_key:
                return JsonResponse({
                    "ok": True,
                    "status": "running",
                    "job_id": jid,
                    "percent": job.get("percent", 1),
                })

        cached = LAST_RESULTS_CACHE.get(cache_key)
        if cached is not None:
            return JsonResponse({
                "ok": True,
                "status": "done",
                "percent": 100,
                "result": cached,
            })

    return JsonResponse({"ok": True, "status": "idle"})


def api_status(request, job_id):
    with JOBS_LOCK:
        job = ANALYSIS_JOBS.get(job_id)
        if not job:
            return JsonResponse(
                {"ok": False, "status": "error", "error": "Sesi analisis tidak ditemukan."},
                status=404,
            )

        status = job["status"]
        percent = job["percent"]

        if status == "done":
            return JsonResponse({
                "ok": True,
                "status": "done",
                "percent": 100,
                "result": job["result"],
            })

        if status == "error":
            return JsonResponse({
                "ok": False,
                "status": "error",
                "percent": percent,
                "error": job["error"] or "Terjadi kesalahan saat memproses analisis.",
            }, status=500)

        return JsonResponse({
            "ok": True,
            "status": "running",
            "percent": percent,
        })


def download_csv(request):
    features_param = request.GET.get("features", "suhu,kelembapan,gas,debu")
    features = [f.strip() for f in features_param.split(",") if f.strip()]
    if not features:
        features = ["suhu", "kelembapan", "gas", "debu"]

    cache_key = tuple(sorted(features))
    with JOBS_LOCK:
        result = LAST_RESULTS_CACHE.get(cache_key)

    if result is None:
        result = run_sppg_ml_analysis(selected_features=features)
        with JOBS_LOCK:
            LAST_RESULTS_CACHE[cache_key] = result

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
