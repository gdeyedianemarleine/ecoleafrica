"""Fichiers d'échange : modèles, exports et imports au format décrit par le guide École Média (étape 5)."""
import csv
import hashlib
import io
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from zipfile import ZipFile

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from openpyxl import Workbook, load_workbook

from django_school_management.academics.models import Semester
from django_school_management.payroll.models import StaffFile
from django_school_management.payroll.rights import capabilities

from . import fichiers_import as imports
from .desps import cell_text, token, year_students
from .models import EvaluationMark, ExchangeSettings, SchoolModuleSettings
from .planning import school_subjects
from .services import csv_response, decode_text, fill_sheet, workbook_response
from .services_reinscription import normalize_level_and_serie
from .workspace import workspace

# Guide utilisateur École Média, étape 5 : 16 colonnes pour les élèves (p. 18), 11 pour le personnel (p. 15 et 17).
PUPILS = ('Matricule', 'Nom élève', 'Prénom élève', 'Sexe', 'Niveau', 'Serie', 'CodeEtablissement',
          'Nom de l’Etablissement', 'Code de la drenet', 'Jour Date de naissance', 'Mois Date de naissance',
          'Année Date de naissance', 'Localité', 'Contact', 'Nom complet Père', 'Nom complet Mère')
POST = ('Prof de lycée ou collège', 'Sexe', 'Lieu de Naissance', 'Date de naissance', 'Date d’arrivée au poste',
        'Date d’embauche', 'Contact téléphonique')
TEACHERS = ('Matricule', 'Nom', 'Prénoms', 'Discipline spécialité', *POST)
OFFICERS = ('Matricule', 'Nom Administratif', 'Prénoms Administratif', 'Code de la fonction', *POST)
KINDS = {'eleves': 'Élèves', 'enseignants': 'Enseignants', 'administratifs': 'Personnel administratif', 'notes': 'Notes'}
COLUMNS = {'eleves': PUPILS, 'enseignants': TEACHERS, 'administratifs': OFFICERS}
MAX_ROWS, MAX_COLUMNS, MAX_SIZE = 500, 60, 2 * 1024**2
SALT = 'school.exchange-files.v1'


def allowed(space, request, kind):
    """Les fichiers suivent les droits des pages qui gèrent déjà ces informations."""
    if kind == 'eleves':
        return bool(space.enrollment)
    if kind == 'notes':
        return bool(space.can_grade)
    if 'staff' not in capabilities(request):
        return False
    return kind == 'administratifs' or (space.management and 'profs' not in space.denied)


def can_import(space, kind):
    return space.can_edit if kind == 'notes' else space.can_create and (kind == 'eleves' or space.can_edit)


def tabs(request, current):
    space = workspace(request)
    address = reverse('school_modules:fichiers_echange')
    items = [dict(label=label, url=f'{address}?onglet={kind}', active=kind == current)
             for kind, label in KINDS.items() if allowed(space, request, kind)]
    if space.can_grade and space.can_export:
        items.append(dict(label='Moyennes AGFNE', url=reverse('school_modules:export_grades'),
                          active=current == 'moyennes'))
    return items


# ---------------------------------------------------------------- Lecture

def separator(line):
    return max(';,\t', key=lambda mark: len(next(csv.reader([line], delimiter=mark), [])))


def text_rows(raw):
    if raw.startswith(b'PK') or b'\0' in raw and not raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        raise ValidationError('Ce fichier n’est pas un CSV. S’il vient d’Excel, choisissez l’extension .xlsx.')
    text = decode_text(raw)
    first = next((line for line in text.splitlines() if line.strip()), '')
    return csv.reader(io.StringIO(text, newline=''), delimiter=separator(first), strict=True)


def sheet_rows(upload):
    with ZipFile(upload) as archive:
        parts = archive.infolist()
        if len(parts) > 300 or sum(part.file_size for part in parts) > 20 * 1024**2:
            raise ValidationError('Classeur trop volumineux après décompression.')
    upload.seek(0)
    with closing(load_workbook(upload, read_only=True, keep_links=False)) as book:
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        for number, row in enumerate(sheet.iter_rows(), 1):
            if any(cell.data_type in ('f', 'e') for cell in row):
                raise ValidationError(f'Ligne {number} : remplacez les formules et les erreurs par des valeurs.')
            yield [cell.value.strftime('%d/%m/%Y') if isinstance(cell.value, (date, datetime)) else cell_text(cell)
                   for cell in row]


