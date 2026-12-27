from django import template
from django.utils.safestring import mark_safe
from django.utils.html import format_html

from ..rights import capabilities

register = template.Library()
TONES = {
    'ok': 'good', 'issued': 'good', 'approved': 'good', 'validated': 'good', 'confirmed': 'good', 'active': 'good', 'paid': 'good',
    'ready': 'good', 'sent': 'good', 'settled': 'good', 'filed': 'good', 'closed': 'good', 'controlled': 'good',
    'blocked': 'bad', 'error': 'bad', 'rejected': 'bad', 'failed': 'bad', 'blocking': 'bad',
    'draft': 'wait', 'proposed': 'wait', 'pending': 'wait', 'prepared': 'wait', 'warning': 'wait', 'computing': 'wait',
    'issuing': 'wait', 'suspended': 'wait', 'uncertain': 'wait', 'missing': 'wait', 'authorized': 'info', 'computed': 'info',
}


@register.simple_tag(takes_context=True)
def payroll_caps(context):
    request = context.get('request')
    if not request or not request.user.is_authenticated or request.user.is_superuser:
        return frozenset()
    return capabilities(request)


@register.filter
def fcfa(value):
    if value is None or value == '':
        return '—'
    return f'{int(value):,}'.replace(',', '\u202f')


@register.filter
def cell(value):
    return fcfa(value) if isinstance(value, int) and not isinstance(value, bool) else value


@register.filter
def is_number(value):
    return isinstance(value, int) and not isinstance(value, bool)


@register.simple_tag
def badge(code, label):
    return format_html('<span class="tag {}">{}</span>', TONES.get(code, ''), label)


@register.filter
def meets(caps, wanted):
    """Vrai si l’utilisateur a au moins une des habilitations séparées par des virgules."""
    return bool(set(caps) & set(wanted.split(',')))


@register.simple_tag
def field(bound, css=''):
    """Champ avec libellé visible, aide et erreurs reliées pour les lecteurs d’écran."""
    if not bound:
        return ''
    ids = []
    if bound.help_text:
        ids.append(bound.auto_id + '_aide')
    if bound.errors:
        ids.append(bound.auto_id + '_erreur')
    attrs = {'aria-describedby': ' '.join(ids)} if ids else {}
    if bound.errors:
        attrs['aria-invalid'] = 'true'
    widget = bound.as_widget(attrs=attrs)
    box = getattr(bound.field.widget, 'input_type', '') == 'checkbox'
    star = mark_safe(' <span aria-hidden="true">*</span>') if bound.field.required and not box else ''
    label = format_html('<label for="{}">{}{}</label>', bound.id_for_label, bound.label, star)
    hint = format_html('<small id="{}_aide">{}</small>', bound.auto_id, bound.help_text) if bound.help_text else ''
    wrong = format_html('<strong class="wrong" id="{}_erreur">{}</strong>', bound.auto_id, ' '.join(bound.errors)) if bound.errors else ''
    return format_html('<div class="field {} {}">{}{}{}{}</div>', 'check' if box else '', css,
                       *((widget, label) if box else (label, widget)), hint, wrong)
