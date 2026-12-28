"""Contrôle ligne par ligne puis enregistrement des fichiers École Média.

Chaque fonction `check_*` lit sans écrire. Les fonctions `save_*` reçoivent les lignes contrôlées à nouveau,
dans une transaction unique : tout est enregistré, ou rien.
"""
import re
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.db.models.functions import Upper
from django.utils import timezone

from django_school_management.academics.models import Semester
from django_school_management.institute.models import InstituteProfile
from django_school_management.payroll.models import StaffFile
from django_school_management.payroll.services.audit import log
from django_school_management.result.models import Result
from django_school_management.students.models import AdmissionStudent, Enrollment, Student

from .desps import token
from .disciplines import identify
from .models import EvaluationMark, StaffPost, StudentExtendedProfile

AUTO, LATER = 'auto', 'later'


class Row:
    """Une ligne du fichier, ses messages et les valeurs retenues."""

    def __init__(self, number, label=''):
        self.number, self.label = number, label
        self.errors, self.warnings, self.data = [], [], {}

    def text(self, value, name, *, required=False, limit=100):
        value = ' '.join(value.split())
        if required and not value:
            self.errors.append(f'{name} manquant')
        if len(value) > limit:
            self.errors.append(f'{name} limité à {limit} caractères')
        return value

    def matricule(self, value, *, limit=20):
        value = value.strip().upper()
        if value and not re.fullmatch(rf'[A-Z0-9][A-Z0-9./_-]{{0,{limit - 1}}}', value):
            self.errors.append(f'matricule « {value[:30]} » invalide (lettres et chiffres, {limit} caractères au plus)')
        return value

    def sex(self, value, *, required=True):
        key = token(value)
        sex = {'m': 'M', 'masculin': 'M', 'f': 'F', 'feminin': 'F'}.get(key, '')
        if key and not sex or required and not key:
            self.errors.append('sexe attendu : M ou F')
        return sex

    def phone(self, value):
        number = re.sub(r'[^0-9+]', '', value)
        number = re.sub(r'^(\+|00)225', '', number)
        if len(number) == 13 and number.startswith('225'):
            number = number[3:]
        if value.strip() and not re.fullmatch(r'[0-9]{10}', number):
            self.errors.append(f'contact « {value[:30]} » : dix chiffres attendus. Vérifiez que le zéro initial '
                               'n’a pas été effacé par Excel')
        return number

    def day(self, value, name):
        if not value.strip():
            return None
        try:
            if not re.fullmatch(r'\d{1,2}/\d{1,2}/\d{4}', value.strip()):
                raise ValueError
            found = datetime.strptime(value.strip(), '%d/%m/%Y').date()
        except ValueError:
            self.errors.append(f'{name} « {value[:20]} » : format jj/mm/aaaa attendu')
            return None
        if not date(1900, 1, 1) <= found <= timezone.localdate():
            self.errors.append(f'{name} impossible ou future')
        return found


def repeated(rows, key, message):
    counts = Counter(row.data.get(key) for row in rows if row.data.get(key))
    for row in rows:
        if counts.get(row.data.get(key), 0) > 1:
            row.errors.append(message)


# ---------------------------------------------------------------- Élèves

