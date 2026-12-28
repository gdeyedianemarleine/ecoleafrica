"""Un reçu annulé n'a plus de PDF : les pages l'indiquent au lieu d'un lien mort."""
from django import template

from django_school_management.financial_documents.models import DOC_TYPE_RECEIPT, IssuedFinancialDocument
from ..workspace import workspace

register = template.Library()


@register.simple_tag(takes_context=True)
def cancelled_receipts(context):
    school = workspace(context['request']).school
    rows = list(IssuedFinancialDocument.objects.filter(
        institute=school, doc_type=DOC_TYPE_RECEIPT,
    ).exclude(status=IssuedFinancialDocument.STATUS_ISSUED).values_list('payment_allocation', 'tuition_payment'))
    return {'allocation': {row[0] for row in rows}, 'direct': {row[1] for row in rows}}
