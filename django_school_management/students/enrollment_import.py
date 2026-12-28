"""Import transactionnel de dossiers à vérifier dans l’établissement actif."""
from zipfile import ZipFile

import openpyxl
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from django_school_management.academics.models import AcademicSession
from django_school_management.school_modules.workspace import workspace
from .models import Enrollment

COLUMNS = ('Matricule', 'Nom', 'Type', 'Statut', 'Niveau', 'Département', 'Année académique')
LEVELS = {label: code for code, label in Enrollment.LEVEL_CHOICES}
TYPES = {label: code for code, label in Enrollment.ENROLLMENT_TYPE_CHOICES}
STATUSES = {label for _, label in Enrollment.STATUS_CHOICES}


def _read_sheet(upload):
    if not upload or not upload.name.lower().endswith('.xlsx') or upload.size > 10 * 1024**2:
        raise ValidationError('Choisissez un fichier .xlsx de 10 Mo maximum.')
    try:
        with ZipFile(upload) as archive:
            if sum(item.file_size for item in archive.infolist()) > 50 * 1024**2:
                raise ValidationError('Classeur trop volumineux après décompression.')
        workbook = openpyxl.load_workbook(upload, read_only=True, keep_links=False)
        try:
            sheet = workbook.worksheets[0]
            # Ne pas tronquer les données si les dimensions déclarées sont inexactes.
            sheet.reset_dimensions()
            rows = []
            for number, cells in enumerate(sheet.iter_rows(), 1):
                if number > 5001 or len(cells) > 64:
                    raise ValidationError('Limite de 5 000 dossiers et 64 colonnes par fichier.')
                if any(cell.data_type in ('f', 'e') for cell in cells):
                    raise ValidationError(f'Ligne {number} avec une formule ou une erreur Excel.')
                rows.append([str(c.value).strip() if c.value is not None else '' for c in cells])
            return rows
        finally:
            workbook.close()
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError('Fichier Excel invalide ou illisible.') from exc


@transaction.atomic
def _create_drafts(space, rows):
    if not rows or any(rows[0].count(label) != 1 for label in COLUMNS):
        raise ValidationError('En-têtes manquants ou en double. Utilisez le format de la liste exportée.')
    departments = {}
    for department in space.departments.select_for_update():
        departments[department.name] = departments[department.nom_classe] = department
    sessions = {}
    for session in AcademicSession.objects.filter(
        Q(pk=space.school.current_session_id) | Q(batch__department__institute=space.school)
    ).distinct():
        sessions[str(session.year)] = sessions[str(session)] = session

    drafts = []
    seen = set()
    for number, row in enumerate(rows[1:], 2):
        if not any(row):
            continue
        fields = dict(zip(rows[0], row))
        if any(fields.get(label, '') in ('', '-') for label in COLUMNS):
            raise ValidationError(f'Ligne {number} incomplète. Vérifiez notamment le matricule et le nom.')
        matricule = fields['Matricule']
        name = fields['Nom']
        if matricule.casefold() in seen:
            raise ValidationError(f'Matricule répété à la ligne {number}.')
        seen.add(matricule.casefold())
        if any(value.startswith(('=', '+', '-', '@')) for value in (matricule, name)):
            raise ValidationError(f'Nom ou matricule invalide à la ligne {number}.')
        department = departments.get(fields['Département'])
        session = sessions.get(fields['Année académique'])
        if not department or not session:
            raise ValidationError(f'Classe ou année indisponible dans cet établissement à la ligne {number}.')
        if fields['Statut'] not in STATUSES or fields['Type'] not in TYPES or fields['Niveau'] not in LEVELS:
            raise ValidationError(f'Type, niveau ou statut inconnu à la ligne {number}.')
        # Les décisions administratives et financières ne sont jamais reprises du classeur.
        draft = Enrollment(
            institute=space.school, created_by=space.user, status='draft',
            academic_session=session, department=department, matricule=matricule,
            full_name=name, level=LEVELS[fields['Niveau']], enrollment_type=TYPES[fields['Type']],
        )
        try:
            draft.clean_fields(exclude=('institute', 'created_by', 'academic_session', 'department'))
        except ValidationError as exc:
            raise ValidationError(f'Données invalides à la ligne {number}. Vérifiez les longueurs des champs.') from exc
        drafts.append(draft)
    if not drafts:
        raise ValidationError('Aucun dossier à importer.')
    Enrollment.objects.bulk_create(drafts, batch_size=100)
    return len(drafts)


@login_required
@require_POST
def import_enrollment_excel(request):
    space = workspace(request)
    if not space.school or not space.enrollment or not space.can_create:
        raise PermissionDenied
    try:
        count = _create_drafts(space, _read_sheet(request.FILES.get('file')))
    except ValidationError as exc:
        messages.error(request, f'Import annulé. {exc.messages[0]}')
    except DatabaseError:
        messages.error(request, 'Import annulé. Vérifiez les matricules ou réessayez ultérieurement.')
    else:
        messages.success(request, f'{count} dossier(s) importé(s) en brouillon, à vérifier avant validation.')
    return redirect('students:enrollment_list')