def level_of(text, series, offered):
    """Niveau de l'école correspondant aux colonnes Niveau et Série. La classe n'en est jamais déduite."""
    raw, series = token(text), token(series).upper()
    college = re.fullmatch(r'([3456])(?:eme|e)?(?:\d{1,2}|[a-z])?', raw)
    word = {'sixieme': '6', 'cinquieme': '5', 'quatrieme': '4', 'troisieme': '3'}.get(raw)
    if college or word:
        wanted = f'{word or college[1]}ème'
        if wanted in offered:
            return wanted
        raise ValidationError(f'niveau {wanted} non ouvert dans votre école')
    for pattern, stem in (('2nde|2de|2nd|seconde|2eme|2e', '2nde'), ('1ere|1re|premiere|1er|1e', '1ère'),
                          ('terminale|tle|term|t(?=[a-z]\\d?$)', 'Tle')):
        match = re.match(pattern, raw)
        if not match:
            continue
        inside = re.fullmatch(r'([a-z]{0,2}\d?)\d*', raw[match.end():])
        code = series or (inside[1].upper() if inside else '')
        wanted = [f'{stem} {code}'] if code else [stem]
        if re.fullmatch(r'[A-Z]\d', code):  # A1 et A2 suivent la série A quand l'école ne les distingue pas
            wanted.append(f'{stem} {code[0]}')
        for name in wanted:
            if name in offered:
                return name
        choices = [name for name in offered if name.split()[0] == stem]
        if not code and len(choices) == 1:
            return choices[0]
        raise ValidationError(f'série manquante pour le niveau {stem}' if not code
                              else f'{stem} {code} non ouverte dans votre école')
    for name in offered:
        if token(name) == raw:
            return name
    raise ValidationError(f'niveau « {text[:20]} » non reconnu dans votre école' if raw else 'niveau manquant')


def check_pupils(space, table, offered):
    code = space.policy.official_code.strip().upper()
    rows = []
    for number, cells in table:
        (matricule, surname, given, sex, level, series, school_code, _, _, day, month, year,
         place, contact, father, mother) = cells
        row = Row(number, f'{surname} {given}'.strip())
        surname = row.text(surname, 'nom', required=True)
        given = row.text(given, 'prénoms', required=True)
        name = f'{surname} {given}'.strip().upper()
        if len(name) > 100:
            row.errors.append('nom et prénoms limités à 100 caractères au total')
        matricule = row.matricule(matricule)
        if not matricule:
            row.warnings.append('matricule national à compléter')
        try:
            level = level_of(level, series, offered)
        except ValidationError as error:
            row.errors.append(error.messages[0])
            level = ''
        if school_code and code and school_code.upper() != code:
            row.errors.append(f'code établissement {school_code[:20]} différent du vôtre ({code})')
        born = None
        if not (day and month and year):
            row.errors.append('jour, mois et année de naissance obligatoires')
        else:
            try:
                born = date(int(year), int(month), int(day))
                if not date(1950, 1, 1) <= born <= timezone.localdate():
                    raise ValueError
            except ValueError:
                row.errors.append(f'date de naissance {day}/{month}/{year} invalide'[:80])
                born = None
        phone = row.phone(contact)
        if not contact:
            row.warnings.append('contact du parent à compléter')
        row.data = dict(
            matricule=matricule, name=name, sex=row.sex(sex), level=level, born=born, phone=phone,
            place=row.text(place, 'localité').upper(), father=row.text(father, 'nom du père').upper(),
            mother=row.text(mother, 'nom de la mère').upper(), identity=(name, born) if born else None,
        )
        rows.append(row)
    repeated(rows, 'matricule', 'matricule répété dans le fichier')
    repeated(rows, 'identity', 'même élève répété dans le fichier (nom et date de naissance)')

    codes = {row.data['matricule'] for row in rows if row.data['matricule']}
    known = {}
    for student in Student._base_manager.annotate(code=Upper('registration_number')).filter(code__in=codes).select_related(
            'admission_student__choosen_department'):
        known[student.code] = student
    pending = set(Enrollment.objects.annotate(code=Upper('matricule')).filter(
        code__in=codes, student=None).exclude(status='rejected').values_list('code', flat=True))
    session = space.session
    present = set(space.students.filter(ac_session=session).values_list(
        Upper('admission_student__name'), 'admission_student__date_of_birth')) if session else set()
    for row in rows:
        found = known.get(row.data['matricule'])
        if found:
            department = found.admission_student.choosen_department
            if not department or department.institute_id != space.school.pk:
                row.errors.append('matricule déjà utilisé : vérifiez-le ou demandez un transfert')
            elif session and found.ac_session_id == session.pk:
                row.errors.append('élève déjà inscrit cette année')
            else:
                row.errors.append('élève déjà connu de votre école : passez par « Réinscrire »')
        elif row.data['matricule'] in pending:
            row.errors.append('un dossier d’inscription existe déjà pour ce matricule')
        elif row.data['identity'] in present:
            row.errors.append('élève déjà inscrit cette année (même nom et même date de naissance)')
    return rows


