"""Remplit les moyennes dans le classeur AGFNE fourni par l'école, sans changer ses colonnes ni son ordre."""
from collections import defaultdict
from contextlib import closing
from zipfile import ZipFile

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import render
from django.utils.http import content_disposition_header
from django.utils.text import get_valid_filename
from django.views.decorators.cache import never_cache
from openpyxl import load_workbook

from django_school_management.academics.models import Semester, Subject

from .desps import COLUMNS, cell_text, token
from .disciplines import identify
from .planning import school_subjects
from .workspace import workspace

ACTU = ('Matricule', 'Nom', 'Série', 'Niveau', 'Composition Française', 'Orthographe',
        'Oral Français', 'Anglais', 'Philosophie', 'Allemand', 'Espagnol', 'Histoire-Géographie',
        'Mathématiques', 'Sciences Physiques', 'SVT', 'E.P.S', 'EDHC', 'Arts Plastiques',
        'Musique', 'TIC', 'Conduite', 'Bonus')
MOY = ('num', 'idmatiere', 'idevaluation', 'idtrimestre', 'niveau', 'classe', 'idee',
       'nom', 'prenoms', 'datenaiss', 'moyenne')
# Intitulés Actu-Moyenne et rubriques équivalentes de la liste des matières de l'application.
SAME = {'orthographe': 'Orthographe/Grammaire', 'oralfrancais': 'Expression Orale', 'tic': 'Informatique'}
GENERAL = {'moyennegenerale', 'moyennetrimestrielle', 'moygenerale', 'moytrimestrielle'}
CONDUCT = 'Conduite'
MAX_ROWS, MAX_COLUMNS, MANY = 5000, 60, 1000


def rubric(label):
    """Nom commun d'une matière, pour rapprocher un en-tête du fichier d'une matière de l'école."""
    entry = identify(SAME.get(token(label), label))
    return entry.name if entry else token(label)