def read_table(upload):
    """Lignes non vides, avec leur numéro dans le fichier. Toutes les valeurs restent du texte."""
    if not upload:
        raise ValidationError('Choisissez un fichier CSV ou Excel (.xlsx).')
    if not 0 < upload.size <= MAX_SIZE:
        raise ValidationError('Le fichier doit être non vide et faire au plus 2 Mo.')
    suffix = Path(upload.name).suffix.lower()
    if suffix not in ('.csv', '.txt', '.xlsx'):
        raise ValidationError('Format accepté : CSV ou Excel (.xlsx).')
    upload.seek(0)
    table = []
    try:
        for number, cells in enumerate(sheet_rows(upload) if suffix == '.xlsx' else text_rows(upload.read()), 1):
            if number > MAX_ROWS * 10:
                # Un petit classeur peut annoncer des milliards de lignes vides.
                raise ValidationError('Trop de lignes vides. Copiez vos données dans un nouveau fichier.')
            cells = [cell.strip() for cell in cells]
            if not any(cells):
                continue
            while cells and not cells[-1]:
                cells.pop()
            if len(cells) > MAX_COLUMNS:
                raise ValidationError(f'Ligne {number} : plus de {MAX_COLUMNS} colonnes.')
            if len(table) > MAX_ROWS + 10:
                raise ValidationError(f'Limitez le fichier à {MAX_ROWS} lignes. Pour les élèves, faites un fichier par niveau.')
            # L'apostrophe ajoutée à l'export pour neutraliser une formule ne fait pas partie de la valeur.
            table.append((number, [cell[1:] if cell[:1] == "'" and cell[1:2] in ('=', '+', '-', '@') else cell
                                   for cell in cells]))
    except ValidationError:
        raise
    except Exception as exc:
        # Conteneur abîmé, XML invalide, guillemet non fermé ou encodage inconnu.
        raise ValidationError('Fichier illisible. Enregistrez-le à nouveau en .xlsx ou en CSV UTF-8.') from exc
    if not table:
        raise ValidationError('Le fichier est vide.')
    return table


def body_of(table, columns):
    """Vérifie le nombre et l'ordre des colonnes du guide, puis retire la ligne d'en-têtes."""
    number, header = table[0]
    keys = [token(label) for label in columns]
    if token(header[0]) != 'matricule':
        raise ValidationError(f'Ligne {number} : la première ligne doit contenir les en-têtes, à commencer par « Matricule ».')
    if len(header) != len(columns):
        raise ValidationError(f'Le fichier doit contenir {len(columns)} colonnes, {len(header)} trouvée(s).')
    for index, label in enumerate(header):
        # Un intitulé différent est toléré. Une colonne reconnue à une autre place annonce un décalage.
        if token(label) in keys and keys[index] != token(label):
            raise ValidationError(f'Colonne {index + 1} : « {label[:40]} » trouvé, « {columns[index]} » attendu. '
                                  'Gardez l’ordre du modèle.')
    body = []
    for number, cells in table[1:]:
        if len(cells) > len(columns):
            raise ValidationError(f'Ligne {number} : {len(cells)} colonnes, {len(columns)} attendues. Vérifiez le séparateur.')
        body.append((number, cells + [''] * (len(columns) - len(cells))))
    if not body:
        raise ValidationError('Le fichier ne contient aucune ligne à importer.')
    if len(body) > MAX_ROWS:
        raise ValidationError(f'Limitez le fichier à {MAX_ROWS} lignes. Pour les élèves, faites un fichier par niveau.')
    return body


# ---------------------------------------------------------------- Exports

def known(value):
    return '' if (value or '').casefold() == 'non renseigné' else value or ''


def pupil_rows(space, level):
    from .excel_students import level as level_label

    code, drenet = space.policy.official_code, ExchangeSettings.for_school(space.school).drenet_code
    for student in year_students(space).select_related('extended_profile').order_by('admission_student__name', 'pk'):
        person, profile = student.admission_student, getattr(student, 'extended_profile', None)
        label = level_label(getattr(profile, 'niveau_label', ''), person.choosen_department.name)
        if level and label != level:
            continue
        name, series = normalize_level_and_serie(label)
        surname, _, given = person.name.strip().partition(' ')
        born = person.date_of_birth
        yield [student.registration_number or '', surname, given.strip(), person.gender or '',
               'Tle' if name == 'Terminale' else name, series, code, space.school.name, drenet,
               *((born.day, born.month, born.year) if born else ('', '', '')),
               getattr(profile, 'lieu_naissance', ''), student.guardian_mobile or person.guardian_mobile_number or '',
               known(person.fathers_name), known(person.mothers_name)]


