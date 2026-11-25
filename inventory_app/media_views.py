"""عرض ملفات الرفع (صور المنتجات) من قاعدة البيانات."""
from django.core.files.storage import default_storage
from django.http import Http404, HttpResponse, HttpResponseNotModified

CACHE_SECONDS = 86400


def _is_safe_name(path):
    parts = path.split('/')
    return bool(path) and not path.startswith('/') and '' not in parts and '..' not in parts and '\\' not in path


def serve_media(request, path):
    """يخدم /uploads/<path> من قاعدة البيانات (مع ETag وتخزين مؤقت)."""
    if not _is_safe_name(path):
        raise Http404('Invalid path')
    row = default_storage.get_stored(path)
    if row is None:
        raise Http404('File not found')
    etag = f'"{row.pk}-{row.size}-{int(row.updated_at.timestamp())}"'
    if request.META.get('HTTP_IF_NONE_MATCH') == etag:
        not_modified = HttpResponseNotModified()
        not_modified['ETag'] = etag
        return not_modified
    response = HttpResponse(bytes(row.content), content_type=row.content_type)
    response['ETag'] = etag
    response['Cache-Control'] = f'public, max-age={CACHE_SECONDS}'
    if not row.content_type.startswith('image/'):
        response['Content-Disposition'] = 'attachment'
    return response
