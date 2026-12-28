"""Contrôle des listes d’affectés avant création de brouillons d’inscription."""
import csv
import hashlib
import io
import re
from contextlib import closing
from datetime import date, datetime
from zipfile import ZipFile

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models.functions import Upper
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from openpyxl import load_workbook

from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Enrollment, Student
from .classes_ecole import ChoixClasse, decouper, niveau_dossier, ouvrir_classe
from .desps import cell_text, token
from .school_setup import class_name
from .services import export_tabular_response
from .niveaux import parse as niveau
from .views_reinscription import _ASSIGNMENT_LEVEL
from .workspace import workspace

COLUMNS = ('Matricule', 'Nom', 'Prénoms', 'Sexe', 'Date de naissance', 'Lieu de naissance',
           'Père', 'Mère', 'Téléphone', 'Adresse', 'Classe', 'Code étab')
KEYS = [token(value) for value in COLUMNS]
SALT = 'school.assigned-import.v1'


def grade(name):
    found = niveau(name)
    if found:
        return '2nde' if not found.professional and found.year == 1 else None
    match = re.fullmatch(_ASSIGNMENT_LEVEL, name, flags=re.I)
    if match:
        return '6eme' if match[1].lower().startswith(('6', 'six')) else '2nde'


def sample():
    return export_tabular_response('Affectes', COLUMNS, [], 'Affectés')


def rows_of(upload):
    if upload.name.lower().endswith('.csv'):
        yield from csv.reader(io.StringIO(upload.read().decode('utf-8-sig')), delimiter=';', strict=True)
        return
    if not upload.name.lower().endswith('.xlsx'):
        raise ValidationError('Choisissez un fichier CSV ou XLSX.')
    with ZipFile(upload) as archive:
        if len(archive.infolist()) > 250 or sum(i.file_size for i in archive.infolist()) > 12 * 1024**2:
            raise ValidationError('Classeur trop volumineux après décompression.')
    upload.seek(0)
    with closing(load_workbook(upload, read_only=True, keep_links=False)) as book:
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        for row in sheet.iter_rows():
            yield [cell.value.date().isoformat() if isinstance(cell.value, datetime) else cell_text(cell)
                   for cell in row]


def parse(upload, label, official_code):
    records = {}
    errors = []
    try:
        with closing(rows_of(upload)) as rows:
            header = [token(value) for value in next(rows, [])]
            if not {'matricule', 'nom'} <= set(header) or len(set(header)) != len(header) or set(header) - set(KEYS):
                raise ValidationError('Utilisez les colonnes du modèle sans doublons. Matricule et Nom sont obligatoires.')
            for number, values in enumerate(rows, 2):
                if number > 501:
                    raise ValidationError('Limitez le fichier à 500 lignes de données.')
                if not any(values):
                    continue
                row = dict(zip(header, [v.strip() for v in values]))
                identifier = row.get('matricule', '').upper()
                name = ' '.join((row.get('nom', '') + ' ' + row.get('prenoms', '')).split())
                gender = row.get('sexe', '').upper()
                phone = re.sub(r'[ .-]', '', row.get('telephone', ''))
                birth = row.get('datedenaissance', '')
                try:
                    if len(values) > len(header) or any('\x00' in value for value in values):
                        raise ValueError('colonnes ou caractères invalides')
                    if not re.fullmatch(r'[A-Z0-9][A-Z0-9./_-]{0,19}', identifier):
                        raise ValueError('matricule absent ou invalide')
                    if identifier in records:
                        raise ValueError('matricule répété dans ce fichier')
                    if not row.get('nom') or len(name) > 100 or any(len(v) > 100 for v in values):
                        raise ValueError('nom obligatoire et champs limités à 100 caractères')
                    if row.get('classe') and token(row['classe']) != token(label):
                        raise ValueError('classe différente du choix effectué')
                    if row.get('codeetab') and row['codeetab'].upper() != official_code:
                        raise ValueError('code établissement différent ou non configuré')
                    if gender not in ('', 'M', 'F'):
                        raise ValueError('sexe attendu M ou F')
                    if phone.startswith('+225'):
                        phone = phone[4:]
                    if phone and not re.fullmatch('[0-9]{10}', phone):
                        raise ValueError('téléphone attendu sur dix chiffres')
                    dob = None
                    if birth:
                        try:
                            dob = datetime.strptime(birth, '%d/%m/%Y').date() if '/' in birth else date.fromisoformat(birth)
                            if dob > timezone.localdate():
                                raise ValueError
                        except ValueError:
                            raise ValueError('date de naissance invalide ou future') from None
                except ValueError as exc:
                    errors.append(f'Ligne {number} — {exc}.')
                    continue
                records[identifier] = dict(matricule=identifier, full_name=name, gender=gender or None,
                    date_of_birth=dob, place_of_birth=row.get('lieudenaissance'), mobile_number=phone,
                    fathers_name=row.get('pere'), mothers_name=row.get('mere'), current_address=row.get('adresse'))
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError('Fichier illisible. Vérifiez le format Excel ou l’encodage UTF-8 du CSV.') from exc
    if errors:
        raise ValidationError(errors[:12])
    if not records:
        raise ValidationError('Le fichier ne contient aucun élève.')
    return records


