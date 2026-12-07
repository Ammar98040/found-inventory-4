"""رفع صور المنتجات جماعياً وربطها تلقائياً برقم الصنف المكتوب على الصورة.

التدفق:
1. الواجهة ترسل كل صورة إلى ``analyze``: يقرأ Gemini رقم الصنف ويطابقه مع المنتجات.
2. المستخدم يراجع الربط في الواجهة.
3. الواجهة ترسل كل صورة معتمدة إلى ``apply`` لتُحفظ في حقل صورة المنتج (صورة واحدة لكل منتج).
"""
import io
import json
import logging
import re

from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST
from PIL import Image, ImageOps

from .decorators import staff_required
from .models import Product
from .ocr_service import configure_genai, gemini_models

try:
    from django_ratelimit.decorators import ratelimit
except ImportError:  # pragma: no cover - المكتبة موجودة في requirements
    def ratelimit(*args, **kwargs):
        return lambda view: view

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 40_000_000          # يُفحص قبل فك الصورة لمنع استهلاك الذاكرة
ALLOWED_FORMATS = ('JPEG', 'PNG', 'WEBP')
MAX_IMAGE_SIDE = 1400
JPEG_QUALITY = 85
MAX_DB_INT = 2 ** 31
GEMINI_TIMEOUT_SECONDS = 30
ANALYZE_RATE = '500/h'
APPLY_RATE = '300/h'
LOOKUP_RATE = '600/h'
READ_FAILED_MESSAGE = 'تعذرت قراءة الصورة بالذكاء الاصطناعي، حاول لاحقاً'

_DIGIT_TRANSLATION = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')

_READ_PROMPT = """
This image is a product photo with a printed label that reads «رقم الصنف» (item number) followed by the number.
Extract ONLY that item number.
- The number may contain Latin letters (for example G9 or A12) and digits.
- If it uses Eastern Arabic digits (٠١٢٣٤٥٦٧٨٩) convert them to Western digits (0-9).
- Ignore any other text in the image.
Return strictly raw JSON, without markdown: {"number": "<item number or empty string>", "confidence": <0..1>}
If you cannot read an item number, return {"number": "", "confidence": 0}.
"""


def normalize_product_number(raw):
    """يوحّد رقم الصنف: أرقام غربية، بدون مسافات، وأحرف كبيرة."""
    if raw is None:
        return ''
    text = str(raw).translate(_DIGIT_TRANSLATION)
    return re.sub(r'\s+', '', text).strip('#:.-').upper()


def find_product(number):
    """يرجع المنتج المطابق لرقم الصنف (مطابقة تامة أولاً ثم بدون حساسية للحروف)."""
    number = normalize_product_number(number)
    if not number:
        return None
    exact = Product.objects.filter(product_number=number).first()
    if exact is not None:
        return exact
    return Product.objects.filter(product_number__iexact=number).first()


def _flatten_on_white(image):
    """يحوّل لـ RGB؛ الصور الشفافة تُدمج على خلفية بيضاء بدل أن تصبح سوداء."""
    if image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info):
        rgba = image.convert('RGBA')
        background = Image.new('RGB', rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel('A'))
        return background
    return image.convert('RGB')


def compress_image(data, max_side=MAX_IMAGE_SIDE, quality=JPEG_QUALITY):
    """يتحقق أن البيانات صورة سليمة ويصغّرها ويحوّلها JPEG. يرفع ValueError إن لم تكن صورة."""
    try:
        with Image.open(io.BytesIO(data)) as source:
            # الفحوصات التالية تعتمد على ترويسة الملف فقط، قبل فك البيكسلات
            if source.format not in ALLOWED_FORMATS:
                raise ValueError('صيغة الصورة غير مدعومة (JPG أو PNG أو WebP)')
            if getattr(source, 'n_frames', 1) != 1:
                raise ValueError('الصور المتحركة غير مدعومة')
            if source.width * source.height > MAX_PIXELS:
                raise ValueError('أبعاد الصورة كبيرة جداً')
            if source.format == 'JPEG':
                source.draft('RGB', (max_side * 2, max_side * 2))  # فك مصغّر أسرع وأخف ذاكرة
            image = _flatten_on_white(ImageOps.exif_transpose(source))
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError('الملف ليس صورة صالحة') from exc
    image.thumbnail((max_side, max_side))
    output = io.BytesIO()
    image.save(output, format='JPEG', quality=quality, optimize=True)
    return output.getvalue()


def _parse_reading(text):
    cleaned = text.strip()
    cleaned = re.sub(r'^```(?:json)?|```$', '', cleaned).strip()
    payload = json.loads(cleaned)
    number = normalize_product_number(payload.get('number'))
    try:
        confidence = float(payload.get('confidence', 0))
    except (TypeError, ValueError):
        confidence = 0.0
    return number, max(0.0, min(1.0, confidence))


