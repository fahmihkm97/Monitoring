from django.urls import path
from . import views

app_name = 'monitoring'

urlpatterns = [
    path('', views.index, name='index'),
    path('api/data/', views.api_data, name='api_data'),
    path('download-csv/', views.download_csv, name='download_csv'),
    path('manifest.json', views.pwa_manifest, name='manifest'),
    path('sw.js', views.pwa_sw, name='sw'),
    path('pwa-icon-<int:size>.png', views.pwa_icon, name='pwa_icon'),
    path('pwa-icon-maskable-<int:size>.png', views.pwa_icon_maskable, name='pwa_icon_maskable'),
]
