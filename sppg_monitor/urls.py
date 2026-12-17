from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('monitoring.urls')),
    path('monitoring/', include('monitoring.urls')),
    path('kontrol/', include('kontrol.urls')),
    path('analisis/', include('analisis.urls')),
]
