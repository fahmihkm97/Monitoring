import gzip
import http.client
import json
import math
import os
import re
import socket
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from django.conf import settings
from sklearn.ensemble import IsolationForest
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.svm import OneClassSVM

RANDOM_STATE = 42
TRAIN_RATIO = 0.70
ROLLING_WINDOW = 3
USE_EXTENDED_FEATURES = True

IF_N_ESTIMATORS = 200
IF_CONTAMINATION = 0.05

OCSVM_KERNEL = "rbf"
OCSVM_GAMMA = "scale"
OCSVM_NU = 0.05
OCSVM_MAX_TRAIN_SAMPLES = 15000
OCSVM_CACHE_SIZE_MB = 1000

FETCH_PAGE_SIZE = 1000
FETCH_MAX_WORKERS = 6
FETCH_TIMEOUT_SEC = 25
FETCH_MAX_RETRIES = 3

FEATURE_KEY_MAP = {
    "suhu": "suhu_ruang",
    "suhu_ruang": "suhu_ruang",
    "kelembapan": "kelembapan",
    "gas": "kadar_gas",
    "kadar_gas": "kadar_gas",
    "debu": "debu_pm25",
    "debu_pm25": "debu_pm25",
}

ALL_BASE_SENSORS = ["suhu_ruang", "kelembapan", "kadar_gas", "debu_pm25"]

SENSOR_HEALTH_FLAG = {
    "suhu_ruang": "ok_dht",
    "kelembapan": "ok_dht",
    "kadar_gas": "ok_gas",
    "debu_pm25": "ok_sharp",
}

_JOBLIB_LOCK = threading.Lock()
_JOBLIB_CACHE = {
    "path": None,
    "mtime": None,
    "bundle_comp": None,
}


def _first_not_none(*values):
    """Mengambil nilai pertama yang bukan None (aman untuk NumPy array)."""
    for v in values:
        if v is not None:
            return v
    return None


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


def _normalize_col(name: str) -> str:
    return re.sub(r"\s+", " ", str(name).strip().lower())


def _find_column(columns, candidates):
    norm_map = {_normalize_col(c): c for c in columns}
    for cand in candidates:
        key = _normalize_col(cand)
        if key in norm_map:
            return norm_map[key]
    for cand in candidates:
        key = _normalize_col(cand)
        for norm_name, orig_name in norm_map.items():
            if key in norm_name:
                return orig_name
    return None


