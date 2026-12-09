web: gunicorn main:app --timeout 120 --graceful-timeout 30 --workers 1 --threads 4 --max-requests 300 --max-requests-jitter 50 --access-logfile - --error-logfile -
