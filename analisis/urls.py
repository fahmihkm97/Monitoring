from django.urls import path
from . import views

app_name = 'analisis'

urlpatterns = [
    path('', views.index, name='index'),
    path('analisis.css', views.serve_css, name='serve_css'),
    path('analisis.js', views.serve_js, name='serve_js'),
    path('api/run/', views.api_run, name='api_run'),
    path('api/latest/', views.api_latest, name='api_latest'),
    path('api/status/<str:job_id>/', views.api_status, name='api_status'),
    path('download-csv/', views.download_csv, name='download_csv'),
]
