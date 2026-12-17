from django.urls import path
from . import views

app_name = 'kontrol'

urlpatterns = [
    path('', views.index, name='index'),
    path('api/toggle/', views.api_toggle, name='api_toggle'),
]