def read_item_number(image_bytes, mime_type='image/jpeg'):
    """يقرأ رقم الصنف من الصورة عبر Gemini. يرجع (الرقم، الثقة) ويرفع RuntimeError عند الفشل."""
    import google.generativeai as genai

    if not configure_genai():
        raise RuntimeError('GEMINI_API_KEY is not configured')
    last_error = None
    for model_name in gemini_models():
        try:
            model = genai.GenerativeModel(model_name)
            response = model.generate_content(
                [{'mime_type': mime_type, 'data': image_bytes}, _READ_PROMPT],
                request_options={'timeout': GEMINI_TIMEOUT_SECONDS},
            )
            text = response.text
        except Exception as exc:  # خطأ API أو نموذج غير متاح: نجرب النموذج التالي
            logger.warning('Model %s failed reading item number: %s', model_name, exc)
            last_error = exc
            continue
        try:
            return _parse_reading(text)
        except (ValueError, AttributeError, TypeError) as exc:
            # رد غير مفهوم: إعادة المحاولة بنموذج آخر لن تفيد وتضاعف التكلفة
            raise RuntimeError(f'unparseable model response: {exc}') from exc
    raise RuntimeError(f'all Gemini models failed: {last_error}')


def _has_image(product):
    return bool(product.image or product.image_url)


def _product_payload(product):
    if product.image:
        current = product.image.url
    else:
        current = product.image_url or ''
    return {
        'id': product.id,
        'product_number': product.product_number,
        'name': product.name,
        'has_image': _has_image(product),
        'current_image': current,
    }


def _read_upload(request):
    """يرجع (بايتات صورة مضغوطة، None) أو (None, JsonResponse خطأ)."""
    upload = request.FILES.get('image')
    if upload is None:
        return None, JsonResponse({'error': 'لم يتم إرسال صورة'}, status=400)
    if upload.size > MAX_UPLOAD_BYTES:
        return None, JsonResponse({'error': 'حجم الصورة أكبر من 12 ميجابايت'}, status=400)
    try:
        return compress_image(upload.read()), None
    except ValueError as exc:
        return None, JsonResponse({'error': str(exc)}, status=400)


@login_required
@staff_required
def product_images_page(request):
    return render(request, 'inventory_app/product_images.html')


@require_POST
@staff_required
@ratelimit(key='user', rate=ANALYZE_RATE, method='POST', block=True)
def analyze_product_image(request):
    """يقرأ رقم الصنف من صورة ويطابقه مع منتج. لا يحفظ شيئاً."""
    data, error = _read_upload(request)
    if error is not None:
        return error
    try:
        number, confidence = read_item_number(data)
    except RuntimeError:
        logger.exception('Reading item number failed (user=%s)', request.user.pk)
        return JsonResponse({'error': READ_FAILED_MESSAGE}, status=502)
    number = normalize_product_number(number)
    product = find_product(number)
    return JsonResponse({
        'number': number,
        'confidence': confidence,
        'product': _product_payload(product) if product else None,
    })


@staff_required
@ratelimit(key='user', rate=LOOKUP_RATE, method='GET', block=True)
def lookup_product(request):
    """بحث يدوي عن منتج برقم الصنف (للصور التي لم تُقرأ أو لم تُطابَق)."""
    product = find_product(request.GET.get('number', ''))
    return JsonResponse({'product': _product_payload(product) if product else None})


def _safe_file_stem(product_number):
    return re.sub(r'[^A-Za-z0-9_-]', '_', product_number) or 'product'


@require_POST
@staff_required
@ratelimit(key='user', rate=APPLY_RATE, method='POST', block=True)
def apply_product_image(request):
    """يحفظ صورة واحدة لمنتج. لا يستبدل صورة موجودة إلا مع replace=1."""
    try:
        product_id = int(request.POST.get('product_id', ''))
    except ValueError:
        product_id = 0
    if not 0 < product_id < MAX_DB_INT:
        return JsonResponse({'error': 'معرّف المنتج غير صالح'}, status=400)
    replace = request.POST.get('replace') == '1'

    data, error = _read_upload(request)
    if error is not None:
        return error

    with transaction.atomic():
        product = Product.objects.select_for_update().filter(pk=product_id).first()
        if product is None:
            return JsonResponse({'error': 'المنتج غير موجود'}, status=404)
        if _has_image(product) and not replace:
            return JsonResponse({'error': 'للمنتج صورة موجودة'}, status=409)
        old_name = product.image.name if product.image else None
        old_storage = product.image.storage
        # نحفظ الجديد أولاً؛ الملف القديم يُحذف فقط بعد نجاح الحفظ (commit)
        product.image.save(f'{_safe_file_stem(product.product_number)}.jpg', ContentFile(data), save=False)
        product.image_url = None
        product.save(update_fields=['image', 'image_url', 'updated_at'])
        if old_name:
            transaction.on_commit(lambda: old_storage.delete(old_name))
    logger.info('Product image applied: user=%s product=%s replace=%s', request.user.pk, product.pk, replace)
    return JsonResponse({'success': True, 'product': _product_payload(product)})
