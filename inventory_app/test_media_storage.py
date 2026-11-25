"""اختبارات تخزين الصور داخل قاعدة البيانات بدل مجلد خارجي (لا حاجة لـ Volume)."""
import io
import json
import tempfile
import zipfile
from pathlib import Path

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from inventory_app.models import Product, StoredFile
from inventory_app.storage import DatabaseStorage, import_legacy_media


class DatabaseStorageTests(TestCase):
    def test_default_storage_is_database_storage(self):
        self.assertIsInstance(default_storage._wrapped, DatabaseStorage)

    def test_save_open_exists_size_url_delete(self):
        name = default_storage.save('products/a.jpg', ContentFile(b'abc123'))
        self.assertEqual(name, 'products/a.jpg')
        self.assertTrue(default_storage.exists(name))
        with default_storage.open(name) as f:
            self.assertEqual(f.read(), b'abc123')
        self.assertEqual(default_storage.size(name), 6)
        self.assertEqual(default_storage.url(name), '/uploads/products/a.jpg')
        default_storage.delete(name)
        self.assertFalse(default_storage.exists(name))
        self.assertEqual(StoredFile.objects.count(), 0)

    def test_same_name_never_overwrites_existing_file(self):
        first = default_storage.save('products/dup.jpg', ContentFile(b'one'))
        second = default_storage.save('products/dup.jpg', ContentFile(b'two'))
        self.assertNotEqual(first, second)
        self.assertEqual(default_storage.open(first).read(), b'one')
        self.assertEqual(default_storage.open(second).read(), b'two')

    def test_product_image_is_stored_in_database_not_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=Path(tmp)):
            product = Product.objects.create(product_number='P-1', quantity=1)
            product.image.save('pic.jpg', ContentFile(b'jpegbytes'), save=True)
            self.assertEqual(StoredFile.objects.filter(name=product.image.name).count(), 1)
            self.assertEqual(list(Path(tmp).rglob('*.jpg')), [])
            product.image.delete(save=True)
            self.assertEqual(StoredFile.objects.count(), 0)


class MediaServingTests(TestCase):
    def setUp(self):
        self.name = default_storage.save('products/serve.jpg', ContentFile(b'IMAGEBYTES'))
        self.url = default_storage.url(self.name)

    def test_serves_bytes_with_type_and_cache_headers(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'IMAGEBYTES')
        self.assertEqual(response['Content-Type'], 'image/jpeg')
        self.assertIn('max-age', response['Cache-Control'])
        self.assertTrue(response['ETag'])

    def test_returns_304_when_etag_matches(self):
        etag = self.client.get(self.url)['ETag']
        response = self.client.get(self.url, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(response.status_code, 304)

    def test_missing_file_and_path_tricks_return_404(self):
        for bad in ('/uploads/products/nope.jpg', '/uploads/../settings.py', '/uploads/products/../../manage.py'):
            self.assertEqual(self.client.get(bad).status_code, 404, bad)

    def test_non_image_is_served_as_attachment(self):
        default_storage.save('products/notes.txt', ContentFile(b'hello'))
        response = self.client.get('/uploads/products/notes.txt')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])


class LegacyDiskMigrationTests(TestCase):
    """صور قديمة على القرص تُنقل تلقائياً إلى قاعدة البيانات (النظام يعالج نفسه)."""

    def test_old_disk_file_is_served_and_copied_into_database(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=Path(tmp)):
            (Path(tmp) / 'products').mkdir()
            (Path(tmp) / 'products' / 'old.jpg').write_bytes(b'OLDIMAGE')
            response = self.client.get('/uploads/products/old.jpg')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b'OLDIMAGE')
            self.assertTrue(StoredFile.objects.filter(name='products/old.jpg').exists())

    def test_import_legacy_media_command_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=Path(tmp)):
            (Path(tmp) / 'products').mkdir()
            (Path(tmp) / 'products' / 'one.jpg').write_bytes(b'1')
            (Path(tmp) / 'products' / 'two.png').write_bytes(b'2')
            self.assertEqual(import_legacy_media(), 2)
            self.assertEqual(import_legacy_media(), 0)
            call_command('import_media_to_db', verbosity=0)
            self.assertEqual(StoredFile.objects.count(), 2)

    def test_new_upload_does_not_overwrite_old_disk_file_with_same_name(self):
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=Path(tmp)):
            (Path(tmp) / 'products').mkdir()
            (Path(tmp) / 'products' / 'same.jpg').write_bytes(b'OLD')
            saved = default_storage.save('products/same.jpg', ContentFile(b'NEW'))
            self.assertNotEqual(saved, 'products/same.jpg')
            self.assertEqual(default_storage.open('products/same.jpg').read(), b'OLD')


class BackupWithImagesTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='bk-admin', password='x-pass-123', is_superuser=True, is_staff=True)
        self.client.login(username='bk-admin', password='x-pass-123')

    def test_full_export_contains_images_stored_in_database(self):
        default_storage.save('products/exp.jpg', ContentFile(b'EXPORTME'))
        response = self.client.post(reverse('inventory_app:export_backup_full'))
        self.assertEqual(response.status_code, 200)
        zf = zipfile.ZipFile(io.BytesIO(response.content))
        self.assertEqual(zf.read('media/products/exp.jpg'), b'EXPORTME')
        self.assertEqual(json.loads(zf.read('manifest.json'))['images_in_zip'], 1)

    def test_import_restores_images_into_database_with_exact_names(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as zf:
            zf.writestr('data.json', json.dumps({'export_info': {}}))
            zf.writestr('media/products/restored.jpg', b'RESTORED')
        buffer.seek(0)
        buffer.name = 'backup.zip'
        response = self.client.post(reverse('inventory_app:import_backup'), {'backup_file': buffer})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StoredFile.objects.get(name='products/restored.jpg').content, b'RESTORED')
        self.assertEqual(self.client.get('/uploads/products/restored.jpg').content, b'RESTORED')
