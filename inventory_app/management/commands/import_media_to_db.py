from django.core.management.base import BaseCommand

from inventory_app.storage import import_legacy_media


class Command(BaseCommand):
    help = 'ينقل صور MEDIA_ROOT القديمة (على القرص) إلى قاعدة البيانات. آمن للتكرار.'

    def handle(self, *args, **options):
        count = import_legacy_media()
        if options.get('verbosity', 1) > 0:
            self.stdout.write(f'تم نقل {count} ملف إلى قاعدة البيانات')
