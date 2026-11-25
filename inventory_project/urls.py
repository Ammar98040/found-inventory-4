"""
URL configuration for inventory_project project.
"""
from django.urls import path, include, re_path
from django.conf import settings
from django.conf.urls.static import static
from inventory_app.media_views import serve_media
from inventory_app import views
from django.http import HttpResponse

def sys_check(request):
    """فحص سريع لتخزين الصور (للمشرفين فقط)."""
    if not request.user.is_staff:
        return HttpResponse("Access Denied", status=403)
    from inventory_app.models import StoredFile
    from django.db.models import Sum
    stats = StoredFile.objects.aggregate(total=Sum('size'))
    lines = [
        "Storage: database (StoredFile)",
        f"MEDIA_URL: {settings.MEDIA_URL}",
        f"Stored files: {StoredFile.objects.count()}",
        f"Total size (bytes): {stats['total'] or 0}",
    ]
    return HttpResponse("<br>".join(lines))


urlpatterns = [
    # فحص النظام
    path('sys-check/', sys_check),

    # تسجيل الدخول والخروج - مخصص
    path('login/', views.custom_login, name='login'),
    path('logout/', views.custom_logout, name='logout'),
    path('', include('inventory_app.urls')),
    
    # تغيير مسار الميديا لتجاوز إعدادات Nginx القديمة التي قد تسبب مشاكل
    re_path(r'^uploads/(?P<path>.*)$', serve_media),
]

# Serve static files in development (Whitenoise handles this in production)
if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)

