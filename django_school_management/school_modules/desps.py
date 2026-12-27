"""Préparation de listes et rapprochement ponctuel avec un extrait DESPS."""
import re
from collections import Counter
from contextlib import closing
from itertools import chain
from unicodedata import normalize
from zipfile import ZipFile

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from django_school_management.platform_admin.services_import import extract_mena_code
from .fee_rules import level_code
from .workspace import workspace


COLUMNS = {
    'CODE_ETAB': ('codeetab', 'codeetablissement', 'codeecole', 'codemena', 'codeetablissementdesps'),
    'MATRICULE': ('matricule', 'matriculeeleve', 'matriculenational', 'matriculedesps'),
    'NOM_PRENOMS': ('nom', 'nomprenom', 'nomprenoms', 'nometprenoms', 'nomcomplet'),
    'CLASSE': ('classe', 'libelleclasse', 'niveau'),
    'SEXE': ('sexe', 'genre'),
    'DATE_NAISSANCE': ('datenaissance', 'datedenaissance'),
    'LIEU_NAISSANCE': ('lieunaissance', 'lieudenaissance'),
    'STATUT': ('statut', 'affectation'),
    'PHOTO': ('photo', 'photodesps', 'statutphoto', 'avecphoto', 'photopresente'),
}


# A local photo flag must not be interpreted as evidence from the external file.
STANDARD_COLUMNS = tuple(('PHOTO_LOCALE' if key == 'PHOTO' else key, key) for key in COLUMNS)
REFERENCE_COLUMNS = tuple((key, key) for key in ('MATRICULE', 'CLASSE', 'CODE_ETAB', 'PHOTO_DESPS'))
REPORT_COLUMNS = (
    ('MATRICULE', 'MATRICULE'), ('NOM_PRENOMS', 'NOM_PRENOMS'), ('CLASSE_LOCALE', 'CLASSE'),
    ('DANS_EXTRAIT', 'status'), ('CLASSE_EXTRAIT', 'external_class'),
    ('CODE_ATTENDU', 'CODE_ETAB'), ('CODE_EXTRAIT', 'external_code'), ('CONTROLE_CODE', 'code_check'),
    ('PHOTO_EXTRAIT', 'photo_check'), ('PHOTO_LOCALE', 'PHOTO'),
)

DFA_BASE = (
    ('matricule', 'MATRICULE'), ('nom', 'NOM'), ('prenoms', 'PRENOMS'),
    ('niveau', 'NIVEAU'), ('PROBLÈME ', None),
)
DFA_PROFILES = {
    'dfa_3eme': ('3EME', DFA_BASE + (('FAC(OUI /NON)', None),)),
    'dfa_tle': ('TLE', DFA_BASE),
}


def year_students(space):
    """Élèves de l'année en cours. Les dossiers sans année renseignée restent visibles."""
    if not space.session:
        return space.students
    return space.students.filter(Q(ac_session=space.session) | Q(ac_session=None))


def token(text):
    return re.sub('[^a-z0-9]', '', normalize('NFKD', text.casefold()))


def cell_text(cell):
    if cell.value is None:
        return ''
    if cell.data_type in ('f', 'e'):
        raise ValidationError('Remplacez les formules et les erreurs par des valeurs simples.')
    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
        if int(cell.value) == cell.value:
            digits = str(int(cell.value))
            if re.fullmatch('0{1,20}', cell.number_format or ''):
                return digits.zfill(len(cell.number_format))
            return digits
    return str(cell.value).strip()