def class_choices(rows, choix):
    """Pour chaque niveau du fichier : classes ouvertes, classes à ouvrir et répartitions possibles."""
    from .school_setup import class_name

    counts = Counter(row.data['level'] for row in rows if not row.errors)
    result = []
    for position, (level, count) in enumerate(counts.items()):
        opened, free = split_indexes(level, choix)
        named = [index for index in opened + free if index]
        choices = [(index, class_name(level, index)) for index in opened if index]
        choices += [(index, f'{class_name(level, index)} · à ouvrir') for index in free if index]
        first = max(2, sum(1 for index in opened if index))
        spread = [(f'{AUTO}:{size}', f'Répartir en {size} classes : {class_name(level, named[0])} à '
                   f'{class_name(level, named[size - 1])}')
                  for size in range(first, min(first + 8, len(named), count) + 1)]
        # Sans convention d'indices, l'inscription accepte un niveau sans indice, à répartir ensuite.
        later = [(LATER, f'{level} · à répartir plus tard')] if '' in opened + free else []
        result.append(dict(level=level, count=count, key=f'classe_{position}', choices=later + spread + choices))
    return result


def split_indexes(level, choix):
    """Indices déjà ouverts pour ce niveau, puis indices libres."""
    indexes = choix.indices_de(level)
    opened = [index for index in indexes if (level, index) in choix.etat]
    return opened, [index for index in indexes if index not in opened]


def save_pupils(space, user, rows, choices, picked, status, choix):
    from .services_reinscription import _department_capacity_info
    from .views_stats_inscription import _enrollment_batch

    if status not in dict(StudentExtendedProfile._meta.get_field('statut_affecte').choices):
        raise ValidationError('Choisissez le statut des élèves du fichier : affectés ou non affectés.')
    session = space.session
    semester = Semester.objects.order_by('number').first()
    if not session or not semester:
        raise ValidationError('Configurez l’année scolaire et les trimestres avant d’importer des élèves.')
    groups = defaultdict(list)
    for item in choices:
        choice = picked.get(item['key'], '')
        if choice not in dict(item['choices']):
            raise ValidationError(f'Choisissez la classe des élèves de {item["level"]}.')
        pupils = [row for row in rows if row.data['level'] == item['level']]
        if choice.startswith(AUTO + ':'):
            # Même principe que la répartition automatique : filles et garçons alternés dans chaque classe.
            pupils.sort(key=lambda row: (row.data['sex'], row.data['name']))
            opened, free = split_indexes(item['level'], choix)
            indexes = [index for index in opened + free if index][:int(choice.partition(':')[2])]
            for position, row in enumerate(pupils):
                groups[item['level'], indexes[position % len(indexes)]].append(row)
        else:
            groups[item['level'], '' if choice == LATER else choice].extend(pupils)
    for (level, index), pupils in groups.items():
        batch = _enrollment_batch(space, user, session, level, index)
        info = _department_capacity_info(batch.department, session)
        if info['capacity'] is not None and info['enrolled'] + len(pupils) > info['capacity']:
            raise ValidationError(f'{level} {index} : {info["capacity"] - info["enrolled"]} place(s) disponible(s) '
                                  f'pour {len(pupils)} élève(s). Choisissez une autre classe.')
        for row in pupils:
            data = row.data
            person = AdmissionStudent.objects.create(
                name=data['name'], gender=data['sex'], date_of_birth=data['born'],
                fathers_name=data['father'] or 'Non renseigné', mothers_name=data['mother'] or 'Non renseigné',
                email=f'eleve.{uuid.uuid4().hex[:12]}@ecole.local', current_address='', permanent_address='',
                mobile_number=data['phone'], guardian_mobile_number=data['phone'],
                department_choice=batch.department, choosen_department=batch.department, admitted=True, paid=True,
            )
            student = Student.objects.create(
                admission_student=person, registration_number=data['matricule'] or None, semester=semester,
                ac_session=session, batch=batch, guardian_mobile=data['phone'], admitted_by=user,
            )
            # Le fichier ne donne pas la nationalité : elle reste vide plutôt que supposée.
            StudentExtendedProfile.objects.create(
                student=student, lieu_naissance=data['place'], nationalite='', statut_affecte=status,
                niveau_label=level, classe_indice=index, whatsapp_correspondant=data['phone'],
            )
    return sum(map(len, groups.values()))