def _format_select_col(col: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", col):
        return col
    escaped = col.replace('"', '""')
    return f'"{escaped}"'


def _build_select_param(sample_cols) -> str:
    time_col = _find_column(sample_cols, ["timestamp", "waktu", "created_at", "datetime", "tanggal"])
    key_col = _find_column(sample_cols, ["key", "record_key", "firebase_key", "id"])
    status_col = next((c for c in sample_cols if _normalize_col(c) == "status"), None)

    sensor_cols = [
        _find_column(sample_cols, ["suhu_ruang", "suhu ruang", "suhu", "temperature", "temp"]),
        _find_column(sample_cols, ["kelembapan", "kelembaban", "humidity"]),
        _find_column(sample_cols, ["kadar_gas", "kadar gas", "gas", "mq135", "mq-135"]),
        _find_column(sample_cols, ["debu_pm25", "debu pm2.5", "pm2.5", "pm25", "debu"]),
    ]
    if any(c is None for c in sensor_cols):
        return "*"

    flag_cols = [
        _find_column(sample_cols, [flag])
        for flag in ("ok_dht", "ok_gas", "ok_sharp")
    ]
    id_col = "id" if "id" in sample_cols else None

    needed = []
    for col in [id_col, key_col, time_col, status_col, *flag_cols, *sensor_cols]:
        if col and col not in needed:
            needed.append(col)

    if not needed:
        return "*"
    return urllib.parse.quote(",".join(_format_select_col(c) for c in needed), safe=",")


class _SupabaseClient:
    """Klien HTTP keep-alive dengan gzip agar tidak mengulang handshake TLS setiap batch."""

    def __init__(self, base_url: str, key: str, timeout: int = FETCH_TIMEOUT_SEC):
        parsed = urllib.parse.urlparse(base_url)
        if not parsed.hostname:
            raise RuntimeError(f"SUPABASE_URL tidak valid: {base_url}")
        self.scheme = (parsed.scheme or "https").lower()
        self.host = parsed.hostname
        self.port = parsed.port
        self.base_path = parsed.path.rstrip("/")
        self.key = key
        self.timeout = timeout
        self._conn = None

    def _ensure_conn(self):
        if self._conn is None:
            if self.scheme == "http":
                self._conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            else:
                self._conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout)
        return self._conn

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def get_json(self, path_and_query: str, extra_headers=None, max_retries: int = FETCH_MAX_RETRIES):
        full_path = f"{self.base_path}{path_and_query}"
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
        }
        if extra_headers:
            headers.update(extra_headers)

        last_exc = None
        for attempt in range(1, max_retries + 1):
            try:
                conn = self._ensure_conn()
                conn.request("GET", full_path, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                status = resp.status
                enc = (resp.getheader("Content-Encoding") or "").lower()

                if "gzip" in enc and raw:
                    raw = gzip.decompress(raw)

                if status in (200, 206):
                    return json.loads(raw.decode("utf-8"))

                detail = raw.decode("utf-8", errors="ignore")
                if status in (429, 500, 502, 503, 504) and attempt < max_retries:
                    last_exc = RuntimeError(f"HTTP {status}: {detail}")
                    self.close()
                    time.sleep(min(3.0, 0.8 * attempt))
                    continue
                raise RuntimeError(f"Gagal mengambil data dari Supabase (HTTP {status}): {detail}")
            except (http.client.HTTPException, OSError, TimeoutError, socket.timeout, ValueError) as exc:
                last_exc = exc
                self.close()
                if attempt < max_retries:
                    time.sleep(min(3.0, 0.8 * attempt))
                    continue
                raise RuntimeError(
                    f"Koneksi ke Supabase gagal/timeout setelah {max_retries}x coba: {exc}"
                ) from exc

        raise RuntimeError(f"Koneksi ke Supabase gagal: {last_exc}") from last_exc


def _fetch_id_chunk(url: str, key: str, encoded_table: str, select_param: str, lo_id: int, hi_id: int):
    client = _SupabaseClient(url, key)
    rows = []
    next_gte = lo_id
    current_limit = FETCH_PAGE_SIZE
    try:
        while next_gte <= hi_id:
            endpoint = (
                f"/rest/v1/{encoded_table}"
                f"?select={select_param}&id=gte.{next_gte}&id=lte.{hi_id}"
                f"&order=id.asc&limit={current_limit}"
            )
            try:
                batch = client.get_json(endpoint)
            except RuntimeError:
                if current_limit > 250:
                    current_limit = max(250, current_limit // 2)
                    batch = client.get_json(
                        f"/rest/v1/{encoded_table}"
                        f"?select={select_param}&id=gte.{next_gte}&id=lte.{hi_id}"
                        f"&order=id.asc&limit={current_limit}"
                    )
                else:
                    raise

            if not isinstance(batch, list) or len(batch) == 0:
                break

            rows.extend(batch)
            last_id = batch[-1].get("id")
            if last_id is None or len(batch) < current_limit:
                break
            next_gte = int(last_id) + 1
            if current_limit < FETCH_PAGE_SIZE:
                current_limit = min(FETCH_PAGE_SIZE, current_limit * 2)
        return rows
    finally:
        client.close()


def _fetch_sequential(client: _SupabaseClient, encoded_table: str, select_param: str, has_id: bool, progress_callback=None):
    all_rows = []
    current_limit = FETCH_PAGE_SIZE
    last_id = None
    offset = 0

    while True:
        extra_headers = None
        if has_id:
            if last_id is not None:
                safe_last = urllib.parse.quote(str(last_id), safe="")
                endpoint = (
                    f"/rest/v1/{encoded_table}"
                    f"?select={select_param}&id=gt.{safe_last}&order=id.asc&limit={current_limit}"
                )
            else:
                endpoint = (
                    f"/rest/v1/{encoded_table}"
                    f"?select={select_param}&order=id.asc&limit={current_limit}"
                )
        else:
            endpoint = f"/rest/v1/{encoded_table}?select={select_param}&limit={current_limit}"
            extra_headers = {
                "Range-Unit": "items",
                "Range": f"{offset}-{offset + current_limit - 1}",
            }

        batch = client.get_json(endpoint, extra_headers=extra_headers)
        if not isinstance(batch, list) or len(batch) == 0:
            break

        all_rows.extend(batch)
        if has_id and batch[-1].get("id") is not None:
            last_id = batch[-1]["id"]
        else:
            offset += len(batch)

        if callable(progress_callback):
            pct = min(22, 6 + int(len(all_rows) / 3000))
            progress_callback(pct, "")

        if len(batch) < current_limit:
            break
    return all_rows


def _fetch_supabase_df(progress_callback=None):
    """Mengambil seluruh data sensor dari Supabase secara cepat (kolom minimal, gzip, keep-alive, paralel)."""
    url, key, table = _get_supabase_config()
    if not url or not key:
        raise RuntimeError(
            "Konfigurasi Supabase belum diisi. Set SUPABASE_URL dan SUPABASE_KEY "
            "di settings.py atau environment variable."
        )

    encoded_table = urllib.parse.quote(table, safe="")
    client = _SupabaseClient(url, key)
    try:
        sample = client.get_json(f"/rest/v1/{encoded_table}?select=*&limit=1")
        if not isinstance(sample, list) or len(sample) == 0:
            raise ValueError(f"Tidak ada data pada tabel Supabase '{table}'.")

        sample_cols = list(sample[0].keys())
        select_param = _build_select_param(sample_cols)
        has_id = "id" in sample[0]

        if has_id:
            min_rows = client.get_json(f"/rest/v1/{encoded_table}?select=id&order=id.asc&limit=1")
            max_rows = client.get_json(f"/rest/v1/{encoded_table}?select=id&order=id.desc&limit=1")
            min_id = min_rows[0].get("id") if isinstance(min_rows, list) and min_rows else None
            max_id = max_rows[0].get("id") if isinstance(max_rows, list) and max_rows else None

            if (
                isinstance(min_id, int)
                and not isinstance(min_id, bool)
                and isinstance(max_id, int)
                and not isinstance(max_id, bool)
                and (max_id - min_id + 1) >= 2000
            ):
                span = max_id - min_id + 1
                num_workers = min(FETCH_MAX_WORKERS, max(2, math.ceil(span / 2000)))
                chunk_size = math.ceil(span / num_workers)
                ranges = []
                for i in range(num_workers):
                    lo = min_id + i * chunk_size
                    hi = min(max_id, lo + chunk_size - 1)
                    if lo <= max_id:
                        ranges.append((lo, hi))

                with ThreadPoolExecutor(max_workers=len(ranges)) as pool:
                    futures = [
                        pool.submit(_fetch_id_chunk, url, key, encoded_table, select_param, lo, hi)
                        for lo, hi in ranges
                    ]
                    all_rows = []
                    for fut in futures:
                        all_rows.extend(fut.result())

                if not all_rows:
                    raise ValueError(f"Tidak ada data pada tabel Supabase '{table}'.")
                return pd.DataFrame(all_rows)

        all_rows = _fetch_sequential(client, encoded_table, select_param, has_id, progress_callback=progress_callback)
    finally:
        client.close()

    if not all_rows:
        raise ValueError(f"Tidak ada data pada tabel Supabase '{table}'.")

    return pd.DataFrame(all_rows)


def _parse_numeric(val):
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return np.nan
    if isinstance(val, bool):
        return np.nan
    if isinstance(val, (int, float, np.integer, np.floating)):
        return float(val) if np.isfinite(val) else np.nan
    s = str(val).strip().replace(" ", "")
    if not s:
        return np.nan
    if "," in s and "." in s:
        s = (
            s.replace(".", "").replace(",", ".")
            if s.rfind(",") > s.rfind(".")
            else s.replace(",", "")
        )
    elif "," in s:
        s = s.replace(",", ".")
    m = re.search(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", s)
    return float(m.group(0)) if m else np.nan


def _parse_numeric_series(series: pd.Series) -> pd.Series:
    """Konversi numerik ter-vektorisasi; fallback regex hanya untuk baris string yang gagal."""
    if pd.api.types.is_bool_dtype(series):
        return pd.Series(np.nan, index=series.index, dtype=float)
    if pd.api.types.is_numeric_dtype(series):
        arr = series.to_numpy(dtype=float, na_value=np.nan)
        arr = np.where(np.isfinite(arr), arr, np.nan)
        return pd.Series(arr, index=series.index, dtype=float)

    num = pd.to_numeric(series, errors="coerce").astype(float)
    raw_vals = series.to_numpy()
    if any(type(v) is bool for v in raw_vals):
        bool_mask = np.fromiter((type(v) is bool for v in raw_vals), dtype=bool, count=len(raw_vals))
        num = num.mask(bool_mask, np.nan)

    bad_mask = series.notna() & num.isna()
    if bad_mask.any():
        num.loc[bad_mask] = series.loc[bad_mask].map(_parse_numeric).astype(float)

    return num.where(np.isfinite(num), np.nan)


def _truthy_false_mask(series: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(series):
        return ~series.fillna(True).astype(bool)
    if pd.api.types.is_numeric_dtype(series):
        return series == 0
    s = series.astype(str).str.strip().str.lower()
    return series.notna() & s.isin(("false", "0", "no", "off"))


def _parse_timestamp_series(series: pd.Series) -> pd.Series:
    """Mendukung string ISO/timestamptz maupun Unix epoch dan mengonversi ke Asia/Jakarta."""
    tz_name = getattr(settings, "TIME_ZONE", "Asia/Jakarta") or "Asia/Jakarta"
    num_vals = pd.to_numeric(series, errors="coerce")
    is_numeric = num_vals.notna() & (series.astype(str).str.strip() != "")
    if is_numeric.all():
        ms = np.where(num_vals.abs() < 1e11, num_vals * 1000.0, num_vals)
        return (
            pd.to_datetime(ms, unit="ms", errors="coerce", utc=True)
            .dt.tz_convert(tz_name)
            .dt.tz_localize(None)
        )
    parsed = pd.to_datetime(series, errors="coerce", utc=True)
    if parsed.notna().any():
        try:
            return parsed.dt.tz_convert(tz_name).dt.tz_localize(None)
        except TypeError:
            return parsed
    return pd.to_datetime(series, errors="coerce")


def kalibrasi_skor_anomali(raw_decision_scores: np.ndarray, ref_decision_scores: np.ndarray):
    anomaly_raw = -raw_decision_scores
    ref_anom = -ref_decision_scores
    low_ref = np.percentile(ref_anom, 1)
    high_ref = np.percentile(ref_anom, 99)
    denom = max(high_ref - low_ref, 1e-9)
    scaled = (anomaly_raw - low_ref) / denom * 100.0
    return np.clip(scaled, 0.0, 100.0)


def kalibrasi_dari_bounds(raw_decision_scores: np.ndarray, low_ref: float, high_ref: float):
    anomaly_raw = -raw_decision_scores
    denom = max(float(high_ref) - float(low_ref), 1e-9)
    scaled = (anomaly_raw - float(low_ref)) / denom * 100.0
    return np.clip(scaled, 0.0, 100.0)


def klasifikasi_3_tingkat_codes(pred_bin: np.ndarray, score_cal: np.ndarray) -> np.ndarray:
    kritis = (pred_bin == 1) & (score_cal >= 80.0)
    ringan = (~kritis) & ((pred_bin == 1) | (score_cal >= 50.0))
    return np.select([kritis, ringan], [2, 1], default=0).astype(np.int8)


def _find_aligned_joblib():
    base = Path(settings.BASE_DIR)
    app_dir = Path(__file__).resolve().parent
    for folder in [base / "ml_models", base, base / "models", app_dir, app_dir / "models"]:
        candidate = folder / "model_sppg_aligned_web.joblib"
        if candidate.exists():
            return candidate
    for candidate in base.rglob("model_sppg_aligned_web.joblib"):
        return candidate
    return None


def _extract_bundle_components(bundle):
    if not isinstance(bundle, dict):
        return None

    model_if = _first_not_none(
        bundle.get("model_if"),
        bundle.get("if_model"),
        bundle.get("isolation_forest"),
    )
    model_ocsvm = _first_not_none(
        bundle.get("model_ocsvm"),
        bundle.get("ocsvm_model"),
        bundle.get("ocsvm"),
        bundle.get("one_class_svm"),
    )
    if model_if is None or model_ocsvm is None:
        return None

    scaler = bundle.get("scaler")
    imputer = bundle.get("imputer")
    raw_cols = _first_not_none(
        bundle.get("feature_cols"),
        bundle.get("features"),
        bundle.get("model_features"),
    )
    feature_cols = list(raw_cols) if raw_cols is not None else None

    calib_if = bundle.get("calib_if") if isinstance(bundle.get("calib_if"), dict) else {}
    calib_oc = bundle.get("calib_ocsvm") if isinstance(bundle.get("calib_ocsvm"), dict) else {}

    if_low = _first_not_none(
        bundle.get("if_low_ref"),
        bundle.get("if_low"),
        calib_if.get("low"),
        calib_if.get("p1"),
    )
    if_high = _first_not_none(
        bundle.get("if_high_ref"),
        bundle.get("if_high"),
        calib_if.get("high"),
        calib_if.get("p99"),
    )
    oc_low = _first_not_none(
        bundle.get("ocsvm_low_ref"),
        bundle.get("oc_low_ref"),
        bundle.get("ocsvm_low"),
        calib_oc.get("low"),
        calib_oc.get("p1"),
    )
    oc_high = _first_not_none(
        bundle.get("ocsvm_high_ref"),
        bundle.get("oc_high_ref"),
        bundle.get("ocsvm_high"),
        calib_oc.get("high"),
        calib_oc.get("p99"),
    )

    if_train_dec = _first_not_none(
        bundle.get("if_decision_train"),
        bundle.get("if_train_scores"),
    )
    oc_train_dec = _first_not_none(
        bundle.get("ocsvm_decision_train"),
        bundle.get("ocsvm_train_scores"),
    )

    return {
        "model_if": model_if,
        "model_ocsvm": model_ocsvm,
        "scaler": scaler,
        "imputer": imputer,
        "feature_cols": feature_cols,
        "if_low": if_low,
        "if_high": if_high,
        "oc_low": oc_low,
        "oc_high": oc_high,
        "if_train_dec": if_train_dec,
        "oc_train_dec": oc_train_dec,
    }


def _load_aligned_joblib_cached():
    joblib_path = _find_aligned_joblib()
    if joblib_path is None:
        return None, None

    try:
        mtime = joblib_path.stat().st_mtime
    except OSError:
        return None, None

    with _JOBLIB_LOCK:
        if (
            _JOBLIB_CACHE["path"] == str(joblib_path)
            and _JOBLIB_CACHE["mtime"] == mtime
            and _JOBLIB_CACHE["bundle_comp"] is not None
        ):
            return joblib_path, _JOBLIB_CACHE["bundle_comp"]

        try:
            raw_bundle = joblib.load(joblib_path)
            bundle_comp = _extract_bundle_components(raw_bundle)
            if bundle_comp is None:
                print("[SPPG] Struktur bundle joblib tidak lengkap, fallback ke sklearn.")
                return None, None
            _JOBLIB_CACHE["path"] = str(joblib_path)
            _JOBLIB_CACHE["mtime"] = mtime
            _JOBLIB_CACHE["bundle_comp"] = bundle_comp
            return joblib_path, bundle_comp
        except Exception as exc:
            print(f"[SPPG] Gagal memuat {joblib_path}: {exc}")
            return None, None


def _build_feature_matrix(work_df: pd.DataFrame, active_sensors: list):
    feat_df = pd.DataFrame(index=work_df.index)
    feature_names = []
    for col in active_sensors:
        rm_name = f"{col}_roll_mean"
        feat_df[rm_name] = work_df[col].rolling(window=ROLLING_WINDOW, min_periods=1).mean()
        feature_names.append(rm_name)
        if USE_EXTENDED_FEATURES:
            rs_name = f"{col}_roll_std"
            df_name = f"{col}_diff"
            feat_df[rs_name] = work_df[col].rolling(window=ROLLING_WINDOW, min_periods=1).std().fillna(0.0)
            feat_df[df_name] = work_df[col].diff().fillna(0.0)
            feature_names.extend([rs_name, df_name])
    return feat_df, feature_names


def run_sppg_ml_analysis(selected_features=None, progress_callback=None):
    def report(pct: int):
        if callable(progress_callback):
            progress_callback(pct, "")

    report(5)
    df = _fetch_supabase_df(progress_callback=progress_callback)
    total_raw = len(df)
    report(24)

    time_col = _find_column(df.columns, ["timestamp", "waktu", "created_at", "datetime", "tanggal"])
    key_col = _find_column(df.columns, ["key", "record_key", "firebase_key", "id"])
    status_col = next((c for c in df.columns if _normalize_col(c) == "status"), None)

    sensor_mapping = {
        "suhu_ruang": _find_column(df.columns, ["suhu_ruang", "suhu ruang", "suhu", "temperature", "temp"]),
        "kelembapan": _find_column(df.columns, ["kelembapan", "kelembaban", "humidity"]),
        "kadar_gas": _find_column(df.columns, ["kadar_gas", "kadar gas", "gas", "mq135", "mq-135"]),
        "debu_pm25": _find_column(df.columns, ["debu_pm25", "debu pm2.5", "pm2.5", "pm25", "debu"]),
    }

    missing = [k for k, v in sensor_mapping.items() if v is None]
    if missing:
        raise ValueError(f"Kolom sensor tidak ditemukan di Supabase: {missing}")

    active_sensors = []
    if selected_features:
        for f in selected_features:
            mapped = FEATURE_KEY_MAP.get(str(f).strip().lower())
            if mapped and mapped not in active_sensors:
                active_sensors.append(mapped)
    if not active_sensors:
        active_sensors = list(ALL_BASE_SENSORS)

    valid_mask = pd.Series(True, index=df.index)
    if status_col is not None:
        valid_mask &= df[status_col].astype(str).str.strip().str.upper() != "OFF"

    for sensor in active_sensors:
        flag_name = SENSOR_HEALTH_FLAG.get(sensor)
        flag_col = _find_column(df.columns, [flag_name]) if flag_name else None
        if flag_col is not None:
            valid_mask &= ~_truthy_false_mask(df[flag_col])

    parsed_sensors = {}
    for std_name in ALL_BASE_SENSORS:
        col_vals = _parse_numeric_series(df[sensor_mapping[std_name]])
        parsed_sensors[std_name] = col_vals
        if std_name in active_sensors:
            valid_mask &= col_vals.notna() & np.isfinite(col_vals)

    if time_col is not None:
        parsed_time = _parse_timestamp_series(df[time_col])
        valid_mask &= parsed_time.notna()
    else:
        parsed_time = pd.Series(pd.NaT, index=df.index)

    excluded_count = int((~valid_mask).sum())
    df_valid = df.loc[valid_mask]
    if df_valid.empty:
        raise ValueError(
            "Tidak ada baris valid untuk fitur yang dipilih. Periksa nilai kosong, status OFF, atau flag error sensor."
        )

    work_df = pd.DataFrame(index=df_valid.index)
    for std_name in ALL_BASE_SENSORS:
        work_df[std_name] = parsed_sensors[std_name].loc[df_valid.index].astype(float)

    if key_col is not None:
        key_series = df_valid[key_col]
        if pd.api.types.is_integer_dtype(key_series):
            work_df["rec_key"] = [f"rec_{int(v):06d}" for v in key_series.to_numpy()]
        else:
            work_df["rec_key"] = [
                f"rec_{int(s):06d}" if s.isdigit() else s
                for s in key_series.fillna("").astype(str).str.strip().tolist()
            ]
    else:
        work_df["rec_key"] = [f"rec_{i + 1:06d}" for i in range(len(df_valid))]

    if time_col is not None:
        work_df["waktu_dt"] = parsed_time.loc[df_valid.index]
        work_df = (
            work_df.assign(_orig_idx=np.arange(len(work_df)))
            .sort_values(["waktu_dt", "_orig_idx"], kind="stable")
            .drop(columns=["_orig_idx"])
            .reset_index(drop=True)
        )
        work_df["waktu_table"] = work_df["waktu_dt"].dt.strftime("%d/%m/%y, %H.%M.%S")
        work_df["waktu_chart"] = work_df["waktu_dt"].dt.strftime("%d %b, %H.%M")
    else:
        work_df = work_df.reset_index(drop=True)
        idx_str = [str(i + 1) for i in range(len(work_df))]
        work_df["waktu_table"] = idx_str
        work_df["waktu_chart"] = idx_str

    report(30)

    feat_df, model_features = _build_feature_matrix(work_df, active_sensors)
    n_total = len(work_df)
    split_idx = int(n_total * TRAIN_RATIO)

    joblib_path, bundle_comp = (
        _load_aligned_joblib_cached() if len(active_sensors) == 4 else (None, None)
    )
    use_joblib = joblib_path is not None and bundle_comp is not None

    if use_joblib:
        report(45)
        b_cols = bundle_comp["feature_cols"]
        if b_cols is not None and len(b_cols) > 0 and all(c in feat_df.columns for c in b_cols):
            X_all_raw = feat_df[b_cols].to_numpy()
        else:
            X_all_raw = feat_df[model_features].to_numpy()

        imp = bundle_comp["imputer"]
        if imp is not None:
            if not hasattr(imp, "_fill_dtype") and hasattr(imp, "statistics_"):
                imp._fill_dtype = imp.statistics_.dtype
            X_all_raw = imp.transform(X_all_raw)

        if bundle_comp["scaler"] is not None:
            X_all_scaled = bundle_comp["scaler"].transform(X_all_raw)
        else:
            scaler = StandardScaler()
            scaler.fit(X_all_raw[:split_idx])
            X_all_scaled = scaler.transform(X_all_raw)

        X_train_scaled = X_all_scaled[:split_idx]
        model_if = bundle_comp["model_if"]
        model_ocsvm = bundle_comp["model_ocsvm"]

        report(62)
        if_dec_all = model_if.decision_function(X_all_scaled)
        if_pred_all_raw = np.where(if_dec_all >= 0.0, 1, -1)

        if bundle_comp["if_low"] is not None and bundle_comp["if_high"] is not None:
            if_score_all = kalibrasi_dari_bounds(if_dec_all, bundle_comp["if_low"], bundle_comp["if_high"])
        elif bundle_comp["if_train_dec"] is not None:
            if_score_all = kalibrasi_skor_anomali(if_dec_all, np.asarray(bundle_comp["if_train_dec"]))
        else:
            if_score_all = kalibrasi_skor_anomali(if_dec_all, if_dec_all[:split_idx])

        report(78)
        oc_dec_all = model_ocsvm.decision_function(X_all_scaled)
        oc_pred_all_raw = np.where(oc_dec_all >= 0.0, 1, -1)

        if bundle_comp["oc_low"] is not None and bundle_comp["oc_high"] is not None:
            oc_score_all = kalibrasi_dari_bounds(oc_dec_all, bundle_comp["oc_low"], bundle_comp["oc_high"])
        elif bundle_comp["oc_train_dec"] is not None:
            oc_score_all = kalibrasi_skor_anomali(oc_dec_all, np.asarray(bundle_comp["oc_train_dec"]))
        else:
            if len(X_train_scaled) > OCSVM_MAX_TRAIN_SAMPLES:
                sub_idx = np.linspace(0, len(X_train_scaled) - 1, OCSVM_MAX_TRAIN_SAMPLES, dtype=int)
                oc_train_ref = oc_dec_all[:split_idx][sub_idx]
            else:
                oc_train_ref = oc_dec_all[:split_idx]
            oc_score_all = kalibrasi_skor_anomali(oc_dec_all, oc_train_ref)

        source_if_label = f"joblib:{joblib_path.name}"
        source_oc_label = f"joblib:{joblib_path.name}"
    else:
        report(38)
        X_all_raw = feat_df[model_features].to_numpy()
        imputer = SimpleImputer(strategy="median")
        scaler = StandardScaler()

        X_train_imp = imputer.fit_transform(X_all_raw[:split_idx])
        X_train_scaled = scaler.fit_transform(X_train_imp)
        X_all_scaled = scaler.transform(imputer.transform(X_all_raw))

        report(50)
        model_if = IsolationForest(
            n_estimators=IF_N_ESTIMATORS,
            contamination=IF_CONTAMINATION,
            random_state=RANDOM_STATE,
            n_jobs=-1,
        )
        model_if.fit(X_train_scaled)

        if_dec_all = model_if.decision_function(X_all_scaled)
        if_pred_all_raw = np.where(if_dec_all >= 0.0, 1, -1)
        if_score_all = kalibrasi_skor_anomali(if_dec_all, if_dec_all[:split_idx])

        report(66)
        if len(X_train_scaled) > OCSVM_MAX_TRAIN_SAMPLES:
            ocsvm_idx = np.linspace(0, len(X_train_scaled) - 1, OCSVM_MAX_TRAIN_SAMPLES, dtype=int)
            X_train_ocsvm = X_train_scaled[ocsvm_idx]
        else:
            X_train_ocsvm = X_train_scaled

        model_ocsvm = OneClassSVM(
            kernel=OCSVM_KERNEL,
            gamma=OCSVM_GAMMA,
            nu=OCSVM_NU,
            cache_size=OCSVM_CACHE_SIZE_MB,
        )
        model_ocsvm.fit(X_train_ocsvm)

        report(80)
        oc_dec_all = model_ocsvm.decision_function(X_all_scaled)
        oc_pred_all_raw = np.where(oc_dec_all >= 0.0, 1, -1)
        oc_dec_train = model_ocsvm.decision_function(X_train_ocsvm)
        oc_score_all = kalibrasi_skor_anomali(oc_dec_all, oc_dec_train)

        source_if_label = "sklearn:IsolationForest"
        source_oc_label = "sklearn:OneClassSVM"

    report(88)

    if_pred_bin_all = (if_pred_all_raw == -1).astype(np.int8)
    oc_pred_bin_all = (oc_pred_all_raw == -1).astype(np.int8)

    if_tier_all = klasifikasi_3_tingkat_codes(if_pred_bin_all, if_score_all)
    oc_tier_all = klasifikasi_3_tingkat_codes(oc_pred_bin_all, oc_score_all)

    if_tier_test = if_tier_all[split_idx:]
    oc_tier_test = oc_tier_all[split_idx:]
    n_test = max(len(if_tier_test), 1)

    def _tier_summary(tier_arr):
        c0 = int((tier_arr == 0).sum())
        c1 = int((tier_arr == 1).sum())
        c2 = int((tier_arr == 2).sum())
        return {
            "aman_count": c0,
            "aman_pct": round(c0 / n_test * 100.0, 2),
            "ringan_count": c1,
            "ringan_pct": round(c1 / n_test * 100.0, 2),
            "kritis_count": c2,
            "kritis_pct": round(c2 / n_test * 100.0, 2),
        }

    tier_if_stats = _tier_summary(if_tier_test)
    tier_oc_stats = _tier_summary(oc_tier_test)

    test_chart_labels = work_df["waktu_chart"].iloc[split_idx:].reset_index(drop=True)
    test_if_scores = if_score_all[split_idx:]
    test_oc_scores = oc_score_all[split_idx:]

    n_chart = min(1500, len(test_if_scores))
    chart_idx = np.linspace(0, len(test_if_scores) - 1, n_chart, dtype=int) if n_chart > 0 else np.array([], dtype=int)
    risk_trend = {
        "labels": test_chart_labels.iloc[chart_idx].tolist() if len(chart_idx) else [],
        "if_scores": np.round(test_if_scores[chart_idx], 2).tolist() if len(chart_idx) else [],
        "ocsvm_scores": np.round(test_oc_scores[chart_idx], 2).tolist() if len(chart_idx) else [],
    }

    report(94)

    is_test_split = [0] * split_idx + [1] * (n_total - split_idx)
    records = list(
        zip(
            work_df["waktu_table"].tolist(),
            np.round(work_df["suhu_ruang"].to_numpy(), 2).tolist(),
            np.round(work_df["kelembapan"].to_numpy(), 2).tolist(),
            np.round(work_df["kadar_gas"].to_numpy(), 0).astype(int).tolist(),
            np.round(work_df["debu_pm25"].to_numpy(), 2).tolist(),
            if_tier_all.tolist(),
            np.round(if_score_all, 2).tolist(),
            oc_tier_all.tolist(),
            np.round(oc_score_all, 2).tolist(),
            work_df["rec_key"].tolist(),
            is_test_split,
        )
    )

    report(100)

    return {
        "summary": {
            "total_raw": int(total_raw),
            "total_dataset": int(n_total),
            "train_count": int(split_idx),
            "test_count": int(len(if_tier_test)),
            "excluded_count": excluded_count,
            "source_if": source_if_label,
            "source_ocsvm": source_oc_label,
        },
        "tabel_2": {
            "if": tier_if_stats,
            "ocsvm": tier_oc_stats,
        },
        "risk_trend": risk_trend,
        "records": records,
    }
