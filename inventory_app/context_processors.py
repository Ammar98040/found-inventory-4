"""متغيرات مشتركة لكل القوالب."""
from django.conf import settings


def company(request):
    """بيانات الشركة للفواتير، تأتي من الإعدادات (متغيرات البيئة) وليست مكتوبة في القوالب."""
    return {'company': settings.COMPANY}
