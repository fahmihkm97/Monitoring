import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

DEFAULT_CONTROLS = {
    'power': True,
    'mute': False,
    'sht31': True,
    'mq135': True,
    'sharp': True,
}


def _get_session_controls(request):
    stored = request.session.get('sppg_controls')
    if not isinstance(stored, dict):
        stored = {}
    controls = {
        k: bool(stored.get(k, DEFAULT_CONTROLS[k]))
        for k in DEFAULT_CONTROLS
    }
    request.session['sppg_controls'] = controls
    return controls


def _get_supabase_headers():
    url = (
        getattr(settings, 'SUPABASE_URL', None)
        or os.environ.get('SUPABASE_URL', '')
    ).strip().rstrip('/')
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


def _fetch_supabase_controls(request):
    base_url, headers = _get_supabase_headers()
    if not base_url or not headers['apikey']:
        return _get_session_controls(request)

    endpoint = f"{base_url}/rest/v1/controls?id=eq.1&select=power,mute,sht31,mq135,sharp&limit=1"
    req = urllib.request.Request(endpoint, headers=headers, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            rows = json.loads(resp.read().decode('utf-8'))
            if isinstance(rows, list) and len(rows) > 0:
                row = rows[0]
                controls = {
                    k: bool(row.get(k, DEFAULT_CONTROLS[k]))
                    for k in DEFAULT_CONTROLS
                }
                request.session['sppg_controls'] = controls
                return controls
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        pass

    return _get_session_controls(request)


def _upsert_supabase_controls(controls):
    base_url, headers = _get_supabase_headers()
    if not base_url or not headers['apikey']:
        return False, 'Konfigurasi Supabase belum tersedia.'

    headers['Prefer'] = 'resolution=merge-duplicates,return=representation'
    endpoint = f"{base_url}/rest/v1/controls?on_conflict=id"
    body = json.dumps({
        'id': 1,
        'power': bool(controls.get('power', True)),
        'mute': bool(controls.get('mute', False)),
        'sht31': bool(controls.get('sht31', True)),
        'mq135': bool(controls.get('mq135', True)),
        'sharp': bool(controls.get('sharp', True)),
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }).encode('utf-8')

    req = urllib.request.Request(endpoint, data=body, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            if 200 <= resp.status < 300:
                return True, ''
            return False, f'HTTP {resp.status}'
    except TimeoutError:
        return False, 'Koneksi ke Supabase timeout.'
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='ignore')
        return False, f'HTTP {exc.code}: {detail}'
    except urllib.error.URLError as exc:
        return False, str(exc.reason)


def index(request):
    context = {
        'active_page': 'kontrol',
        'controls': _fetch_supabase_controls(request),
    }
    return render(request, 'kontrol.html', context)


@require_POST
def api_toggle(request):
    try:
        payload = json.loads(request.body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'error': 'Payload tidak valid'}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({'ok': False, 'error': 'Payload tidak valid'}, status=400)

    controls = _fetch_supabase_controls(request)
    key = payload.get('key')
    value = payload.get('value')
    if key in controls and isinstance(value, bool):
        controls[key] = value
        ok, err = _upsert_supabase_controls(controls)
        if not ok:
            return JsonResponse({'ok': False, 'error': err}, status=502)
        request.session['sppg_controls'] = controls
        return JsonResponse({'ok': True, 'controls': controls})

    return JsonResponse({'ok': False, 'error': 'Parameter kontrol tidak dikenal'}, status=400)