# ---------------------------------------------------------------- Personnel

# Codes imprimés dans le guide École Média (étape 5, p. 15). La liste complète n'y figure pas.
FUNCTION_CODES = {'de': 'directeur_etudes', 'compta': 'comptable', 'edu': 'educateur', 'cais': 'caissier'}
FOUNDER = 'fondateur'


def function_of(text):
    """Fonction du dossier et intitulé, depuis un code du guide ou un libellé de l'application."""
    key = token(text)
    if key == FOUNDER:
        return 'autre', 'Fondateur'
    if key in FUNCTION_CODES:
        return FUNCTION_CODES[key], ''
    for value, label in StaffFile.FUNCTIONS:
        if value != 'enseignant' and key in (token(value), token(label)):
            return value, ''
    return None, ''


def discipline_of(text, subjects):
    """Matière de l'école reconnue par son nom ou son code usuel (MATHS, EPS, EDHC…)."""
    entry = identify(text)
    for name in subjects:
        if token(name) == token(text) or entry and identify(name) == entry:
            return name
    return ''


def check_staff(space, table, teaching):
    from .catalogue_enseignants import TeacherForm
    from .planning import school_subjects

    subjects = list(school_subjects(space.school).values_list('name', flat=True)) if teaching else []
    files = {file.matricule.upper(): file for file in StaffFile.objects.filter(institute=space.school)}
    teachers = {teacher.employee_id.upper(): teacher for teacher in space.school.teachers.all()}
    rows = []
    for number, cells in table:
        matricule, surname, given, role, cycle, sex, place, born, arrived, hired, phone = cells
        row = Row(number, f'{surname} {given}'.strip())
        matricule = row.matricule(matricule, limit=50)
        if not matricule:
            row.errors.append('matricule manquant')
        cycle = token(cycle).upper()
        if cycle not in ('', 'L', 'C'):
            row.errors.append('colonne 5 : L pour lycée ou C pour collège')
        born, arrived, hired = (row.day(born, 'date de naissance'), row.day(arrived, 'date d’arrivée au poste'),
                                row.day(hired, 'date d’embauche'))
        if born and hired and hired <= born:
            row.errors.append('date d’embauche antérieure à la naissance')
        file = files.get(matricule)
        teacher = teachers.get(matricule)
        fields = dict(last_name=row.text(surname, 'nom', required=True).upper(),
                      first_names=row.text(given, 'prénoms', limit=150), sex=row.sex(sex, required=False),
                      birth_place=row.text(place, 'lieu de naissance'), birth_date=born, hire_date=hired,
                      phone=row.phone(phone))
        if teaching:
            subject = discipline_of(role, subjects) if role else ''
            if role and not subject:
                row.warnings.append(f'discipline « {role[:40]} » absente de vos matières : gardée telle quelle')
            fields.update(function='enseignant', subject=subject or row.text(role, 'discipline'))
            if len(f"{fields['last_name']} {fields['first_names']}") > 150:
                row.errors.append('nom et prénoms limités à 150 caractères au total')
            if file and file.function != 'enseignant':
                row.errors.append('matricule déjà attribué à un membre du personnel administratif')
        else:
            function, title = function_of(role)
            if not function:
                row.errors.append(f'fonction « {role[:30]} » non reconnue' if role else 'code de la fonction manquant')
            fields.update(function=function, job_title=title)
            if file and file.function == 'enseignant' or teacher:
                row.errors.append('matricule déjà attribué à un enseignant')
        form = None
        if teaching and not teacher and not row.errors:
            # Mêmes contrôles que la création depuis « Enseignants ».
            form = TeacherForm(space.school, dict(
                employee_id=matricule, name=f"{fields['last_name']} {fields['first_names']}".strip(),
                designation_title='Professeur', mobile=fields['phone']))
            row.errors += [str(error) for errors in form.errors.values() for error in errors]
        if file or teacher:
            row.warnings.append('fiche existante : seules les informations vides seront complétées')
        row.data = dict(matricule=matricule, fields=fields, role=fields.get('subject') or fields.get('job_title') or
                        dict(StaffFile.FUNCTIONS).get(fields['function'], ''), file=file, teacher=teacher, form=form, cycle=cycle, arrived=arrived)
        rows.append(row)
    repeated(rows, 'matricule', 'matricule répété dans le fichier')
    return rows


