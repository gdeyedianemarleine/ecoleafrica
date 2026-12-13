"""Import local en deux temps. Le navigateur conserve les fichiers entre les étapes."""
import base64
import hashlib
import json
import stat
import uuid
import zipfile
import zlib
from collections import Counter
from io import BytesIO
from pathlib import PurePosixPath

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models.functions import Lower
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from PIL import Image

from .access import check_access
from .photo_upload import portrait
from .workspace import workspace

MAX_COUNT = 50
MAX_UPLOAD = 4 * 1024 * 1024
MAX_BYTES = 20 * 1024 * 1024
MAX_PHOTO = 5 * 1024 * 1024
SALT = 'school_modules.photo_batch'
LIMIT_ERROR = 'Limite dépassée. Envoyez jusqu’à 50 photos, 5 Mo par photo et 20 Mo au total.'


def files_in_batch(uploads):
    if not uploads:
        raise ValidationError('Sélectionnez des photos ou une archive ZIP.')
    if sum(f.size for f in uploads) > MAX_UPLOAD:
        raise ValidationError('Le lot envoyé dépasse 4 Mo. Répartissez les photos en plusieurs lots.')
    if len(uploads) > MAX_COUNT:
        raise ValidationError(LIMIT_ERROR)
    if not any(f.name.lower().endswith('.zip') for f in uploads):
        yield from ((f.name, f) for f in uploads)
        return
    if len(uploads) != 1:
        raise ValidationError('Envoyez une seule archive ZIP, sans autre fichier.')
    try:
        with zipfile.ZipFile(uploads[0]) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_COUNT * 2:
                raise ValidationError(LIMIT_ERROR)
            count = total = 0
            for entry in entries:
                path = PurePosixPath(entry.filename)
                if (path.is_absolute() or '..' in path.parts or '\\' in entry.filename
                        or ':' in entry.filename or stat.S_ISLNK(entry.external_attr >> 16)
                        or entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise ValidationError('L’archive contient une entrée non autorisée.')
                if entry.is_dir():
                    continue
                count += 1
                total += entry.file_size
                if count > MAX_COUNT or total > MAX_BYTES or entry.file_size > MAX_PHOTO:
                    raise ValidationError(LIMIT_ERROR)
                with archive.open(entry) as file:
                    raw = file.read(MAX_PHOTO + 1)
                if len(raw) != entry.file_size:
                    raise ValidationError('Fichier ZIP incomplet.')
                yield path.name, ContentFile(raw)
            if not count:
                raise ValidationError('Cette archive est vide.')
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, ValueError, zlib.error) as exc:
        raise ValidationError('Archive ZIP illisible ou non prise en charge.') from exc


def prepare_rows(uploads):
    rows = []
    for name, source in files_in_batch(uploads):
        path = PurePosixPath(name)
        code = path.stem.strip().lower()
        row = {'name': name, 'code': code}
        rows.append(row)
        if path.suffix.lower() not in ('.jpg', '.jpeg', '.png') or not code or len(code) > 20:
            row['error'] = 'Nom ou extension non valide.'
            continue
        try:
            row['image'] = portrait(source, '')
        except ValidationError as exc:
            row['error'] = exc.messages[0]
    counts = Counter(row['code'] for row in rows if 'image' in row)
    for row in rows:
        if counts[row['code']] > 1:
            row['error'] = 'Plusieurs photos pour ce matricule.'
    return rows


def match_students(space, rows, lock):
    codes = [row['code'] for row in rows if not row.get('error')]
    students = space.students.select_related(None).select_related('admission_student').annotate(
        code=Lower('registration_number')
    ).filter(code__in=codes).order_by('pk')
    if lock:
        students = students.select_for_update()
    else:
        students = students.select_related('admission_student__choosen_department')
    matches = {}
    for student in students:
        matches[student.code] = student if student.code not in matches else None

    candidates = {}
    for row in rows:
        if row.get('error'):
            continue
        student = matches.get(row['code'])
        if not student:
            row['error'] = 'Aucun dossier unique dans cet établissement.'
            continue
        row['student'] = student
        candidates[str(student.pk)] = row
    admissions = Counter(r['student'].admission_student_id for r in candidates.values())
    for key, row in list(candidates.items()):
        if admissions[row['student'].admission_student_id] > 1:
            row['error'] = 'Plusieurs matricules associés au même dossier.'
            del candidates[key]
    return candidates


def fingerprint(space, candidates):
    state = []
    for key, row in sorted(candidates.items()):
        student = row['student']
        state.append([
            key, student.registration_number, student.admission_student_id, student.admission_student.name,
            student.admission_student.photo.name, row['name'], hashlib.sha256(row['image'].file.getvalue()).hexdigest(),
        ])
    return [space.user.pk, space.school.pk, hashlib.sha256(json.dumps(state).encode()).hexdigest()]


def thumbnail(image):
    with Image.open(image) as preview:
        preview.thumbnail((120, 120))
        output = BytesIO()
        preview.save(output, 'JPEG')
        return base64.b64encode(output.getvalue()).decode('ascii')


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def photo_batch_view(request):
    space = workspace(request)
    check_access(request, 'photos_hub')
    if not space.school or not space.management or (space.permissions and not space.permissions.can_edit):
        raise PermissionDenied
    context = {'space': space}
    if request.method == 'POST':
        try:
            rows = prepare_rows(request.FILES.getlist('photos'))
            if request.POST.get('action') == 'apply':
                expected = signing.loads(request.POST.get('token', ''), salt=SALT, max_age=900)
                selected = set(request.POST.getlist('selected'))
                replacements = set(request.POST.getlist('replace'))
                with transaction.atomic():
                    candidates = match_students(space, rows, lock=True)
                    existing = {k for k, r in candidates.items() if r['student'].admission_student.photo}
                    if (expected != fingerprint(space, candidates)
                            or not selected.issubset(candidates.keys() - existing)
                            or not replacements.issubset(existing)):
                        raise signing.BadSignature
                    selected.update(replacements)
                    if not selected:
                        raise ValidationError('Cochez au moins un dossier à importer.')
                    for key in selected:
                        row = candidates[key]
                        student = row['student']
                        student.admission_student.photo.save(f'{uuid.uuid4().hex}.jpg', row['image'], save=True)
                messages.success(request, f'{len(selected)} photo(s) enregistrée(s).')
                return redirect('school_modules:photo_batch')
            candidates = match_students(space, rows, lock=False)
            for row in candidates.values():
                row['preview'] = thumbnail(row['image'])
            context.update(
                rows=rows, count=len(candidates), token=signing.dumps(fingerprint(space, candidates), salt=SALT)
            )
        except signing.BadSignature:
            context['error'] = 'Aperçu expiré ou modifié. Vérifiez les fichiers et relancez l’aperçu.'
        except ValidationError as exc:
            context['error'] = exc.messages[0]
    return render(request, 'school_modules/photo_batch.html', context)
