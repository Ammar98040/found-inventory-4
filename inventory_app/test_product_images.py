"""اختبارات رفع صور المنتجات: إدخال رقم الصنف يدوياً مع تحقق فوري ثم حفظ صورة واحدة لكل منتج."""
import io
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from inventory_app.models import Product, StoredFile
from inventory_app.product_images import compress_image, normalize_product_number


def make_image_bytes(size=(2400, 1800), color=(200, 30, 30), fmt='JPEG'):
    buffer = io.BytesIO()
    Image.new('RGB', size, color).save(buffer, format=fmt)
    return buffer.getvalue()


def make_upload(name='a.jpg', **kwargs):
    return SimpleUploadedFile(name, make_image_bytes(**kwargs), content_type='image/jpeg')


class NormalizeProductNumberTest(TestCase):
    def test_converts_eastern_arabic_digits_to_western(self):
        self.assertEqual(normalize_product_number('١٩٧'), '197')

    def test_strips_spaces_and_uppercases_letters(self):
        self.assertEqual(normalize_product_number('  g 9 '), 'G9')

    def test_keeps_inner_dashes(self):
        self.assertEqual(normalize_product_number('rh-1672'), 'RH-1672')

    def test_returns_empty_string_for_none(self):
        self.assertEqual(normalize_product_number(None), '')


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


class ProductNumbersApiTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username='admin', password='pw')
        self.client.login(username='admin', password='pw')
        self.url = reverse('inventory_app:product_images_numbers')

    def test_page_loads(self):
        response = self.client.get(reverse('inventory_app:product_images'))
        self.assertEqual(response.status_code, 200)

    def test_returns_products_keyed_by_normalized_number(self):
        Product.objects.create(product_number='g 9', name='شنطة يد')
        Product.objects.create(product_number='197', name='ظهر')
        products = json.loads(self.client.get(self.url).content)['products']
        self.assertEqual(set(products), {'G9', '197'})
        self.assertEqual(products['G9']['name'], 'شنطة يد')
        self.assertFalse(products['G9']['has_image'])

    def test_flags_products_that_already_have_an_image(self):
        Product.objects.create(product_number='5', name='a', image_url='http://x/y.jpg')
        products = json.loads(self.client.get(self.url).content)['products']
        self.assertTrue(products['5']['has_image'])
        self.assertEqual(products['5']['current_image'], 'http://x/y.jpg')

    def test_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 401)


class ApplyProductImageTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username='admin', password='pw')
        self.client.login(username='admin', password='pw')
        self.product = Product.objects.create(product_number='197', name='ظهر')
        self.apply_url = reverse('inventory_app:product_images_apply')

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

    def test_apply_removes_old_file_after_replacing(self):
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

    def test_apply_requires_login(self):
        self.client.logout()
        response = self.client.post(self.apply_url, {'product_id': self.product.id, 'image': make_upload()})
        self.assertEqual(response.status_code, 401)