def staff_rows(space, teaching):
    codes = {value: key for key, value in imports.FUNCTION_CODES.items()}
    files = StaffFile.objects.filter(institute=space.school).exclude(status='left').select_related('post')
    linked = {file.teacher_id: file for file in files if file.teacher_id}

    def line(matricule, surname, given, role, file, born=None, phone=''):
        post = getattr(file, 'post', None) if file else None
        return [matricule, surname, given, role, post.cycle if post else '', file.sex if file else '',
                file.birth_place if file else '', (file.birth_date if file else None) or born,
                post.arrived_on if post else None, file.hire_date if file else None, (file.phone if file else '') or phone]

    if not teaching:
        for file in files.exclude(function='enseignant'):
            role = 'fondateur' if file.job_title.casefold() == 'fondateur' else codes.get(
                file.function, file.get_function_display())
            yield line(file.matricule, file.last_name, file.first_names, role, file)
        return
    left = set(StaffFile.objects.filter(institute=space.school, status='left').values_list('teacher_id', flat=True))
    for teacher in space.teachers.order_by('name', 'pk'):
        if teacher.pk in left:
            continue
        file = linked.get(teacher.pk)
        if file and file.first_names:
            surname, given = file.last_name, file.first_names
        else:
            surname, _, given = teacher.name.strip().partition(' ')
        yield line(teacher.employee_id, surname, given, file.subject if file else '', file,
                   teacher.date_of_birth, teacher.mobile or '')


def mark_rows(students, semester, subject, filled):
    """Trois colonnes d'identité puis une colonne par évaluation, décrite par les lignes placées sous l'en-tête."""
    marks = {}
    if filled:
        for mark in EvaluationMark.objects.filter(
                result__student__in=students, result__semester=semester, result__subject=subject,
                evaluated_on__isnull=False).select_related('result'):
            marks.setdefault((mark.evaluated_on, mark.scale), {})[mark.result.student_id] = mark.score
    known_marks = sorted(marks)
    blank = [(None, 20, 1), (None, 20, 1), (None, 20, 2), (None, 20, 2)]
    columns = [(day, scale, 2 if scale == 40 else 1) for day, scale in known_marks] + blank
    headers = ['Matricule', 'Nom', 'Prénoms', *(f'Note {n}' for n in range(1, len(columns) + 1))]
    rows = [['Matière', '', '', subject.name], ['Coefficient', '', '', *(c for _, _, c in columns)],
            ['Barème', '', '', *(s for _, s, _ in columns)], ['Date', '', '', *(d for d, _, _ in columns)]]
    for student in students:
        surname, _, given = student.admission_student.name.strip().partition(' ')
        rows.append([student.registration_number or student.temporary_id or '', surname, given.strip(),
                     *(marks[key].get(student.pk) for key in known_marks)])
    return headers, rows


HELP = {
    'eleves': [('Colonnes', 'Gardez les 16 colonnes dans cet ordre. Une ligne par élève.'),
               ('Sexe', 'M ou F'), ('Niveau', 'Exemples : 6ème, 2nde, Tle. La classe se choisit au moment de l’import.'),
               ('Serie', 'A, C, D… pour le second cycle, vide pour le premier cycle.'),
               ('Naissance', 'Jour, mois et année dans trois colonnes, en chiffres.'),
               ('Contact', 'Dix chiffres, zéro initial compris.')],
    'enseignants': [('Discipline spécialité', 'Nom de la matière ou son code, par exemple MATHS, EDHC ou EPS.')],
    'administratifs': [('Code de la fonction', 'Codes donnés par le guide École Média : de, compta, edu, cais, fondateur. '
                        'Pour une autre fonction, écrivez son nom : ' + ', '.join(
                            label for value, label in StaffFile.FUNCTIONS if value != 'enseignant'))],
    'notes': [('Coefficient', '1 pour une interrogation, 2 pour un devoir.'),
              ('Barème', '10 ou 20 pour une interrogation, 20 ou 40 pour un devoir.'),
              ('Date', 'jj/mm/aaaa, obligatoire pour chaque colonne contenant des notes.'),
              ('Case vide', 'Aucune note. Une case vide n’efface pas une note déjà enregistrée.')],
}
STAFF_HELP = [('Colonnes', 'Gardez les 11 colonnes dans cet ordre. Une ligne par personne.'),
              ('Prof de lycée ou collège', 'L ou C'), ('Sexe', 'M ou F'), ('Dates', 'jj/mm/aaaa'),
              ('Contact téléphonique', 'Dix chiffres, zéro initial compris.')]


