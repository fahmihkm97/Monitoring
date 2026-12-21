import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from monitoring.views import _compute_device_status, _fetch_supabase_records

logger = logging.getLogger(__name__)

ALLOWED_KEYS = ('power', 'mute', 'sht30', 'mq135', 'sharp')

DEFAULT_CONTROLS = {
    'power': True,
    'mute': False,
    'sht30': True,
    'mq135': True,
    'sharp': True,
}


def _get_supabase_headers():
    url = (
        getattr(settings, 'SUPABASE_URL', None)
        or os.environ.get('SUPABASE_URL', '')
    ).strip().rstrip('/')
    if url.endswith('/rest/v1'):
        url = url[:-8].rstrip('/')

    key = (
        getattr(settings, 'SUPABASE_KEY', None)
        or os.environ.get('SUPABASE_SERVICE_ROLE_KEY', '')
        or os.environ.get('SUPABASE_ANON_KEY', '')
        or os.environ.get('SUPABASE_KEY', '')
    ).strip()

    headers = {
        'apikey': key,
        'Authorization': f'Bearer {key}',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }
    return url, headers


def _parse_controls_row(row):
    return {
        k: DEFAULT_CONTROLS[k] if row.get(k) is None else bool(row.get(k))
        for k in ALLOWED_KEYS
    }


def _request_json(endpoint, headers, method='GET', body=None, timeout=6):
    data_bytes = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(endpoint, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8').strip()
            parsed = json.loads(raw) if raw else None
            return True, resp.status, parsed, ''
    except TimeoutError:
        logger.error('Supabase %s timeout: %s', method, endpoint)
        return False, 0, None, 'Koneksi ke Supabase timeout.'
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='ignore')
        logger.error('Supabase %s HTTP %s: %s', method, exc.code, detail[:500])
        return False, exc.code, None, 'Gagal menghubungi server Supabase.'
    except urllib.error.URLError as exc:
        logger.error('Supabase %s URLError: %s', method, exc.reason)
        return False, 0, None, 'Tidak dapat terhubung ke server Supabase.'
    except ValueError:
        logger.error('Supabase %s respons JSON tidak valid: %s', method, endpoint)
        return False, 0, None, 'Respons Supabase tidak valid.'


def _fetch_supabase_controls():
    base_url, headers = _get_supabase_headers()
    if not base_url or not headers['apikey']:
        logger.error('Konfigurasi Supabase belum tersedia di app kontrol.')
        return DEFAULT_CONTROLS.copy(), False, 'Konfigurasi Supabase belum tersedia.'

    select_cols = ','.join(ALLOWED_KEYS)
    endpoint = f'{base_url}/rest/v1/controls?id=eq.1&select={select_cols}&limit=1'
    ok, _, rows, err = _request_json(endpoint, headers, method='GET')
    if not ok:
        return DEFAULT_CONTROLS.copy(), False, err

    if isinstance(rows, list) and len(rows) > 0:
        return _parse_controls_row(rows[0]), True, ''

    logger.warning('Baris controls id=1 belum ditemukan di Supabase.')
    return (
        DEFAULT_CONTROLS.copy(),
        False,
        'Data kontrol (id=1) belum tersedia di Supabase.',
    )


def _build_device_status(controls, loaded, load_error=''):
    controls_state = {
        'loaded': bool(loaded),
        'power': controls.get('power') if loaded else None,
        'any_sensor': (
            any(bool(controls.get(k)) for k in ('sht30', 'mq135', 'sharp'))
            if loaded
            else None
        ),
        'active': (
            bool(controls.get('power'))
            and any(bool(controls.get(k)) for k in ('sht30', 'mq135', 'sharp'))
            if loaded
            else None
        ),
        'reason': load_error if not loaded else '',
    }
    records, _, _ = _fetch_supabase_records(max_rows=1)
    latest_rec = records[0] if records else None
    return _compute_device_status(latest_rec, controls_state)


def _patch_supabase_controls(updates):
    base_url, headers = _get_supabase_headers()
    if not base_url or not headers['apikey']:
        logger.error('Konfigurasi Supabase belum tersedia di app kontrol.')
        return None, False, 'Konfigurasi Supabase belum tersedia.'

    now_iso = datetime.now(timezone.utc).isoformat()
    patch_body = {**updates, 'updated_at': now_iso}
    patch_headers = {**headers, 'Prefer': 'return=representation'}
    patch_endpoint = f'{base_url}/rest/v1/controls?id=eq.1'

    ok, status, data, err = _request_json(
        patch_endpoint, patch_headers, method='PATCH', body=patch_body
    )
    if not ok:
        return None, False, err

    if isinstance(data, list) and len(data) > 0:
        return _parse_controls_row(data[0]), True, ''

    if isinstance(data, list) and len(data) == 0:
        insert_body = {'id': 1, **DEFAULT_CONTROLS, **updates, 'updated_at': now_iso}
        insert_headers = {
            **headers,
            'Prefer': 'resolution=ignore-duplicates,return=representation',
        }
        insert_endpoint = f'{base_url}/rest/v1/controls?on_conflict=id'
        ok_ins, _, data_ins, err_ins = _request_json(
            insert_endpoint, insert_headers, method='POST', body=insert_body
        )
        if not ok_ins:
            return None, False, err_ins
        if isinstance(data_ins, list) and len(data_ins) > 0:
            return _parse_controls_row(data_ins[0]), True, ''

        ok_retry, _, data_retry, err_retry = _request_json(
            patch_endpoint, patch_headers, method='PATCH', body=patch_body
        )
        if not ok_retry:
            return None, False, err_retry
        if isinstance(data_retry, list) and len(data_retry) > 0:
            return _parse_controls_row(data_retry[0]), True, ''

    if status == 204 or data is None:
        return None, True, ''

    return None, False, 'Data kontrol (id=1) tidak dapat diperbarui.'


def index(request):
    controls, loaded, load_error = _fetch_supabase_controls()
    device_status = _build_device_status(controls, loaded, load_error)
    context = {
        'active_page': 'kontrol',
        'controls': controls,
        'controls_loaded': loaded,
        'controls_error': load_error,
        'device_status': device_status,
    }
    return render(request, 'kontrol.html', context)


@require_POST
def api_toggle(request):
    try:
        payload = json.loads(request.body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Payload tidak valid.'}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({'ok': False, 'error': 'Payload tidak valid.'}, status=400)

    updates = {}
    if 'updates' in payload:
        raw_updates = payload.get('updates')
        if not isinstance(raw_updates, dict) or not raw_updates:
            return JsonResponse(
                {'ok': False, 'error': 'Daftar pembaruan kontrol tidak valid.'},
                status=400,
            )
        for key, value in raw_updates.items():
            if key not in ALLOWED_KEYS or not isinstance(value, bool):
                return JsonResponse(
                    {'ok': False, 'error': 'Parameter kontrol tidak valid.'},
                    status=400,
                )
            updates[key] = value
    else:
        key = payload.get('key')
        value = payload.get('value')
        if key not in ALLOWED_KEYS or not isinstance(value, bool):
            return JsonResponse(
                {'ok': False, 'error': 'Parameter kontrol tidak dikenal.'},
                status=400,
            )
        updates[key] = value

    updated_controls, ok, err = _patch_supabase_controls(updates)
    if not ok:
        return JsonResponse({'ok': False, 'error': err}, status=502)

    if updated_controls is not None:
        device_status = _build_device_status(updated_controls, True)
        return JsonResponse({
            'ok': True,
            'controls': updated_controls,
            'device_status': device_status,
        })
    return JsonResponse({'ok': True, 'updated': updates})