def complete(target, values):
    """Remplit les champs vides et laisse intactes les informations déjà saisies."""
    changed = [key for key, value in values.items() if value and not getattr(target, key)]
    for key in changed:
        setattr(target, key, values[key])
    if changed:
        target.save(update_fields=[*changed, 'modified'] if target.pk else None)


def save_staff(space, user, rows, teaching, request):
    for row in rows:
        data, fields = row.data, row.data['fields']
        teacher = data['teacher']
        if teaching:
            if not teacher:
                teacher = data['form'].register(user)
            complete(teacher, dict(date_of_birth=fields['birth_date'], mobile=fields['phone']))
        file = data['file'] or (teacher and StaffFile.objects.filter(institute=space.school, teacher=teacher).first())
        if file:
            complete(file, fields)
            if teacher and not file.teacher_id:
                file.teacher = teacher
                file.save(update_fields=['teacher', 'modified'])
        else:
            file = StaffFile.objects.create(institute=space.school, teacher=teacher, matricule=data['matricule'], **fields)
        post = StaffPost.objects.filter(staff=file).first() or StaffPost(staff=file)
        complete(post, dict(cycle=data['cycle'], arrived_on=data['arrived']))
    log(space.school, user, 'import du personnel', after={'lignes': len(rows)}, request=request)
    return len(rows)


# ---------------------------------------------------------------- Notes

LABELS = {'matiere': 'Matière', 'coefficient': 'Coefficient', 'bareme': 'Barème', 'date': 'Date'}