def read_sheet(upload, *, template=False):
    """Read only values. Never redistribute an uploaded workbook or its active content."""
    if not upload or not upload.name.lower().endswith(('.xlsx', '.xlsx.xls')) or upload.size > 5 * 1024**2:
        raise ValidationError('Sélectionnez un fichier .xlsx de 5 Mo maximum.')
    try:
        with ZipFile(upload) as archive:
            parts = archive.infolist()
            if len(parts) > 300 or sum(part.file_size for part in parts) > 30 * 1024**2:
                raise ValidationError('Classeur trop volumineux après décompression.')
        upload.seek(0)
        with closing(load_workbook(upload, read_only=True, keep_links=False)) as book:
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            rows = sheet.iter_rows()
            first = next(rows)
            headers = [cell_text(cell) for cell in first]
            if len(headers) > 100 or any(len(h) > 100 for h in headers):
                raise ValidationError('Limitez la première ligne à 100 colonnes de 100 caractères.')
            aliases = {alias: key for key, names in COLUMNS.items() for alias in names}
            keys = [aliases.get(token(label)) for label in headers]
            if template:
                keys = ['PHOTO' if token(h) == 'photolocale' else k for h, k in zip(headers, keys)]
            elif 'CLASSE' in keys and 'classe' in map(token, headers):
                keys = [None if token(h) == 'niveau' else k for h, k in zip(headers, keys)]
            start = 2
            if 'MATRICULE' not in keys:
                # The headerless Liste_des_eles export has numeric row and pupil IDs in A/C.
                # An embedded header can occur in the middle of the list.
                if (template or len(first) not in (12, 13) or not headers[0].isdigit()
                        or not headers[2].isdigit() or not headers[1] or not headers[7]):
                    raise ValidationError('Colonne MATRICULE introuvable sur la première ligne.')
                keys = [None, 'MATRICULE', None, None, None, None, None, 'CLASSE']
                rows = chain([first], rows)
                start = 1
            if any(key and n > 1 for key, n in Counter(keys).items()):
                raise ValidationError('Plusieurs colonnes correspondent au même champ.')
            if template:
                if None in keys:
                    raise ValidationError('Colonne non prise en charge. Vérifiez les en-têtes du modèle.')
                if any(token(h) == 'photodesps' for h in headers):
                    raise ValidationError('Utilisez PHOTO_LOCALE pour exporter la présence de photos à l’école.')
                return list(zip(headers, keys))
            records = {}
            for number, row in enumerate(rows, start):
                if number >= start + 20000 or len(row) > 100:
                    raise ValidationError('Limitez le fichier à 20 000 élèves et 100 colonnes.')
                if all(cell.value is None for cell in row):
                    continue
                record = {
                    key: cell_text(row[i]) if i < len(row) else ''
                    for i, key in enumerate(keys) if key in ('MATRICULE', 'CODE_ETAB', 'PHOTO', 'CLASSE')
                }
                identifier = record['MATRICULE'].upper()
                if start == 1 and identifier == 'MATRICULE' and token(record['CLASSE']) in ('classe', 'niveau'):
                    continue
                if not identifier or identifier in records:
                    raise ValidationError(f'Matricule vide ou en double à la ligne {number}.')
                if any(len(value) > 256 for value in record.values()):
                    raise ValidationError(f'Valeur trop longue à la ligne {number}.')
                records[identifier] = record
            if not records:
                raise ValidationError('Le fichier ne contient aucun élève.')
            return records
    except ValidationError:
        raise
    except Exception as exc:
        # Malformed ZIP, XML and invalid spreadsheet structures raise different exceptions.
        raise ValidationError('Classeur illisible. Vérifiez la première feuille du fichier Excel.') from exc


def student_data(student, code):
    person = student.admission_student
    profile = getattr(student, 'extended_profile', None)
    index = profile.classe_indice if profile else ''
    level = level_code(getattr(profile, 'niveau_label', '') or person.choosen_department.name).upper()
    if re.fullmatch(r'(TLE|TERMINALE)[A-Z]?[0-9]*', level):
        level = 'TLE'
    # Apply the same name convention as the re-enrollment form.
    surname, _, given_names = person.name.strip().partition(' ')
    return {
        'CODE_ETAB': code,
        'MATRICULE': (student.registration_number or '').strip().upper(),
        'NOM_PRENOMS': person.name,
        'NOM': surname,
        'PRENOMS': given_names.strip(),
        'NIVEAU': level,
        'CLASSE': f'{person.choosen_department.name} {index}'.strip(),
        'SEXE': person.gender,
        'DATE_NAISSANCE': person.date_of_birth,
        'LIEU_NAISSANCE': profile.lieu_naissance if profile else '',
        'STATUT': profile.statut_affecte if profile else '',
        'PHOTO': 'Oui' if person.photo else 'Non',
    }


def download(columns, data, filename='eleves_desps'):
    book = Workbook()
    sheet = book.active
    sheet.title = 'Élèves'
    sheet.freeze_panes = 'A2'
    for i, (label, key) in enumerate(columns, 1):
        cell = sheet.cell(1, i, label)
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='18345C')
        sheet.column_dimensions[get_column_letter(i)].width = 35 if key == 'NOM_PRENOMS' else 22
    for j, record in enumerate(data, 2):
        for i, (_, key) in enumerate(columns, 1):
            cell = sheet.cell(j, i, record.get(key))
            if isinstance(cell.value, str):
                cell.data_type = 's'
            elif cell.is_date:
                cell.number_format = 'dd/mm/yyyy'
    sheet.auto_filter.ref = sheet.dimensions
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{filename}.xlsx"'
    book.save(response)
    return response


def photo_status(record):
    if 'PHOTO' not in record:
        return 'Non renseignée'
    raw = record['PHOTO'].strip()
    if not re.fullmatch(r'[\w ]+', raw):
        return 'Non renseignée'
    value = token(raw)
    if value in ('non', '0', 'false', 'sansphoto', 'absente', 'absent', 'manquante', 'aucune'):
        return 'Absente'
    if value in ('oui', '1', 'true', 'avecphoto', 'presente', 'present'):
        return 'Présente'
    return 'Non renseignée'