def deliver(kind, name, headers, rows, extension):
    if extension == 'csv':
        return csv_response(name, headers, rows)
    book = Workbook()
    book.active.title = KINDS[kind]
    fill_sheet(book.active, headers, rows)
    if kind == 'notes':
        book.active.auto_filter.ref = None
        book.active.freeze_panes = 'D6'
    # L'import lit la première feuille : les consignes restent à part.
    help_rows = HELP[kind] if kind in ('eleves', 'notes') else STAFF_HELP + HELP[kind]
    fill_sheet(book.create_sheet('Consignes'), ['Rubrique', 'Règle'], help_rows)
    return workbook_response(book, name)


# ---------------------------------------------------------------- Page

class SettingsForm(forms.ModelForm):
    class Meta:
        model = ExchangeSettings
        fields = ('drenet_code',)


class WeightForm(forms.ModelForm):
    class Meta:
        model = ExchangeSettings
        fields = ('homework_weight',)


def course(space, params):
    """Classe existante, trimestre et matière d'un fichier de notes. Une seule possibilité est présélectionnée."""
    from .excel_students import choices

    from .classes_ecole import classes_primaires

    selected, context = choices(space, {})
    primary = {str(pk) for pk in classes_primaires(space.school)}
    context['classes'] = [(key, label) for key, label in context['classes'] if key.split(':')[0] not in primary]
    terms = [(str(t.pk), f'Trimestre {t.number}') for t in Semester.objects.filter(number__in=(1, 2, 3)).order_by('number')]
    data = {}
    for key, options in (('classe', context['classes']), ('trimestre', terms), ('matiere', context['subjects'])):
        value = params.get(key, '')
        if value and value not in dict(options):
            raise Http404
        data[key] = value or (options[0][0] if len(options) == 1 else '')
    fields = dict(classes=context['classes'], terms=terms, subjects=context['subjects'], **data)
    if not all(data.values()):
        return fields, None
    department, section = data['classe'].split(':', 1)
    students = list(selected.filter(admission_student__choosen_department_id=department, section=section)
                    .select_related('admission_student').order_by('admission_student__name', 'pk'))
    return fields, (students, Semester.objects.get(pk=data['trimestre']),
                    school_subjects(space.school).get(pk=data['matiere']))


def analyse(space, kind, upload, target):
    """Relit le fichier et contrôle chaque ligne, à l'aperçu comme à la confirmation."""
    from .classes_ecole import ChoixClasse

    table = read_table(upload)
    if kind == 'notes':
        if not target:
            raise ValidationError('Choisissez la classe, le trimestre et la matière du fichier.')
        if SchoolModuleSettings.for_school(space.school).saisie_mode == 'moyennes':
            raise ValidationError('Votre école saisit directement les moyennes. La direction peut autoriser les notes '
                                  'd’évaluations dans « Paramétrage ».')
        if token(table[0][1][0]) != 'matricule':
            raise ValidationError('La première ligne doit contenir les en-têtes du modèle, à commencer par « Matricule ».')
        return imports.check_marks(space, table[1:], *target), []
    body = body_of(table, COLUMNS[kind])
    if kind == 'eleves':
        if not space.session:
            raise ValidationError('Configurez l’année scolaire avant d’importer des élèves.')
        choix = ChoixClasse(space.school, space.session)
        rows = imports.check_pupils(space, body, choix.niveaux)
        return rows, imports.class_choices(rows, choix)
    return imports.check_staff(space, body, kind == 'enseignants'), []


