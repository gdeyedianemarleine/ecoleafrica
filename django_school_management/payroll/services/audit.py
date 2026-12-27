"""Journal des opérations sensibles. Les coordonnées de paiement n’y figurent jamais en clair."""
from datetime import date, datetime
from decimal import Decimal

from django.forms.models import model_to_dict

from django_school_management.financial_documents.services import extract_client_meta
from ..models import PayrollAudit, StaffFile


def _plain(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (str, int, bool, type(None), list, dict)):
        return value
    return str(value)


def snapshot(obj):
    if obj is None or not obj.pk:
        return {}
    data = model_to_dict(obj)
    # Les champs non modifiables comme les coordonnées chiffrées sont signalés sans valeur.
    data.pop('content', None)
    for name in ('bank_account_secret', 'momo_number_secret', 'id_number_secret', 'payload_secret'):
        if hasattr(obj, name):
            data[name.removesuffix('_secret')] = 'renseigné' if getattr(obj, name) else ''
    return {k: _plain(v) for k, v in data.items()}


def log(institute, user, action, obj=None, *, before=None, after=None, reason='', staff=None, request=None):
    before = before or {}
    after = snapshot(obj) if after is None and obj is not None else after or {}
    if before:
        after = {k: v for k, v in after.items() if before.get(k) != v}
        before = {k: before[k] for k in after if k in before}
    if staff is None and obj is not None:
        staff = obj if isinstance(obj, StaffFile) else getattr(obj, 'staff', None)
    return PayrollAudit.objects.create(
        institute=institute, user=user if user and user.is_authenticated else None, action=action[:40],
        target=obj._meta.verbose_name[:60] if obj is not None else '', target_id=obj.pk if obj is not None else None,
        staff=staff, before=before, after=after, reason=reason[:250], ip=extract_client_meta(request)[0],
    )