def compare(data, records, query):
    counts = Counter()
    results = []
    for local in data:
        matricule = local['MATRICULE']
        if query and matricule != query:
            continue
        external = records.get(matricule)
        row = dict(local, status='Introuvable' if matricule else 'Sans matricule',
                   code_check='—', external_code='', photo_check='—')
        if external:
            counts['matched'] += 1
            row['status'] = 'Trouvé'
            row['external_class'] = external.get('CLASSE', '')
            row['external_code'] = external.get('CODE_ETAB', '')
            if not row['external_code'] or not local['CODE_ETAB']:
                row['code_check'] = 'À vérifier'
            elif row['external_code'].upper() == local['CODE_ETAB']:
                row['code_check'] = 'Conforme'
            else:
                row['code_check'] = 'Différent'
                counts['different'] += 1
            row['photo_check'] = photo_status(external)
            if row['photo_check'] == 'Absente':
                counts['missing'] += 1
        issues = []
        if not external:
            issues.append('id')
        if row['code_check'] in ('Différent', 'À vérifier'):
            issues.append('code')
        if row['photo_check'] == 'Absente':
            issues.append('photo')
        elif row['photo_check'] == 'Non renseignée':
            issues.append('unknown')
        row['issues'] = issues
        results.append(row)
    return results, dict(counts)


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def desps_view(request):
    space = workspace(request)
    if not space.school or not space.desps:
        raise PermissionDenied
    # Legacy school imports store "Code MENA: N/A" for unassigned codes.
    description = space.school.description or ''
    official = '' if 'Code MENA: N/A' in description else extract_mena_code(description).upper()
    official = getattr(space.policy, 'official_code', '').strip().upper() or official
    code = official or request.POST.get('code', '').strip().upper()
    query = request.POST.get('matricule', '').strip().upper()
    department = request.POST.get('department', '')
    can_export = 'exports_excel' not in space.denied and (not space.permissions or space.permissions.can_export)
    action = request.POST.get('action')
    if action in ('export', 'report', 'sample') and not can_export:
        raise PermissionDenied
    if action == 'sample':
        return download(REFERENCE_COLUMNS, [], 'modele_controle_desps')
    report_filter = request.POST.get('report_filter', '')
    context = dict(space=space, school=space.school, official=official, code=code, query=query, can_export=can_export,
                   departments=space.populated_departments(year_students(space)), department=department,
                   profile=request.POST.get('profile'), report_filter=report_filter)
    if request.method == 'POST':
        try:
            if code and not re.fullmatch('[A-Z0-9-]{1,32}', code):
                raise ValidationError('Code MENA invalide.')
            students = year_students(space).select_related('extended_profile').order_by('admission_student__name')
            if department:
                if department not in {str(d.pk) for d in context['departments']}:
                    raise ValidationError('Classe non disponible dans cet établissement.')
                students = students.filter(admission_student__choosen_department_id=department)
            data = (student_data(s, code) for s in students.iterator(chunk_size=500))
            if action == 'export':
                profile = request.POST.get('profile', 'standard')
                model = request.FILES.get('template')
                if profile in DFA_PROFILES:
                    if model:
                        raise ValidationError('Retirez le modèle personnalisé pour utiliser un format DFA.')
                    level, columns = DFA_PROFILES[profile]
                    selected = [record for record in data if record['NIVEAU'] == level]
                    if not selected:
                        raise ValidationError('Aucun élève de ce niveau dans la sélection.')
                    return download(columns, selected, profile)
                if profile != 'standard':
                    raise ValidationError('Format inconnu.')
                if not code:
                    raise ValidationError('Indiquez le code MENA pour générer le fichier.')
                columns = read_sheet(model, template=True) if model else STANDARD_COLUMNS
                return download(columns, data)
            if action not in ('check', 'report'):
                raise ValidationError('Action inconnue.')
            records = read_sheet(request.FILES.get('reference'))
            if len(query) > 20:
                raise ValidationError('Le matricule ne peut dépasser 20 caractères.')
            results, counts = compare(data, records, query)
            if action == 'report':
                if report_filter not in ('', 'photo', 'code', 'id', 'unknown'):
                    raise ValidationError('Filtre de rapport inconnu.')
                filtered = [r for r in results if not report_filter or report_filter in r['issues']]
                if filtered:
                    return download(REPORT_COLUMNS, filtered, 'controle_desps')
                context['error'] = 'Aucun dossier à exporter pour ce filtre. Consultez les résultats ci-dessous.'
            fields = next(iter(records.values()))
            context.update(checked=True, rows=results, counts=counts, source=request.FILES['reference'].name,
                           has_photo='PHOTO' in fields, has_code='CODE_ETAB' in fields,
                           query_in_file=query in records)
        except ValidationError as exc:
            context['error'] = exc.messages[0]
    return render(request, 'school_modules/desps.html', context)
