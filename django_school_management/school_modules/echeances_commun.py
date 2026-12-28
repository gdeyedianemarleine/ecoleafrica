"""Outils communs aux obligations de l'école : accès, formulaires et tableau PDF."""
from functools import wraps
from io import BytesIO
from xml.sax.saxutils import escape

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.institute.models import InstituteProfile
from .workspace import workspace


def ecran(allowed):
    """Accès à la page, puis verrou de l'école pour toute écriture."""
    def decorate(view):
        @login_required
        @never_cache
        @require_http_methods(['GET', 'POST'])
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            space = workspace(request)
            if not space.school or not allowed(space):
                raise PermissionDenied
            with transaction.atomic():
                if request.method == 'POST':
                    InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
                return view(request, space, *args, **kwargs)
        return wrapped
    return decorate


def exiger(condition):
    if not condition:
        raise PermissionDenied


def can_delete(space):
    return not space.permissions or space.permissions.can_delete


class FicheForm(forms.ModelForm):
    """Dates au calendrier du navigateur. `passees` : dates qui ne peuvent pas être futures."""
    passees = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field, forms.DateField):
                field.widget = forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})

    def clean(self):
        data = super().clean()
        for name in self.passees:
            if data.get(name) and data[name] > timezone.localdate():
                self.add_error(name, 'Cette date ne peut pas être future.')
        return data


def tableau_pdf(school, title, lines, headers, rows, widths, totals=()):
    """Document A4 : titre, lignes de présentation, tableau paginé, totaux."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    body = ParagraphStyle('corps', fontName='Helvetica', fontSize=9, leading=12)
    cell = ParagraphStyle('case', parent=body, fontSize=8, leading=10)
    head = ParagraphStyle('entete', parent=cell, fontName='Helvetica-Bold')
    big = ParagraphStyle('titre', parent=body, fontName='Helvetica-Bold', fontSize=14, leading=20, spaceBefore=8, spaceAfter=6)

    def text(value, style):
        # Les polices de base du PDF n'ont pas l'espace fine des montants.
        return Paragraph(escape(str(value).replace('\u202f', ' ')), style)

    table = LongTable([[text(h, head) for h in headers], *[[text(v, cell) for v in row] for row in rows]],
                      colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), .4, colors.HexColor('#9aa9bb')), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8eef6')), ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]))

    def foot(canvas, document):
        canvas.setFont('Helvetica', 8)
        canvas.drawRightString(A4[0] - 36, 22, f'Page {document.page}')

    output = BytesIO()
    SimpleDocTemplate(output, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=40, title=title,
                      author=school.name).build(
        [text(school.name, ParagraphStyle('ecole', parent=body, fontName='Helvetica-Bold', fontSize=11)), text(title, big),
         *[text(line, body) for line in lines], Spacer(1, 10), table, Spacer(1, 10), *[text(line, head) for line in totals]],
        onFirstPage=foot, onLaterPages=foot)
    return output.getvalue()