def check_marks(space, table, students, semester, subject):
    """Lit les évaluations d'une classe. Une case vide ne crée ni n'efface aucune note."""
    from .evaluations import average_of, check_date, homework_weight

    info, body = {}, []
    for number, cells in table:
        key = token(cells[0])
        if key in LABELS and key not in info:
            info[key] = cells[3:]
        else:
            body.append((number, cells))
    width = max((len(cells) for _, cells in table), default=3) - 3
    if 'coefficient' not in info:
        raise ValidationError('La ligne « Coefficient » est absente. Partez du modèle de la classe.')

    def cell(key, index):
        values = info.get(key, [])
        return values[index].strip() if index < len(values) else ''

    if cell('matiere', 0) and token(cell('matiere', 0)) != token(subject.name):
        raise ValidationError(f'Ce fichier est préparé pour « {cell("matiere", 0)} », pas pour « {subject.name} ».')
    columns, problems = {}, []
    for index in range(width):
        if not any(len(cells) > index + 3 and cells[index + 3].strip() for _, cells in body):
            continue
        name = f'Note {index + 1}'
        coefficient, scale = cell('coefficient', index), cell('bareme', index) or '20'
        # Guide École Média : 1 pour une interrogation, 2 pour un devoir.
        if (coefficient, scale) not in (('1', '10'), ('1', '20'), ('2', '20'), ('2', '40')):
            problems.append(f'{name} : coefficient 1 (interrogation, sur 10 ou 20) ou 2 (devoir, sur 20 ou 40) attendu.')
            continue
        try:
            day = datetime.strptime(cell('date', index), '%d/%m/%Y').date()
            check_date(space, semester, day)
        except ValueError:
            problems.append(f'{name} : date de l’évaluation attendue au format jj/mm/aaaa.')
            continue
        except ValidationError as error:
            problems.append(f'{name} : {error.messages[0]}')
            continue
        # Un devoir noté sur 20 est gardé sur 40, le barème des devoirs de l'application.
        stored = 40 if coefficient == '2' else int(scale)
        if (day, stored) in [column[:2] for column in columns.values()]:
            problems.append(f'{name} : une autre colonne a la même date et le même type.')
            continue
        columns[index] = (day, stored, int(scale))
    if problems:
        raise ValidationError(problems)

    by_code, repeats = {}, Counter()
    for student in students:
        code = (student.registration_number or student.temporary_id or '').strip().upper()
        by_code[code] = student
        repeats[code] += 1
    results = {r.student_id: r for r in Result.objects.filter(
        student__in=students, semester=semester, subject=subject).select_related('scale_record')}
    history = defaultdict(list)
    for mark in EvaluationMark.objects.filter(result__in=results.values()).order_by('evaluated_on', 'pk'):
        history[mark.result_id].append(mark)
    weight = homework_weight(space.school)
    rows = []
    for number, cells in body:
        cells = cells + [''] * (3 - len(cells))
        code = cells[0].strip().upper()
        student = by_code.get(code)
        row = Row(number, ' '.join(cells[1:3]).strip())
        if not code:
            row.errors.append('matricule manquant')
        elif not student:
            row.errors.append(f'matricule « {code[:30]} » absent de cette classe')
        elif repeats[code] > 1:
            row.errors.append('deux élèves de la classe ont ce matricule')
        marks = []
        for index, (day, stored, scale) in columns.items():
            raw = cells[index + 3].strip().replace(',', '.') if index + 3 < len(cells) else ''
            if not raw:
                continue
            try:
                value = Decimal(raw)
                if not 0 <= value <= scale or value != value.quantize(Decimal('0.01')):
                    raise InvalidOperation
            except InvalidOperation:
                row.errors.append(f'Note {index + 1} « {raw[:12]} » : nombre de 0 à {scale} attendu, deux décimales au plus')
                continue
            marks.append((day, stored, value * stored / scale))
        result = results.get(student.pk) if student else None
        previous = history[result.pk] if result else []
        average = getattr(getattr(result, 'scale_record', None), 'normalized_20', getattr(result, 'total_marks', None))
        if marks and result and result.exam_id:
            row.errors.append('cette matière contient déjà un résultat d’examen distinct')
        after = average
        if marks and not row.errors:
            kept = {(m.evaluated_on, m.scale): m.score for m in previous}
            if not previous and average is not None:
                if not 0 <= average <= 20:
                    row.errors.append('ancienne moyenne hors barème, à corriger avant l’import')
                kept[None, 20] = average
            kept.update({(day, stored): value for day, stored, value in marks})
            after = average_of([(score, stored) for (_, stored), score in kept.items()], weight)
        if student:
            row.label = student.admission_student.name
        row.data = dict(matricule=code, student=student, marks=marks, result=result, history=previous,
                        average=average, after=after)
        rows.append(row)
    repeated(rows, 'matricule', 'matricule répété dans le fichier')
    return rows


def save_marks(space, user, rows, semester, subject):
    from .evaluations import homework_weight, record

    weight = homework_weight(space.school)
    count = 0
    for row in rows:
        data = row.data
        result, average = data['result'], data['average']
        for day, stored, value in data['marks']:
            if not result:
                result = Result.objects.create(student=data['student'], semester=semester, subject=subject)
            average = record(result, data['history'], average, day, stored, value, user, weight)
            count += 1
    return count


def lock_school(space):
    """Deux imports simultanés dans la même école passent l'un après l'autre."""
    InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
