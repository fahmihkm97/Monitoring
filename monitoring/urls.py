from django.urls import path
from . import views

app_name = 'monitoring'

urlpatterns = [
    path('', views.index, name='index'),
    path('api/data/', views.api_data, name='api_data'),
    path('api/control/', views.api_control, name='api_control'),
    path('download-csv/', views.download_csv, name='download_csv'),
]
