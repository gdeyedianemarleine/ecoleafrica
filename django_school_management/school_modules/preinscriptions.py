"""Rapprochement en lecture seule des préinscriptions en ligne avec les élèves actifs."""
import re
from collections import Counter
from contextlib import closing
from zipfile import ZipFile

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from openpyxl import load_workbook

from .desps import COLUMNS, cell_text, download, photo_status, token
from .workspace import workspace


FIELDS = {
    'CODE_ETAB': COLUMNS['CODE_ETAB'],
    'MATRICULE': COLUMNS['MATRICULE'],
    'STATUT_PREINSCRIPTION': ('statutpreinscription', 'statutpreinscriptionenligne', 'etatpreinscription',
                              'preinscription', 'preinscriptionenligne'),
    'PHOTO_DESPS': COLUMNS['PHOTO'],
    'NOM_PRENOMS': COLUMNS['NOM_PRENOMS'],
    'CLASSE': COLUMNS['CLASSE'],
}

REPORT = (
    ('CODE_ETAB', 'code'), ('MATRICULE', 'matricule'), ('NOM_LOCAL', 'local_name'),
    ('NOM_EXTRAIT', 'external_name'), ('CLASSE_LOCALE', 'local_class'), ('CLASSE_EXTRAIT', 'external_class'),
    ('DOSSIER_LOCAL', 'local'), ('DANS_EXTRAIT', 'present'), ('STATUT_SOURCE', 'raw_status'),
    ('PRÉINSCRIPTION', 'status'), ('PHOTO_DESPS', 'photo'), ('ALERTE_IDENTITE', 'alert'),
)

FILTERS = {
    'all': 'Tous les dossiers',
    'identity': 'Même matricule, noms différents',
    'missing': 'Sans dossier local actif',
    'absent': 'Élèves locaux absents de l’extrait',
    'photo': 'Photo DESPS absente',
    'unknown_photo': 'Photo DESPS non renseignée',
    'validated': 'Validation explicite',
    'review': 'Préinscription à vérifier',
}


def read_preinscriptions(upload, code):
    """Drop other establishments before reading any personal data or matching identifiers."""
    if not upload or not upload.name.lower().endswith(('.xlsx', '.xlsx.xls')) or upload.size > 5 * 1024**2:
        raise ValidationError('Choisissez un classeur Excel .xlsx de 5 Mo maximum.')
    try:
        with ZipFile(upload) as archive:
            parts = archive.infolist()
            if len(parts) > 300 or sum(p.file_size for p in parts) > 30 * 1024**2:
                raise ValidationError('Classeur trop volumineux après décompression.')
        upload.seek(0)
        with closing(load_workbook(upload, read_only=True, keep_links=False)) as book:
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            rows = sheet.iter_rows()
            aliases = {label: key for key, labels in FIELDS.items() for label in labels}
            headers = [aliases.get(token(cell_text(cell))) for cell in next(rows, ())]
            if len(headers) > 100 or any(key and n > 1 for key, n in Counter(headers).items()):
                raise ValidationError('Vérifiez les colonnes répétées et la limite de 100 colonnes.')
            if not {'CODE_ETAB', 'MATRICULE'}.issubset(headers):
                raise ValidationError('La première ligne doit contenir CODE_ETAB et MATRICULE.')
            code_index = headers.index('CODE_ETAB')
            records = {}
            excluded = 0
            for number, row in enumerate(rows, 2):
                if number > 20001 or len(row) > 100:
                    raise ValidationError('Limitez la feuille à 20 000 lignes de données et 100 colonnes.')
                if all(cell.value is None for cell in row):
                    continue
                if code_index >= len(row) or cell_text(row[code_index]).upper() != code:
                    excluded += 1
                    continue
                record = {key: cell_text(row[i]) if i < len(row) else ''
                          for i, key in enumerate(headers) if key}
                identifier = record['MATRICULE'].upper()
                if not identifier or identifier in records:
                    raise ValidationError(f'Matricule vide ou en double à la ligne {number}.')
                if any(len(value) > 256 for value in record.values()):
                    raise ValidationError(f'Valeur trop longue à la ligne {number}.')
                records[identifier] = record
            if not records:
                raise ValidationError('Aucune ligne ne correspond au code officiel de cet établissement.')
            return records, excluded
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError('Classeur illisible. Vérifiez la première feuille Excel.') from exc


