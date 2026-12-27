"""Formats communs aux bulletins, aux modèles et aux impressions en lot."""

from django.core.exceptions import BadRequest

from .models import DOC_TYPE_PAYSLIP, FinancialDocumentTemplate


PAYSLIP_FORMATS = (
    ('A4_PORTRAIT', 'A4 portrait'),
    ('A4_LANDSCAPE', 'A4 paysage'),
    ('A5_LANDSCAPE', 'A5 paysage'),
    ('A5_PORTRAIT', 'A5 portrait'),
    ('A4_ECO', 'A4 économique noir et blanc'),
)


def default_format(institute, template=None):
    if template is None:
        template = FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_PAYSLIP, persist=False)
    return template.paper_format if template.paper_format in dict(PAYSLIP_FORMATS) else 'A4_PORTRAIT'


def payslip_format(request, institute, template=None):
    params = request.POST if request.method == 'POST' else request.GET
    code = params.get('paper_format') or params.get('format') or request.GET.get('format')
    if not code:
        return default_format(institute, template)
    if code not in dict(PAYSLIP_FORMATS):
        raise BadRequest('Format de bulletin non pris en charge.')
    return code


def format_choices(institute, template=None):
    return {
        'payslip_formats': PAYSLIP_FORMATS,
        'default_payslip_format': default_format(institute, template),
    }