class GradeForm(forms.Form):
    semester = forms.ModelChoiceField(label='Trimestre', queryset=Semester.objects.filter(number__in=(1, 2, 3)).order_by('number'))
    level = forms.ChoiceField(label='Niveau', required=False,
                              help_text='Recommandé au-delà de 1 000 élèves : préparez un niveau à la fois.')
    subject = forms.ModelChoiceField(label='Matière, seulement pour un fichier Moy', queryset=Subject.objects.none(),
                                     required=False, empty_label='Aucune')
    source = forms.FileField(label='Fichier exporté d’AGFNE (.xlsx ou .xlsx.xls, 5 Mo maximum)')

    def __init__(self, *args, subjects, levels, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['subject'].queryset = subjects
        self.fields['level'].choices = [('', 'Tous les niveaux du fichier'), *((name, name) for name in levels)]
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'


def open_book(upload):
    """Contrôle la première feuille en lecture seule avant d'ouvrir le classeur à compléter."""
    if upload.size > 5 * 1024**2:
        raise ValidationError('Le fichier doit faire au plus 5 Mo.')
    if upload.read(4) == b'\xd0\xcf\x11\xe0':
        raise ValidationError('Ce fichier est à l’ancien format Excel 97-2003. Ouvrez-le dans Excel puis '
                              'enregistrez-le en « Classeur Excel (.xlsx) ».')
    try:
        upload.seek(0)
        with ZipFile(upload) as archive:
            if len(archive.filelist) > 300 or sum(p.file_size for p in archive.filelist) > 30 * 1024**2:
                raise ValidationError('Classeur trop volumineux.')
        upload.seek(0)
        with closing(load_workbook(upload, read_only=True, keep_links=False)) as book:
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            for number, row in enumerate(sheet.iter_rows(), 1):
                if number > MAX_ROWS + 10 or len(row) > MAX_COLUMNS:
                    raise ValidationError('Limite de 5 000 élèves et 60 colonnes.')
                if any(c.data_type in ('f', 'e') for c in row):
                    raise ValidationError(f'Ligne {number} : remplacez les formules et erreurs par des valeurs.')
        upload.seek(0)
        return load_workbook(upload, keep_links=False)
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError('Classeur Excel illisible.') from exc


def header_of(sheet):
    """Ligne d'en-têtes : la première des dix premières lignes qui contient le matricule ou le modèle Moy."""
    for number, row in enumerate(sheet.iter_rows(min_row=1, max_row=min(10, sheet.max_row)), 1):
        labels = [cell_text(cell) for cell in row]
        tokens = [token(label) for label in labels]
        if set(tokens) >= {'idmatiere', 'moyenne'}:
            if 'matricule' not in tokens:
                raise ValidationError('Ajoutez la colonne matricule après moyenne. '
                                      'Le champ idee seul ne permet pas de valider l’identité.')
            return number, labels, tokens.index('matricule'), True
        found = [i for i, key in enumerate(tokens) if key in COLUMNS['MATRICULE']]
        if len(found) > 1:
            raise ValidationError('Plusieurs colonnes contiennent le matricule. Gardez-en une seule.')
        if found:
            return number, labels, found[0], False
    raise ValidationError('Vérifiez les en-têtes : la colonne Matricule est introuvable sur la première feuille.')


def pupils_of(space):
    from .bulletins import pupils
    from .excel_students import level

    students = pupils(space).select_related('extended_profile', 'ac_session', 'admission_student__choosen_department')
    if space.session:
        students = students.filter(Q(ac_session=space.session) | Q(ac_session=None))
    students = list(students.order_by('admission_student__name', 'pk'))
    for student in students:
        student.export_level = level(getattr(getattr(student, 'extended_profile', None), 'niveau_label', ''),
                                     student.admission_student.choosen_department.name)
    return students


def plan_columns(labels, single, subject):
    """Colonnes à remplir : position, intitulé du fichier et source dans l'école."""
    if single:
        if not subject:
            raise ValidationError('Sélectionnez la matière correspondant au modèle Moy.')
        return {[token(label) for label in labels].index('moyenne'): ('subject', subject.pk)}
    skip = {alias for names in COLUMNS.values() for alias in names} | {'serie', 'prenoms', 'bonus'}
    plan = {}
    for index, label in enumerate(labels):
        key = token(label)
        if key in GENERAL:
            plan[index] = ('general', None)
        elif key and key not in skip:
            plan[index] = ('rubric', rubric(label))
    return plan


def value_of(card, source, key):
    if source == 'general':
        return card['average']
    if source == 'subject':
        return next((r.score_20 for r in card['results'] if r.subject_id == key), None)
    found = [r.score_20 for r in card['results'] if rubric(r.subject.name) == key]
    if len(found) > 1:
        raise ValidationError(f'Plusieurs matières de l’école correspondent à la colonne « {key} ».')
    return found[0] if found else card['conduct_score'] if key == CONDUCT else None


def fill(space, book, semester, subject, level=''):
    """Écrit les moyennes dans la première feuille et décrit ce qui a été rapproché ou non."""
    from .bulletins import cards_for

    sheet = book.worksheets[0]
    start, labels, position, single = header_of(sheet)
    plan = plan_columns(labels, single, subject)
    by_code, groups = {}, defaultdict(list)
    for student in pupils_of(space):
        code = (student.registration_number or '').strip().upper()
        if code:
            by_code[code] = student
    names = [i for i, label in enumerate(labels) if token(label) in ('nom', 'prenoms', 'nomprenoms', 'nometprenoms')]
    matched, seen, unmatched, others, total = {}, set(), [], 0, 0
    for number, row in enumerate(sheet.iter_rows(min_row=start + 1), start + 1):
        if all(cell.value is None for cell in row):
            continue
        total += 1
        code = cell_text(row[position]).upper()
        student = by_code.get(code)
        reason = ('Matricule vide' if not code else 'Matricule en double dans le fichier' if code in seen
                  else 'Matricule inconnu dans l’école cette année' if not student else '')
        if reason:
            unmatched.append(dict(line=number, code=code, reason=reason,
                                  name=' '.join(filter(None, (cell_text(row[i]) for i in names)))))
        elif level and student.export_level != level:
            others += 1
        else:
            matched[number] = student
            groups[student.ac_session_id, student.admission_student.choosen_department_id, student.section].append(student)
        seen.add(code)
    # Les moyennes viennent du calcul du bulletin, classe entière : mêmes arrondis et mêmes coefficients.
    cards = {}
    for students in groups.values():
        cards.update((card['student'].pk, card) for card in cards_for(space, students, semester.number))
    written = defaultdict(int)
    without = []
    for number, student in matched.items():
        filled = 0
        for index, (source, key) in plan.items():
            value = value_of(cards[student.pk], source, key)
            if value is not None:
                sheet.cell(number, index + 1).value = float(value)
                written[index] += 1
                filled += 1
        if not filled:
            without.append(student)
    found = {student.pk for student in matched.values()}
    absent = [s for s in by_code.values() if s.pk not in found and (not level or s.export_level == level)]
    if single and [token(label) for label in labels] == [*MOY, 'matricule']:
        # Colonne ajoutée par l'école pour le rapprochement, absente du modèle d'origine.
        sheet.delete_cols(position + 1)
    return dict(total=total, matched=len(matched), others=others, unmatched=unmatched, without=without, absent=absent,
                cells=sum(written.values()), many=total > MANY and not level,
                columns=[(labels[i], written[i]) for i in plan])


def filled_response(book, name):
    from .services import workbook_response

    response = workbook_response(book, 'moyennes')
    # Le nom du fichier d'AGFNE est conservé, y compris l'extension double .xlsx.xls.
    response['Content-Disposition'] = content_disposition_header(True, get_valid_filename(name))
    return response


@login_required
@never_cache
def export_grades(request):
    from .fichiers_echange import tabs

    space = workspace(request)
    if not space.desps or not space.can_grade or not space.can_export:
        raise PermissionDenied
    levels = sorted({student.export_level for student in pupils_of(space)})
    form = GradeForm(request.POST if request.method == 'POST' else None, request.FILES or None,
                     subjects=school_subjects(space.school), levels=levels)
    context = {'form': form, 'tabs': tabs(request, 'moyennes'), 'space': space}
    if form.is_valid():
        data = form.cleaned_data
        try:
            book = open_book(data['source'])
            report = fill(space, book, data['semester'], data['subject'], data['level'])
            # Sans demande explicite, le fichier n'est remis directement que si chaque élève est rapproché.
            action = request.POST.get('action')
            if report['cells'] and (action == 'download' or not action and not report['unmatched']):
                return filled_response(book, data['source'].name)
            context['report'] = report
        except ValidationError as exc:
            form.add_error('source', exc)
    return render(request, 'school_modules/grade_exports.html', context)
