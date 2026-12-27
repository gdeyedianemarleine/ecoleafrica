"""Prépare les classeurs de moyennes à partir des identifiants du modèle fourni."""
from contextlib import closing
from zipfile import ZipFile

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from openpyxl import Workbook, load_workbook

from django_school_management.academics.models import Semester, Subject
from django_school_management.result.models import Result

from .desps import token, year_students
from .planning import school_subjects
from .workspace import workspace

ACTU = ('Matricule', 'Nom', 'Série', 'Niveau', 'Composition Française', 'Orthographe',
        'Oral Français', 'Anglais', 'Philosophie', 'Allemand', 'Espagnol', 'Histoire-Géographie',
        'Mathématiques', 'Sciences Physiques', 'SVT', 'E.P.S', 'EDHC', 'Arts Plastiques',
        'Musique', 'TIC', 'Conduite', 'Bonus')
MOY = ('num', 'idmatiere', 'idevaluation', 'idtrimestre', 'niveau', 'classe', 'idee',
       'nom', 'prenoms', 'datenaiss', 'moyenne')


class GradeForm(forms.Form):
    semester = forms.ModelChoiceField(label='Trimestre', queryset=Semester.objects.order_by('number'))
    subject = forms.ModelChoiceField(label='Matière du fichier Moy', queryset=Subject.objects.none(), required=False)
    source = forms.FileField(label='Classeur Actu-Moyenne ou Moy (.xlsx ou .xlsx.xls)')


def read_rows(upload):
    if upload.size > 5 * 1024**2:
        raise ValidationError('Le fichier doit faire au plus 5 Mo.')
    try:
        with ZipFile(upload) as archive:
            if len(archive.filelist) > 300 or sum(p.file_size for p in archive.filelist) > 30 * 1024**2:
                raise ValidationError('Classeur trop volumineux.')
        upload.seek(0)
        with closing(load_workbook(upload, read_only=True, keep_links=False)) as book:
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            rows = []
            for row in sheet.iter_rows():
                if len(rows) > 5000 or len(row) > 30:
                    raise ValidationError('Limite de 5 000 élèves et 30 colonnes.')
                if any(c.data_type in ('f', 'e') for c in row):
                    raise ValidationError('Remplacez les formules et erreurs par des valeurs.')
                if any(c.value is not None for c in row):
                    rows.append([c.value for c in row])
            if len(rows) < 2 or tuple(rows[0]) not in (ACTU, MOY, MOY + ('matricule',)):
                raise ValidationError('Vérifiez les en-têtes et les lignes de la première feuille.')
            return rows
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError('Classeur Excel illisible.') from exc


def prepare(space, rows, semester, subject):
    single = tuple(rows[0]) != ACTU
    if single and not subject:
        raise ValidationError('Sélectionnez la matière correspondant au modèle Moy.')
    if single and len(rows[0]) == len(MOY):
        raise ValidationError('Ajoutez la colonne matricule après moyenne. Le champ idee seul ne permet pas de valider l’identité.')
    headers = MOY if single else ACTU
    by_code = {}
    for pk, code in year_students(space).values_list('pk', 'registration_number'):
        key = (code or '').strip().upper()
        by_code[key] = pk if key not in by_code else None
    grades = Result.objects.filter(student__in=year_students(space), semester=semester).select_related('scale_record', 'subject')
    if single:
        grades = grades.filter(subject=subject)
    values = {}
    positions = {token(name): i for i, name in enumerate(ACTU) if i >= 4}
    for result in grades:
        index = 10 if single else positions.get(token(result.subject.name))
        value = result.scale_record.normalized_20 if hasattr(result, 'scale_record') else result.total_marks
        if index is None or value is None or not 0 <= value <= 20:
            continue
        key = (result.student_id, index)
        if key in values:
            raise ValidationError('Plusieurs matières correspondent à la même colonne.')
        values[key] = float(value)
    seen = set()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Moy' if single else 'Actu-Moyenne'
    sheet.append(headers)
    count = 0
    for line, row in enumerate(rows[1:], 2):
        if len(row) > len(rows[0]):
            raise ValidationError(f'Colonnes supplémentaires à la ligne {line}.')
        row = row + [None] * (len(rows[0]) - len(row))
        code = str(row[11 if single else 0] or '').strip().upper()
        if not code or code in seen or not by_code.get(code):
            raise ValidationError(f'Matricule absent, inconnu ou en double à la ligne {line}.')
        seen.add(code)
        for index in range(10 if single else 4, len(headers)):
            key = (by_code[code], index)
            if key in values:
                row[index] = values[key]
                count += 1
        sheet.append(row[:len(headers)])
    if not count:
        raise ValidationError('Aucune note sur 20 correspondante pour cette période.')
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{sheet.title}.xlsx"'
    workbook.save(response)
    return response


@login_required
@never_cache
def export_grades(request):
    space = workspace(request)
    if not space.desps or not space.can_grade or 'exports_excel' in space.denied or (
        space.permissions and not space.permissions.can_export
    ):
        raise PermissionDenied
    form = GradeForm(request.POST if request.method == 'POST' else None, request.FILES)
    form.fields['subject'].queryset = school_subjects(space.school)
    if form.is_valid():
        data = form.cleaned_data
        try:
            return prepare(space, read_rows(data['source']), data['semester'], data['subject'])
        except ValidationError as exc:
            form.add_error('source', exc)
    return render(request, 'school_modules/grade_exports.html', {'form': form})
