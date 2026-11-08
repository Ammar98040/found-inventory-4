# دليل النشر على Coolify / VPS

المنصة المستهدفة: Coolify (مثل لوحة pyApp على `31.97.197.188:3000`).
المنفذ الداخلي: **8000**. قاعدة البيانات: **PostgreSQL فقط**.

## الخطوات

### 1. إنشاء ملف ZIP للنشر
- استخدم مستودع Git متصلاً بـ Dokploy أو ارفع ملفات المصدر المطلوبة.
- لا تضع ملفات `.env` أو `.env.deploy` أو قواعد البيانات أو ملفات `media` في الأرشيف.
- لا يوجد تحميل تلقائي لملف `.env.deploy`؛ أضف متغيرات الإنتاج من لوحة Dokploy → Environment.
- عند إنشاء ZIP يدوياً، استبعد الملفات والمجلدات المذكورة أعلاه حتى لو كانت قواعد `.gitignore` موجودة.

### 2. رفع على Coolify (أو Dokploy)
- اربط المستودع: `https://github.com/Ammar98040/found-inventory-4`
- Build Pack: **Dockerfile** (الملف موجود في جذر المشروع)
- **Ports Exposes**: `8000`
- أضف النطاق: `inventory.qrtably.com`
- تأكد أن النطاق يشير إلى IP السيرفر (31.97.197.188)
- فعّل الاتصال بالشبكة المشتركة إذا كانت PostgreSQL مورداً منفصلاً في Coolify

### 3. إنشاء مدير النظام (بعد أول تشغيل)
اتصل بالحاوية أو استخدم Terminal في Dokploy:
```bash
python manage.py createsuperuser
```

### 4. إعدادات قاعدة البيانات (PostgreSQL فقط)
- لا يوجد دعم لـ SQLite نهائياً — قاعدة البيانات الوحيدة هي PostgreSQL.
- تُضبط متغيرات الاتصال في Coolify → Environment:
  - رابط واحد `DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DBNAME`
  - أو `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`
- تأكد من إضافة **Persistent Volume** لقاعدة بيانات PostgreSQL.
- لا تضع أي ملف `.env.deploy` داخل الصورة؛ الإعدادات تُدار من لوحة Dokploy.

### 5. إذا ظهر خطأ "Too many open files"
نفّذ على السيرفر عبر SSH:
```bash
echo fs.inotify.max_user_watches=524288 | sudo tee -a /etc/sysctl.conf
echo fs.inotify.max_user_instances=512 | sudo tee -a /etc/sysctl.conf
sudo sysctl -p
```