def store(request, space, kind, rows, choices, target):
    from .classes_ecole import ChoixClasse

    if kind == 'eleves':
        count = imports.save_pupils(space, request.user, rows, choices, request.POST, request.POST.get('statut'),
                                    ChoixClasse(space.school, space.session))
        return f'{count} élève(s) inscrit(s).'
    if kind == 'notes':
        from .views_academic import _check_deadline
        if not _check_deadline(space, target[1]):
            raise ValidationError('La saisie de ce trimestre est verrouillée ou la date limite est dépassée.')
        return f'{imports.save_marks(space, request.user, rows, *target[1:])} note(s) enregistrée(s), moyennes actualisées.'
    count = imports.save_staff(space, request.user, rows, kind == 'enseignants', request)
    return f'{count} fiche(s) du personnel enregistrée(s) ou complétée(s).'


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def fichiers_echange(request):
    space = workspace(request)
    if not space.school or not space.desps:
        raise PermissionDenied
    data = request.POST if request.method == 'POST' else request.GET
    kinds = [kind for kind in KINDS if allowed(space, request, kind)]
    kind = data.get('onglet') or next(iter(kinds), '')
    if kind and kind not in KINDS:
        raise Http404
    if kind and kind not in kinds:
        raise PermissionDenied
    settings = ExchangeSettings.for_school(space.school)
    ctx = dict(space=space, kind=kind, title=KINDS.get(kind, ''), tabs=tabs(request, kind), settings=settings,
               can_import=bool(kind) and can_import(space, kind), columns=COLUMNS.get(kind, ()), max_rows=MAX_ROWS,
               official_code=space.policy.official_code, codes=[*imports.FUNCTION_CODES, imports.FOUNDER])
    if not kind:
        return render(request, 'school_modules/fichiers_echange.html', ctx)
    target = None
    if kind == 'notes':
        fields, target = course(space, data)
        ctx.update(fields, weight_form=WeightForm(instance=settings))
    elif kind == 'eleves':
        from .excel_students import choices as school_choices
        ctx.update(levels=school_choices(space, {})[1]['levels'], settings_form=SettingsForm(instance=settings))

    if request.method == 'GET' and 'fichier' in data:
        return export(space, kind, data, target, ctx)
    if request.method == 'POST':
        action = data.get('action')
        if action == 'settings' and kind in ('eleves', 'notes'):
            if not space.management or not space.can_edit:
                raise PermissionDenied
            form = (SettingsForm if kind == 'eleves' else WeightForm)(data, instance=settings)
            if form.is_valid():
                form.save()
                messages.success(request, 'Réglage enregistré.')
            else:
                messages.error(request, 'Réglage invalide.')
            return redirect(f"{reverse('school_modules:fichiers_echange')}?onglet={kind}")
        if action not in ('preview', 'confirm') or not ctx['can_import']:
            raise PermissionDenied
        try:
            done = handle(request, space, kind, action, target, ctx)
            if done:
                messages.success(request, done)
                return redirect(f"{reverse('school_modules:fichiers_echange')}?onglet={kind}")
        except signing.BadSignature:
            ctx['problems'] = ['L’aperçu a expiré ou le fichier a changé. Vérifiez-le à nouveau.']
        except IntegrityError:
            ctx['problems'] = ['Un même matricule vient d’être enregistré ailleurs. Rien n’a été importé, vérifiez à nouveau.']
        except ValidationError as error:
            ctx['problems'] = error.messages
    return render(request, 'school_modules/fichiers_echange.html', ctx)


def handle(request, space, kind, action, target, ctx):
    upload = request.FILES.get('file')
    if not upload or upload.size > MAX_SIZE:
        raise ValidationError('Choisissez un fichier CSV ou Excel (.xlsx) de 2 Mo maximum.')
    key = [request.user.pk, space.school.pk, space.session.pk if space.session else None, kind,
           *(ctx.get(name, '') for name in ('classe', 'trimestre', 'matiere')),
           hashlib.sha256(upload.read()).hexdigest()]
    if action == 'confirm':
        if signing.loads(request.POST.get('ticket', ''), salt=SALT, max_age=900) != key:
            raise signing.BadSignature
    with transaction.atomic():
        if action == 'confirm':
            imports.lock_school(space)
        rows, choices = analyse(space, kind, upload, target)
        good = [row for row in rows if not row.errors and (kind != 'notes' or row.data['marks'])]
        if action == 'confirm':
            # Une ligne devenue invalide depuis l'aperçu change le nombre annoncé : on redemande une vérification.
            if not good or request.POST.get('count') != str(len(good)):
                raise signing.BadSignature
            return store(request, space, kind, good, choices, target)
    ctx.update(rows=rows, choices=choices, good=len(good), wrong=sum(bool(row.errors) for row in rows),
               ticket=signing.dumps(key, salt=SALT) if good else '')


def export(space, kind, data, target, ctx):
    if not space.can_export:
        raise PermissionDenied
    filled, extension = data['fichier'] == 'export', data.get('format', 'xlsx')
    if data['fichier'] not in ('modele', 'export') or extension not in ('xlsx', 'csv'):
        raise Http404
    if kind == 'notes':
        if not target:
            raise Http404
        students, semester, subject = target
        headers, rows = mark_rows(students, semester, subject, filled)
        return deliver(kind, f"notes_T{semester.number}{'' if filled else '_modele'}", headers, rows, extension)
    rows = []
    if filled and kind == 'eleves':
        level = data.get('niveau', '')
        if level and level not in dict(ctx['levels']):
            raise Http404
        rows = pupil_rows(space, level)
    elif filled:
        rows = staff_rows(space, kind == 'enseignants')
    name = f'{kind}_{timezone.localdate():%Y%m%d}' if filled else f'{extension}_{kind}_modele'
    return deliver(kind, name, COLUMNS[kind], rows, extension)
