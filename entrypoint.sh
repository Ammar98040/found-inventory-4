#!/bin/bash
set -e

# ملاحظة: لا ننسخ أي ملف .env.deploy هنا.
# كل متغيرات البيئة يجب أن تأتي من Dokploy/المضيف مباشرةً لتفادي تجاوز الإعدادات الحقيقية بقيم قديمة.

# الانتظار حتى تصبح PostgreSQL جاهزة (يُدعم DB_* أو DATABASE_URL)
echo "Waiting for PostgreSQL..."
python - <<'PY'
import os, sys, time
from urllib.parse import urlparse
import psycopg2

host = os.environ.get('DB_HOST', 'localhost')
port = os.environ.get('DB_PORT', '5432')
name = os.environ.get('DB_NAME')
user = os.environ.get('DB_USER')
password = os.environ.get('DB_PASSWORD')

url = os.environ.get('DATABASE_URL')
if url:
    u = urlparse(url)
    host = u.hostname or host
    port = str(u.port or port)
    name = (u.path or '').lstrip('/') or name
    user = u.username or user
    password = u.password or password

for attempt in range(1, 31):
    try:
        psycopg2.connect(host=host, port=port, dbname=name, user=user,
                         password=password, connect_timeout=5).close()
        print("PostgreSQL is ready.")
        sys.exit(0)
    except Exception as exc:
        print(f"[{attempt}/30] PostgreSQL not ready: {exc}")
        time.sleep(2)

print("ERROR: PostgreSQL did not become ready in time.", file=sys.stderr)
sys.exit(1)
PY

# تشغيل migrations ضد PostgreSQL
echo "Running database migrations..."
python manage.py migrate --noinput

# نقل أي صور قديمة على القرص إلى قاعدة البيانات (آمن للتكرار)
python manage.py import_media_to_db || true

# جمع الملفات الثابتة
python manage.py collectstatic --noinput --clear 2>/dev/null || true

# تشغيل التطبيق (Coolify يمرّر PORT؛ الافتراضي 8000)
PORT="${PORT:-8000}"
exec gunicorn --bind "0.0.0.0:${PORT}" \
  --workers 2 \
  --threads 4 \
  --timeout 120 \
  --access-logfile - \
  --error-logfile - \
  inventory_project.wsgi:application
