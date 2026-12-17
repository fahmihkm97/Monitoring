from pathlib import Path

from django.contrib import admin
from django.contrib.staticfiles import finders
from django.core.exceptions import SuspiciousFileOperation
from django.http import Http404
from django.urls import include, path, re_path
from django.views.static import serve


def serve_static_asset(request, path):
    try:
        found = finders.find(path)
    except SuspiciousFileOperation:
        raise Http404('Static file not found')

    if not found:
        raise Http404('Static file not found')

    file_path = Path(found).resolve()
    if not file_path.is_file():
        raise Http404('Static file not found')

    return serve(request, file_path.name, document_root=str(file_path.parent))


urlpatterns = [
    path('admin/', admin.site.urls),
    re_path(
        r'^static/(?P<path>.*\.(?i:css|js|png|jpg|jpeg|svg|webp|ico|woff2?))$',
        serve_static_asset,
    ),
    path('', include('monitoring.urls')),
    path(
        'monitoring/',
        include(('monitoring.urls', 'monitoring'), namespace='monitoring_page'),
    ),
    path('kontrol/', include('kontrol.urls')),
    path('analisis/', include('analisis.urls')),
]
