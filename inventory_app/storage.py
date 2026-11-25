"""تخزين ملفات الرفع (صور المنتجات) داخل قاعدة البيانات.

الصور تُحفظ في جدول StoredFile، فتبقى مع PostgreSQL ولا تحتاج Volume أو مجلداً خارجياً.
ملفات قديمة على القرص (MEDIA_ROOT) تُنقل تلقائياً إلى القاعدة عند أول طلب لها أو عند التشغيل.
"""
import mimetypes
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage
from django.utils.deconstruct import deconstructible

FALLBACK_CONTENT_TYPE = 'application/octet-stream'


def guess_content_type(name):
    return mimetypes.guess_type(name)[0] or FALLBACK_CONTENT_TYPE


def _legacy_storage():
    """مجلد MEDIA_ROOT القديم (للقراءة والنقل فقط)."""
    return FileSystemStorage(location=str(settings.MEDIA_ROOT))


@deconstructible
class DatabaseStorage(Storage):
    """Storage يحفظ المحتوى في جدول StoredFile."""

    # --- القراءة ---
    def _row(self, name):
        from .models import StoredFile
        return StoredFile.objects.filter(name=name).first()

    def get_stored(self, name):
        """يرجع صف StoredFile للملف، وينقله من القرص القديم تلقائياً إن لزم. أو None."""
        row = self._row(name)
        if row is not None:
            return row
        legacy = _legacy_storage()
        try:
            if name and legacy.exists(name):
                with legacy.open(name) as handle:
                    return self.write(name, handle.read(), overwrite=False)
        except (OSError, ValueError, SuspiciousFileOperation):
            return None
        return None

    def _open(self, name, mode='rb'):
        row = self.get_stored(name)
        if row is None:
            raise FileNotFoundError(name)
        return ContentFile(bytes(row.content), name=name)

    def exists(self, name):
        from .models import StoredFile
        if StoredFile.objects.filter(name=name).exists():
            return True
        try:
            return bool(name) and _legacy_storage().exists(name)
        except (OSError, ValueError, SuspiciousFileOperation):
            return False

    def size(self, name):
        from .models import StoredFile
        value = StoredFile.objects.filter(name=name).values_list('size', flat=True).first()
        if value is not None:
            return value
        return _legacy_storage().size(name)

    def url(self, name):
        if name is None:
            raise ValueError("The file has no name.")
        return settings.MEDIA_URL + quote(name.lstrip('/'))

    def listdir(self, path):
        from .models import StoredFile
        prefix = path.strip('/')
        prefix = prefix + '/' if prefix else ''
        files, dirs = set(), set()
        for name in StoredFile.objects.filter(name__startswith=prefix).values_list('name', flat=True):
            rest = name[len(prefix):]
            head, sep, _tail = rest.partition('/')
            (dirs if sep else files).add(head)
        return sorted(dirs), sorted(files)

    # --- الكتابة ---
    def write(self, name, data, overwrite=True):
        """يكتب بايتات باسم محدد. overwrite=False لا يغيّر ملفاً موجوداً."""
        from .models import StoredFile
        if not overwrite:
            existing = StoredFile.objects.filter(name=name).first()
            if existing is not None:
                return existing
        row, _created = StoredFile.objects.update_or_create(
            name=name,
            defaults={'content': data, 'size': len(data), 'content_type': guess_content_type(name)},
        )
        return row

    def _save(self, name, content):
        data = b''.join(content.chunks())
        self.write(name, data, overwrite=True)
        return name

    def delete(self, name):
        from .models import StoredFile
        StoredFile.objects.filter(name=name).delete()


def import_legacy_media():
    """ينقل كل ملفات MEDIA_ROOT القديمة إلى القاعدة. آمن للتكرار. يرجع عدد الملفات الجديدة."""
    root = Path(settings.MEDIA_ROOT)
    if not root.is_dir():
        return 0
    storage = DatabaseStorage()
    imported = 0
    for path in root.rglob('*'):
        if not path.is_file() or path.name == '.gitkeep':
            continue
        name = path.relative_to(root).as_posix()
        if storage._row(name) is None:
            storage.write(name, path.read_bytes(), overwrite=False)
            imported += 1
    return imported

