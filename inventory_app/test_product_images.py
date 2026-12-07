"""اختبارات رفع صور المنتجات جماعياً وربطها تلقائياً برقم الصنف."""
import io
import json
import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from inventory_app.models import Product
from inventory_app.ocr_service import gemini_models
from inventory_app.product_images import (
    compress_image,
    find_product,
    normalize_product_number,
)


def make_image_bytes(size=(2400, 1800), color=(200, 30, 30), fmt='JPEG'):
    buffer = io.BytesIO()
    Image.new('RGB', size, color).save(buffer, format=fmt)
    return buffer.getvalue()


def make_upload(name='a.jpg', **kwargs):
    return SimpleUploadedFile(name, make_image_bytes(**kwargs), content_type='image/jpeg')


class GeminiModelsConfigTest(TestCase):
    def test_default_uses_latest_flash_alias_only(self):
        with patch.dict('os.environ', {}, clear=False):
            os.environ.pop('GEMINI_MODELS', None)
            self.assertEqual(gemini_models(), ('gemini-flash-latest',))

    def test_env_override_is_split_and_trimmed(self):
        with patch.dict('os.environ', {'GEMINI_MODELS': ' model-a , model-b ,,'}):
            self.assertEqual(gemini_models(), ('model-a', 'model-b'))


class NormalizeProductNumberTest(TestCase):
    def test_converts_eastern_arabic_digits_to_western(self):
        self.assertEqual(normalize_product_number('١٩٧'), '197')

    def test_strips_spaces_and_uppercases_letters(self):
        self.assertEqual(normalize_product_number('  g 9 '), 'G9')

    def test_returns_empty_string_for_none(self):
        self.assertEqual(normalize_product_number(None), '')


class FindProductTest(TestCase):
    def setUp(self):
        self.product = Product.objects.create(product_number='G9', name='شنطة')

    def test_matches_case_insensitively(self):
        self.assertEqual(find_product('g9'), self.product)

    def test_returns_none_when_number_unknown(self):
        self.assertIsNone(find_product('ZZZ'))

    def test_returns_none_for_empty_number(self):
        self.assertIsNone(find_product(''))


class CompressImageTest(TestCase):
    def test_downscales_large_image_and_outputs_jpeg(self):
        data = compress_image(make_image_bytes((3000, 2000)))
        with Image.open(io.BytesIO(data)) as result:
            self.assertEqual(result.format, 'JPEG')
            self.assertLessEqual(max(result.size), 1400)

    def test_rejects_image_over_pixel_limit_before_decoding(self):
        with patch('inventory_app.product_images.MAX_PIXELS', 1000):
            with self.assertRaises(ValueError):
                compress_image(make_image_bytes((100, 100)))

    def test_rejects_unsupported_format(self):
        with self.assertRaises(ValueError):
            compress_image(make_image_bytes((50, 50), fmt='GIF'))

    def test_rejects_animated_image(self):
        buffer = io.BytesIO()
        frames = [Image.new('RGB', (20, 20), (i * 40, 0, 0)) for i in range(3)]
        frames[0].save(buffer, format='WEBP', save_all=True, append_images=frames[1:])
        with self.assertRaises(ValueError):
            compress_image(buffer.getvalue())

    def test_transparent_png_is_flattened_on_white(self):
        buffer = io.BytesIO()
        Image.new('RGBA', (40, 40), (0, 0, 0, 0)).save(buffer, format='PNG')
        with Image.open(io.BytesIO(compress_image(buffer.getvalue()))) as result:
            r, g, b = result.getpixel((20, 20))
        self.assertGreater(min(r, g, b), 240)

    def test_rejects_non_image_bytes(self):
        with self.assertRaises(ValueError):
            compress_image(b'not an image')


class ProductImageApiTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username='admin', password='pw')
        self.client.login(username='admin', password='pw')
        self.product = Product.objects.create(product_number='197', name='ظهر')
        self.analyze_url = reverse('inventory_app:product_images_analyze')
        self.apply_url = reverse('inventory_app:product_images_apply')

    def test_page_loads(self):
        response = self.client.get(reverse('inventory_app:product_images'))
        self.assertEqual(response.status_code, 200)

    def test_analyze_returns_matched_product(self):
        with patch('inventory_app.product_images.read_item_number', return_value=('١٩٧', 0.95)):
            response = self.client.post(self.analyze_url, {'image': make_upload()})
        body = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body['number'], '197')
        self.assertEqual(body['product']['id'], self.product.id)
        self.assertFalse(body['product']['has_image'])

    def test_analyze_reports_unmatched_number(self):
        with patch('inventory_app.product_images.read_item_number', return_value=('999', 0.9)):
            response = self.client.post(self.analyze_url, {'image': make_upload()})
        body = json.loads(response.content)
        self.assertEqual(body['number'], '999')
        self.assertIsNone(body['product'])

    def test_analyze_reports_unreadable_number(self):
        with patch('inventory_app.product_images.read_item_number', return_value=('', 0.0)):
            response = self.client.post(self.analyze_url, {'image': make_upload()})
        body = json.loads(response.content)
        self.assertEqual(body['number'], '')
        self.assertIsNone(body['product'])

    def test_analyze_surfaces_ai_error(self):
        with patch('inventory_app.product_images.read_item_number', side_effect=RuntimeError('quota')):
            response = self.client.post(self.analyze_url, {'image': make_upload()})
        self.assertEqual(response.status_code, 502)
        self.assertIn('error', json.loads(response.content))

    def test_analyze_hides_internal_error_details(self):
        with patch('inventory_app.product_images.read_item_number',
                   side_effect=RuntimeError('quota exceeded project=secret-123')):
            response = self.client.post(self.analyze_url, {'image': make_upload()})
        self.assertEqual(response.status_code, 502)
        self.assertNotIn('secret-123', response.content.decode())

    def test_apply_removes_old_file_after_replacing(self):
        from inventory_app.models import StoredFile
        self.client.post(self.apply_url, {'product_id': self.product.id, 'image': make_upload()})
        self.product.refresh_from_db()
        old_name = self.product.image.name
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                self.apply_url, {'product_id': self.product.id, 'image': make_upload(), 'replace': '1'}
            )
        self.product.refresh_from_db()
        self.assertNotEqual(self.product.image.name, old_name)
        self.assertFalse(StoredFile.objects.filter(name=old_name).exists())
        self.assertTrue(StoredFile.objects.filter(name=self.product.image.name).exists())

    def test_analyze_rejects_non_image(self):
        bad = SimpleUploadedFile('a.jpg', b'garbage', content_type='image/jpeg')
        response = self.client.post(self.analyze_url, {'image': bad})
        self.assertEqual(response.status_code, 400)

    def test_analyze_requires_login(self):
        self.client.logout()
        response = self.client.post(self.analyze_url, {'image': make_upload()})
        self.assertEqual(response.status_code, 401)

    def test_lookup_finds_product_by_number(self):
        response = self.client.get(reverse('inventory_app:product_images_lookup'), {'number': '١٩٧'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)['product']['id'], self.product.id)

    def test_lookup_returns_null_product_when_missing(self):
        response = self.client.get(reverse('inventory_app:product_images_lookup'), {'number': 'nope'})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(json.loads(response.content)['product'])

    def test_apply_saves_compressed_image(self):
        response = self.client.post(
            self.apply_url, {'product_id': self.product.id, 'image': make_upload()}
        )
        self.assertEqual(response.status_code, 200)
        self.product.refresh_from_db()
        self.assertTrue(self.product.image)
        with self.product.image.open('rb') as handle:
            with Image.open(handle) as saved:
                self.assertLessEqual(max(saved.size), 1400)

    def test_apply_keeps_existing_image_unless_replace(self):
        self.client.post(self.apply_url, {'product_id': self.product.id, 'image': make_upload(color=(1, 2, 3))})
        self.product.refresh_from_db()
        first_name = self.product.image.name

        response = self.client.post(self.apply_url, {'product_id': self.product.id, 'image': make_upload()})
        self.assertEqual(response.status_code, 409)
        self.product.refresh_from_db()
        self.assertEqual(self.product.image.name, first_name)

    def test_apply_replaces_when_requested_and_clears_image_url(self):
        Product.objects.filter(pk=self.product.pk).update(image_url='http://old/x.jpg')
        response = self.client.post(
            self.apply_url,
            {'product_id': self.product.id, 'image': make_upload(), 'replace': '1'},
        )
        self.assertEqual(response.status_code, 200)
        self.product.refresh_from_db()
        self.assertTrue(self.product.image)
        self.assertFalse(self.product.image_url)

    def test_apply_treats_image_url_as_existing_image(self):
        Product.objects.filter(pk=self.product.pk).update(image_url='http://old/x.jpg')
        response = self.client.post(self.apply_url, {'product_id': self.product.id, 'image': make_upload()})
        self.assertEqual(response.status_code, 409)

    def test_apply_rejects_huge_product_id(self):
        response = self.client.post(self.apply_url, {'product_id': 10 ** 30, 'image': make_upload()})
        self.assertEqual(response.status_code, 400)

    def test_apply_unknown_product_is_404(self):
        response = self.client.post(self.apply_url, {'product_id': 99999, 'image': make_upload()})
        self.assertEqual(response.status_code, 404)

    def test_apply_rejects_non_image(self):
        bad = SimpleUploadedFile('a.jpg', b'garbage', content_type='image/jpeg')
        response = self.client.post(self.apply_url, {'product_id': self.product.id, 'image': bad})
        self.assertEqual(response.status_code, 400)
