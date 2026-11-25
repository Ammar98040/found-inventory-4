"""تحديث عدّادات الأرقام التلقائية (sequences) في PostgreSQL بعد استيراد بيانات بمفاتيح صريحة."""
from django.apps import apps
from django.contrib.auth.models import User
from django.core.management.color import no_style
from django.db import connection


def reset_sequences():
    """يضبط عدّاد كل جدول على أعلى رقم موجود فيه. لا يفعل شيئاً على قواعد بيانات بلا sequences.

    يرجع عدد الجداول التي حُدّث عدّادها.
    """
    models = [*apps.get_app_config('inventory_app').get_models(), User]
    statements = connection.ops.sequence_reset_sql(no_style(), models)
    if not statements:
        return 0
    with connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)
    return len(statements)
