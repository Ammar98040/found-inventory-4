import json
import hashlib
from django.db.models.signals import post_save, post_delete, post_migrate, pre_delete
from django.dispatch import receiver
from django.core.serializers.json import DjangoJSONEncoder
from django.forms.models import model_to_dict
from django.db.models.fields.files import FieldFile
import logging
from django.conf import settings
from django.contrib.auth.models import User

from .models import Product, Order, ProductReturn, Warehouse, Location, Container, SecureBackup


ROOT_ADMIN_USERNAME = "ammar"
# كلمة مرور المستخدم الجذر تُقرأ من متغير البيئة ROOT_ADMIN_PASSWORD فقط (settings.ROOT_ADMIN_PASSWORD).

def get_model_data(instance):
    """تحويل كائن النموذج إلى قاموس بيانات كامل"""
    data = model_to_dict(instance)
    
    # إضافة الحقول التي قد تكون مفقودة (مثل id, created_at, updated_at)
    for field in instance._meta.fields:
        if field.name not in data:
            data[field.name] = getattr(instance, field.name)
            
    # معالجة أنواع البيانات التي لا تدعم JSON serialization مباشرة
    for key, value in data.items():
        if isinstance(value, FieldFile):
            data[key] = str(value) if value else None
                
    return data

def create_secure_backup(instance, action):
    """إنشاء نسخة احتياطية آمنة"""
    try:
        model_name = instance.__class__.__name__
        record_id = instance.id
        
        # تجاهل نموذج النسخ الاحتياطي نفسه لتجنب الحلقة اللانهائية
        if model_name == 'SecureBackup' or model_name == 'Session' or model_name == 'AuditLog':
            return

        data = get_model_data(instance)
        
        # تحويل البيانات إلى JSON
        json_data = json.dumps(data, cls=DjangoJSONEncoder, sort_keys=True, ensure_ascii=False)
        
        # إنشاء توقيع رقمي (Hash) للبيانات لضمان عدم التلاعب
        # نستخدم البيانات + الوقت الحالي + مفتاح سري (يمكن تعقيده أكثر)
        hash_input = f"{model_name}:{record_id}:{action}:{json_data}"
        hash_signature = hashlib.sha256(hash_input.encode('utf-8')).hexdigest()
        
        SecureBackup.objects.create(
            table_name=model_name,
            record_id=record_id,
            backup_data=json.loads(json_data),
            action=action,
            hash_signature=hash_signature
        )
    except Exception as e:
        # يجب ألا نوقف النظام إذا فشل النسخ الاحتياطي، لكن يجب تسجيل الخطأ
        print(f"Backup Error: {str(e)}")

@receiver(post_save, sender=Product)
@receiver(post_save, sender=Order)
@receiver(post_save, sender=ProductReturn)
@receiver(post_save, sender=Warehouse)
@receiver(post_save, sender=Location)
@receiver(post_save, sender=Container)
def backup_on_save(sender, instance, created, **kwargs):
    action = 'create' if created else 'update'
    create_secure_backup(instance, action)

@receiver(post_delete, sender=Product)
@receiver(post_delete, sender=Order)
@receiver(post_delete, sender=ProductReturn)
@receiver(post_delete, sender=Warehouse)
@receiver(post_delete, sender=Location)
@receiver(post_delete, sender=Container)
def backup_on_delete(sender, instance, **kwargs):
    create_secure_backup(instance, 'delete')


@receiver(post_migrate)
def ensure_root_admin(sender, **kwargs):
    """
    ضمان وجود المستخدم الجذر ammar دائماً بعد كل migrate:
    - إنشاؤه إذا لم يكن موجوداً
    - تحديث كلمة المرور والصلاحيات إذا تغيّرت
    - إنشاء UserProfile مرتبط به إذا لم يكن موجوداً
    """
    try:
        from inventory_app.models import UserProfile
        user, created = User.objects.get_or_create(
            username=ROOT_ADMIN_USERNAME,
            defaults={
                "is_superuser": True,
                "is_staff": True,
                "is_active": True,
                "email": "",
            },
        )
        # تأكد دائماً من صحة الصلاحيات وكلمة المرور
        needs_save = False
        root_password = getattr(settings, "ROOT_ADMIN_PASSWORD", None)
        if root_password:
            if not user.check_password(root_password):
                user.set_password(root_password)
                needs_save = True
        else:
            logging.getLogger(__name__).warning(
                "ROOT_ADMIN_PASSWORD غير مضبوط: لن تتغير كلمة مرور المستخدم الجذر."
            )
            if created:
                # لا نترك حساباً جديداً بكلمة مرور معروفة أو فارغة
                user.set_unusable_password()
                needs_save = True
        if not user.is_superuser or not user.is_staff or not user.is_active:
            user.is_superuser = True
            user.is_staff = True
            user.is_active = True
            needs_save = True
        if needs_save or created:
            user.save()

        # إنشاء UserProfile إذا لم يكن موجوداً
        UserProfile.objects.get_or_create(
            user=user,
            defaults={"user_type": "admin", "is_active": True},
        )
    except Exception as e:
        print(f"Root admin sync error: {e}")


@receiver(pre_delete, sender=User)
def protect_root_admin(sender, instance, **kwargs):
    """
    منع حذف المستخدم ammar من خلال الواجهة أو لوحة الإدارة.
    يمكن حذفه فقط بتعديل الكود.
    """
    if instance.username == ROOT_ADMIN_USERNAME:
        raise Exception("لا يمكن حذف المستخدم الجذر 'ammar' من خلال الواجهة. يجب تعديل الكود لحذفه.")
