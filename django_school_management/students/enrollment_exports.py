import io
from xml.sax.saxutils import escape

import qrcode

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, FileResponse
from django.shortcuts import get_object_or_404

from .enrollment_views import enrollment_queryset

import openpyxl
from reportlab.lib.pagesizes import A4
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet


def _save_excel(wb, out):
    # Les données de saisie doivent rester du texte dans le classeur.
    ws = wb.active
    for row in ws:
        for cell in row:
            if cell.data_type == 'f':
                cell.data_type = 's'
    wb.save(out)


def _enrollment_display_data(enrollment):
    """Prépare les données d'un dossier pour affichage/export."""
    name = ''
    if enrollment.student:
        name = str(enrollment.student.admission_student)
    elif enrollment.admission_student:
        name = enrollment.admission_student.name
    else:
        name = enrollment.full_name or f"Dossier #{enrollment.pk}"

    return {
        'matricule': enrollment.matricule or '-',
        'nom': name,
        'type': enrollment.get_enrollment_type_display(),
        'statut': enrollment.get_status_display(),
        'niveau': enrollment.get_level_display(),
        'departement': str(enrollment.department) if enrollment.department else '-',
        'annee': str(enrollment.academic_session) if enrollment.academic_session else '-',
        'total_fees': float(enrollment.total_fees) if enrollment.total_fees else 0,
        'paid': enrollment.fees_paid,
        'balance': enrollment.balance,
        'guardians': list(enrollment.guardians.values_list('full_name', 'relation')),
        'fees': [(f.label, float(f.amount)) for f in enrollment.fees.all()],
        'installments': [(i.due_date.isoformat(), float(i.amount), i.is_paid) for i in enrollment.installments.all()],
    }


@login_required
def export_enrollment_excel(request, pk):
    """Export un dossier d'inscription au format Excel (.xlsx)."""
    enrollment = get_object_or_404(enrollment_queryset(request, 'export'), pk=pk)
    data = _enrollment_display_data(enrollment)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"enrollment_{enrollment.pk}"
    ws.append(['Champ', 'Valeur'])
    rows = [
        ('Matricule', data['matricule']),
        ('Nom', data['nom']),
        ('Type d\'inscription', data['type']),
        ('Statut', data['statut']),
        ('Niveau', data['niveau']),
        ('Département', data['departement']),
        ('Année académique', data['annee']),
        ('Total des frais (FCFA)', data['total_fees']),
        ('Total payé (FCFA)', data['paid']),
        ('Solde restant (FCFA)', data['balance']),
    ]
    for k, v in rows:
        ws.append([k, v])

    if data['guardians']:
        ws.append(['', ''])
        ws.append(['Responsables légaux', ''])
        for g in data['guardians']:
            ws.append(list(g))

    if data['fees']:
        ws.append(['', ''])
        ws.append(['Frais scolaires', ''])
        for f in data['fees']:
            ws.append(list(f))

    if data['installments']:
        ws.append(['', ''])
        ws.append(['Échéancier', ''])
        for i in data['installments']:
            ws.append(list(i))

    out = io.BytesIO()
    _save_excel(wb, out)
    out.seek(0)
    response = HttpResponse(
        out.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = (
        f'attachment; filename="enrollment_{enrollment.pk}.xlsx"')
    return response


@login_required
def export_enrollments_list_excel(request):
    """Export la liste des dossiers d'inscription (filtrés par l'utilisateur) au format Excel."""
    qs = enrollment_queryset(request, 'export').select_related(
        'department', 'academic_session', 'student', 'admission_student').order_by('-created')

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Dossiers d\'inscription'
    headers = ['Matricule', 'Nom', 'Type', 'Statut', 'Niveau',
               'Département', 'Année académique', 'Total frais (FCFA)']
    ws.append(headers)
    for e in qs:
        name = ''
        if e.student:
            name = str(e.student.admission_student)
        elif e.admission_student:
            name = e.admission_student.name
        else:
            name = e.full_name or '-'
        ws.append([
            e.matricule or '-', name, e.get_enrollment_type_display(),
            e.get_status_display(), e.get_level_display(),
            str(e.department) if e.department else '-',
            str(e.academic_session) if e.academic_session else '-',
            float(e.total_fees) if e.total_fees else 0,
        ])

    out = io.BytesIO()
    _save_excel(wb, out)
    out.seek(0)
    response = HttpResponse(
        out.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="enrollments.xlsx"'
    return response


@login_required
def enrollment_pdf(request, pk):
    """Génère une fiche d'inscription au format PDF (reportlab)."""
    enrollment = get_object_or_404(enrollment_queryset(request, 'print'), pk=pk)
    data = _enrollment_display_data(enrollment)

    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4)
    styles = getSampleStyleSheet()
    story = []

    story.append(Paragraph(
        f'<b>Fiche d\'inscription - {escape(data["matricule"])}</b>', styles['Title']))
    story.append(Spacer(1, 12))

    rows = [
        ('Type', data['type']),
        ('Statut', data['statut']),
        ('Niveau', data['niveau']),
        ('Département', data['departement']),
        ('Année académique', data['annee']),
        ('Nom', data['nom']),
        ('Total des frais (FCFA)', str(data['total_fees'])),
        ('Total payé (FCFA)', str(data['paid'])),
        ('Solde restant (FCFA)', str(data['balance'])),
    ]
    table = Table(rows)
    table.setStyle(TableStyle([
        ('FONTNAME', (0, 0), (-1, -1), 'Helvetica-Bold'),
        ('BACKGROUND', (0, 0), (-1, 0), '#d9d9d9'),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
    ]))
    story.append(table)

    if data['guardians']:
        story.append(Spacer(1, 12))
        story.append(Paragraph('<b>Responsables légaux</b>', styles['Heading1']))
        for g in data['guardians']:
            story.append(Paragraph(f'- {escape(g[0])} ({escape(g[1])})', styles['Normal']))

    if data['fees']:
        story.append(Spacer(1, 12))
        story.append(Paragraph('<b>Frais scolaires</b>', styles['Heading1']))
        for f in data['fees']:
            story.append(Paragraph(f'- {escape(f[0])} : {f[1]} FCFA', styles['Normal']))

    if data['installments']:
        story.append(Spacer(1, 12))
        story.append(Paragraph('<b>Échéancier</b>', styles['Heading1']))
        for i in data['installments']:
            story.append(Paragraph(
                f'- {i[0]} : {i[1]} FCFA (payé: {"oui" if i[2] else "non"})', styles['Normal']))

    doc.build(story)
    out.seek(0)
    return FileResponse(out, as_attachment=True, filename=f'enrollment_{enrollment.pk}.pdf',
                        content_type='application/pdf')


@login_required
def enrollment_qr_code(request, pk):
    """Génère un QR code (PNG) encodant le matricule de l'inscription."""
    enrollment = get_object_or_404(enrollment_queryset(request, 'print'), pk=pk)

    matricule = enrollment.matricule or f"enrollment_{enrollment.pk}"
    qr = qrcode.QRCode(
        version=2,
        error_correction=qrcode.constants.ERROR_CORRECT_Q,
        box_size=10,
        border=4,
    )
    qr.add_data(matricule)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    out = io.BytesIO()
    img.save(out, format='PNG')
    out.seek(0)
    return FileResponse(out, content_type='image/png')