def check_duplicates(records):
    taken = set()
    for qs, field in [(Enrollment.objects, 'matricule'), (Student._base_manager, 'registration_number'),
                      (Student._base_manager, 'temporary_id')]:
        taken.update(qs.annotate(ident=Upper(field)).filter(ident__in=records).values_list('ident', flat=True))
    if taken:
        raise ValidationError([f'Matricule déjà utilisé — {ident}.' for ident in sorted(taken)[:12]])


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def import_assigned(request):
    space = workspace(request)
    if not space.school or not space.enrollment or not space.can_create:
        raise PermissionDenied
    if request.method == 'GET' and 'modele' in request.GET:
        return sample()
    session = space.session
    choix = ChoixClasse(space.school, session, grade)
    ctx = {'choix_classe': choix, 'year': session}
    if request.method == 'POST':
        upload = request.FILES.get('file')
        level, index = request.POST.get('niveau_label', ''), request.POST.get('classe_indice', '')
        old = request.POST.get('department', '')
        if not level and old.isdecimal() and len(old) < 19:
            # Ancien formulaire : une classe déjà ouverte.
            dept = space.departments.filter(pk=old).first()
            level, index = decouper(dept.name) if dept else ('', '')
        ctx.update(niveau_retenu=level, indice_retenu=index)
        try:
            if not session or not level:
                raise ValidationError('Choisissez une classe de 6e ou de 2nde pour l’année active.')
            level, index = choix.lire(level, index)
            label = ctx['classe'] = class_name(level, index)
            if not upload or not 0 < upload.size <= 2 * 1024**2:
                raise ValidationError('Sélectionnez un fichier non vide de 2 Mo maximum.')
            key = [request.user.pk, space.school.pk, session.pk, label,
                   hashlib.sha256(upload.read()).hexdigest()]
            upload.seek(0)
            records = parse(upload, label, space.policy.official_code.strip().upper())
            if request.POST.get('action') == 'confirm':
                if signing.loads(request.POST.get('ticket', ''), salt=SALT, max_age=900) != key:
                    raise signing.BadSignature
                with transaction.atomic():
                    check_duplicates(records)
                    InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
                    dept = ouvrir_classe(space.school, request.user, level, index, session)
                    Enrollment.objects.bulk_create([
                        Enrollment(institute=space.school, academic_session=session, department=dept,
                                   level=niveau_dossier(level), assigned_status='Y', created_by=request.user, **data)
                        for data in records.values()
                    ], batch_size=100)
                messages.success(request, f'{len(records)} brouillon(s) créé(s) en {label}.')
                return redirect('school_modules:nouveaux_affectes')
            check_duplicates(records)
            ctx.update(records=list(records.values()), ticket=signing.dumps(key, salt=SALT))
        except signing.BadSignature:
            ctx['errors'] = ['Aperçu expiré ou modifié. Vérifiez à nouveau le fichier.']
        except IntegrityError:
            ctx['errors'] = ['Conflit d’inscription. Aucun dossier ajouté, vérifiez les matricules.']
        except ValidationError as error:
            ctx['errors'] = error.messages
    return render(request, 'school_modules/assigned_import.html', ctx)