def status_label(raw):
    # Only an explicit validation can be counted. A generic STATUT can mean academic assignment.
    if not raw:
        return 'Non renseignée'
    if not re.fullmatch(r'[\w -]+', raw):
        return 'À vérifier'
    key = token(raw)
    if key in ('valide', 'validee', 'preinscriptionvalidee'):
        return 'Validée'
    if key in ('oui', '1', 'preinscrit', 'preinscrite', 'effectuee', 'enregistree'):
        return 'Déclarée, validation inconnue'
    if key in ('non', '0', 'nonpreinscrit', 'nonpreinscrite'):
        return 'Non préinscrit'
    if key in ('enattente', 'encours'):
        return 'En attente'
    if key in ('refuse', 'refusee', 'rejete', 'rejetee'):
        return 'Refusée'
    if key in ('nonvalide', 'nonvalidee'):
        return 'Non validée'
    return 'À vérifier'


def reconcile(students, records, code):
    local = {}
    unmatched = []
    for identifier, name, department in students:
        matricule = (identifier or '').strip().upper()
        if not matricule:
            unmatched.append((name, department))
        elif matricule in local:
            raise ValidationError('Deux dossiers locaux ont le même matricule. Vérifiez les inscriptions.')
        else:
            local[matricule] = (name, department)

    def result(matricule, person, source):
        raw = source.get('STATUT_PREINSCRIPTION', '')
        status = status_label(raw) if source else 'Inconnue'
        photo = photo_status({'PHOTO': source.get('PHOTO_DESPS', '')}) if source else '—'
        flags = ['all']
        alert = ''
        if person and source.get('NOM_PRENOMS') and person[0]:
            if token(person[0]) != token(source['NOM_PRENOMS']):
                alert = 'Noms différents pour le même matricule'
                flags.append('identity')
        if not person:
            flags.append('missing')
        if not source:
            flags.append('absent')
        if photo == 'Absente':
            flags.append('photo')
        elif photo == 'Non renseignée':
            flags.append('unknown_photo')
        flags.append('validated' if status == 'Validée' else 'review')
        return dict(code=code, matricule=matricule, local='Oui' if person else 'Non',
                    local_name=person[0] if person else '', local_class=person[1] if person else '',
                    external_name=source.get('NOM_PRENOMS', ''), external_class=source.get('CLASSE', ''),
                    present='Oui' if source else 'Non', raw_status=raw, status=status, photo=photo, alert=alert, flags=flags)

    for matricule, source in records.items():
        yield result(matricule, local.pop(matricule, None), source)
    for matricule, person in local.items():
        yield result(matricule, person, {})
    for person in unmatched:
        yield result('', person, {})


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def preinscriptions_view(request):
    space = workspace(request)
    if not space.school or not space.desps:
        raise PermissionDenied
    code = space.policy.official_code.strip().upper()
    can_export = 'exports_excel' not in space.denied and (not space.permissions or space.permissions.can_export)
    mode = request.POST.get('filter', 'all')
    query = request.POST.get('matricule', '').strip().upper()
    context = dict(school=space.school, code=code, can_export=can_export, filters=FILTERS,
                   mode=mode, query=query, can_configure=space.configure)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action in ('report', 'sample') and not can_export:
            raise PermissionDenied
        if action == 'sample':
            return download([(key, key) for key in FIELDS], [], 'modele_preinscriptions')
        try:
            if not code or not re.fullmatch('[A-Z0-9-]{1,32}', code):
                raise ValidationError('Configurez le code officiel de l’établissement avant tout contrôle.')
            if action not in ('check', 'report') or mode not in FILTERS or len(query) > 40:
                raise ValidationError('Vérifiez les critères de contrôle.')
            records, excluded = read_preinscriptions(request.FILES.get('reference'), code)
            students = space.students.order_by('admission_student__name').values_list(
                'registration_number', 'admission_student__name', 'admission_student__choosen_department__name'
            ).iterator(chunk_size=500)
            rows = []
            counts = Counter()
            for row in reconcile(students, records, code):
                if query and row['matricule'] != query:
                    continue
                counts.update(row['flags'])
                if mode in row['flags']:
                    rows.append(row)
            if action == 'report':
                if rows:
                    return download(REPORT, rows, 'rapport_preinscriptions')
                context['error'] = 'Aucun dossier à exporter pour cette sélection.'
            context.update(checked=True, rows=rows, counts=dict(counts), excluded=excluded,
                           source=request.FILES['reference'].name, source_count=len(records),
                           fields=next(iter(records.values())).keys())
        except ValidationError as exc:
            context['error'] = exc.messages[0]
    return render(request, 'school_modules/preinscriptions.html', context)
