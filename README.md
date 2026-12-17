# SPPG Monitor — Sistem Monitoring, Kontrol & Analisis ML (Django)

Proyek web Django untuk **Sistem Monitoring Penyimpanan Pangan (SPPG)** dengan tiga aplikasi terpisah: `monitoring`, `kontrol`, dan `analisis`.

## Struktur Proyek

```text
sppg_monitor/
├── manage.py
├── requirements.txt
├── sppg_monitor/
│   ├── __init__.py
│   ├── settings.py
│   ├── urls.py
│   └── wsgi.py
├── monitoring/
│   ├── __init__.py
│   ├── apps.py
│   ├── urls.py
│   ├── views.py
│   ├── monitoring.html
│   ├── monitoring.css
│   └── monitoring.js
├── kontrol/
│   ├── __init__.py
│   ├── apps.py
│   ├── urls.py
│   ├── views.py
│   ├── kontrol.html
│   ├── kontrol.css
│   └── kontrol.js
└── analisis/
    ├── __init__.py
    ├── apps.py
    ├── urls.py
    ├── views.py
    ├── analisis.html
    ├── analisis.css
    └── analisis.js
```

## Cara Menjalankan

```bash
python -m venv venv
# Windows: venv\Scripts\activate
# Linux/Mac: source venv/bin/activate

pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Buka browser ke:
- Monitoring: `http://127.0.0.1:8000/` atau `http://127.0.0.1:8000/monitoring/`
- Kontrol: `http://127.0.0.1:8000/kontrol/`
- Analisis ML: `http://127.0.0.1:8000/analisis/`
# Monitoring
