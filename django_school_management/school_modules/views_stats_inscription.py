import re
import unicodedata
from functools import wraps
from collections import Counter, defaultdict
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render

from django_school_management.academics.models import (
    AcademicSession,
    Department,
    Semester,
)
from django_school_management.students.models import AdmissionStudent, Enrollment, Student
from django_school_management.institute.models import InstituteProfile

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.urls import reverse
from django.views.decorators.cache import never_cache
from .fee_rules import billing_students, level_code, student_terms
from .enseignements import PRESCHOOL, PRIMARY
from .anciens_dossiers import check_level, check_new, identity, known
from .workspace import workspace
from .classes_ecole import ChoixClasse, lot_annuel, niveau_dossier, ouvrir_classe
from .niveaux import parse, rank
from .preinscription_famille import attach_student, with_request
from .transfers import departed
from .school_setup import CYCLES, LEVELS, class_name, levels_for, school_session, teaching_types
from .models import (
    ClassCapacity,
    Quartier,
    StudentConductAbsence,
    StudentExtendedProfile,
)


def _student_age(dob):
    if not dob:
        return None
    today = date.today()
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def _age_bucket(age):
    if age is None:
        return 'Non renseigné'
    if age < 11:
        return 'Moins de 11 ans'
    if age <= 13:
        return '11 - 13 ans'
    if age <= 16:
        return '14 - 16 ans'
    if age <= 19:
        return '17 - 19 ans'
    return '20 ans et plus'


# Les niveaux du secondaire restent disponibles avant la première inscription.
_SECONDARY = ('6ème', '5ème', '4ème', '3ème', '2nde A', '2nde C', '1ère A',
              '1ère C', '1ère D', 'Tle A', 'Tle C', 'Tle D')
# La variante locale 2nde D apparaît dans les effectifs si l’école l’a ouverte.
_LEVEL_CODES = {level_code(name): name for name in (*_SECONDARY, '2nde D')}


def _division(department, profile=None):
    """Privilégier la classe actuelle, y compris pour les anciens niveaux partagés."""
    name = ' '.join(department.split(' · ')[0].split())
    found = parse(name)
    level = found.level if found else next((n for n in LEVELS if name.casefold() == n.casefold()
                  or name.casefold().startswith(n.casefold() + ' ')), None)
    level = level or _LEVEL_CODES.get(level_code(name))
    if not level:
        label = getattr(profile, 'niveau_label', '') or name
        level = _LEVEL_CODES.get(level_code(label), label)
    index = getattr(profile, 'classe_indice', '')
    if index and name.casefold() == level.casefold():
        name = class_name(level, index)
    return level, name


STATISTICS_TABS = ('eleves', 'niveau_statut', 'classe_statut', 'tranche_age', 'nationalite', 'lv2', 'redoublant')

CAPACITY_CYCLES = {
    '1er Cycle': '1er cycle · Collège',
    '2nd Cycle': '2nd cycle · Lycée',
    'Maternelle et Primaire': 'Maternelle et primaire',
    'Superieur': 'Supérieur',
    'Professionnel': 'Formation professionnelle',
}


def capacity_cycle(department):
    level, _ = _division(department)
    found = parse(level)
    if found:
        return 'Professionnel' if found.professional else '2nd Cycle'
    if level in CYCLES['Collège']:
        return '1er Cycle'
    if level in CYCLES['Lycée']:
        return '2nd Cycle'
    if level in CYCLES['Préscolaire'] or level in CYCLES['Primaire']:
        return 'Maternelle et Primaire'
    if re.match(r'^(?:licence|master|doctorat|bts|dut|[lmd][1-3]|supérieur)(?:\b|\d)', level, re.I):
        return 'Superieur'
    return None


def _search_key(value):
    text = unicodedata.normalize('NFKD', value.casefold())
    return ''.join(c for c in text if not unicodedata.combining(c))


def student_matches(query):
    """Recherche commune aux effectifs et à l’annuaire, indépendante de la collation SQL."""
    terms = re.findall(r'[^\W_]+', _search_key(query))

    def matches(student):
        fields = (student.admission_student.name, student.registration_number,
                  student.temporary_id, student.roll)
        text = _search_key(' '.join(field for field in fields if field))
        return bool(terms) and all(term in text for term in terms)

    return matches


def _school_levels(space):
    # Garder les niveaux ouverts localement, sans créer de ligne de classe à zéro.
    return set(_SECONDARY if 'secondaire' in teaching_types(space.school) else ()).union(_division(name)[0] for name in space.departments.values_list('name', flat=True))


def _roster(request, space, students, selected_niveau):
    query = request.GET.get('q', '').strip()[:100]
    selected_class = request.GET.get('classe', '').strip()
    classes = defaultdict(Counter)
    matches = []
    total = 0
    matches_query = student_matches(query)
    for st in students.select_related(None).select_related(
        'admission_student__choosen_department', 'extended_profile',
    ).only('registration_number', 'temporary_id', 'roll', 'admission_student__name',
           'admission_student__choosen_department__name', 'extended_profile__niveau_label',
           'extended_profile__classe_indice', 'extended_profile__statut_affecte'
           ).order_by('admission_student__name', 'pk').iterator(chunk_size=500):
        adm = st.admission_student
        level, name = _division(adm.choosen_department.name, getattr(st, 'extended_profile', None))
        total += 1
        classes[level][name] += 1
        if (selected_niveau and level != selected_niveau) or (selected_class and selected_class != name):
            continue
        if query and not matches_query(st):
            continue
        matches.append(dict(pk=st.pk, name=adm.name, identifier=st.registration_number or st.temporary_id or st.roll,
                            level=level, division=name, assigned=student_terms(st)[1] == 'assigned'))
    available = _school_levels(space).union(classes)
    levels = [n for n in LEVELS if n in available]
    levels.extend(sorted(available.difference(levels), key=rank))
    rows = classes.get(selected_niveau, {})
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'school_modules/effectifs.html', {
        'space': space, 'levels': levels, 'selected_niveau': selected_niveau,
        'selected_class': selected_class, 'query': query, 'params': params.urlencode(),
        'total_students': total, 'divisions': sorted(rows.items(), key=lambda pair: _natural_order(pair[0])),
        'page': Paginator(matches, 40).get_page(request.GET.get('page')),
    })


def _natural_order(label):
    return [int(c) if c.isdigit() else c.casefold() for c in re.split(r'(\d+)', label)]


@login_required
@never_cache
def statistiques_advanced_view(request):
    """
    Page dédiée aux 6 points statistiques officiels sur les effectifs élèves :
    1. Par niveau et par statut (Affecté / Non Affecté)
    2. Par classe et par statut (filtrable par niveau)
    3. Selon l'âge (tranches d'âge)
    4. Par nationalité
    5. Par Langue Vivante 2 (Espagnol / Allemand / Total)
    6. Par Redoublant et Non-Redoublant
    """
    space = workspace(request)
    if not space.statistics:
        raise PermissionDenied
    selected_niveau = (request.GET.get('niveau') or request.POST.get('libelleniveau') or '').strip()
    active_tab = request.GET.get('tab') or ('classe_statut' if 'libelleniveau' in request.POST else 'eleves')
    if active_tab not in STATISTICS_TABS:
        active_tab = 'eleves'
    enrolled = billing_students(space.current_students)
    if active_tab == 'eleves':
        return _roster(request, space, enrolled, selected_niveau)

    students = list(
        enrolled.select_related(
            'admission_student__choosen_department',
            'semester',
            'batch',
            'extended_profile',
        ).all()
    )

    # Agrégateurs
    niveau_statut = defaultdict(lambda: {'aff_m': 0, 'aff_f': 0, 'naff_m': 0, 'naff_f': 0})
    classe_statut = defaultdict(lambda: {'aff_m': 0, 'aff_f': 0, 'naff_m': 0, 'naff_f': 0})
    age_stats = defaultdict(lambda: {'m': 0, 'f': 0})
    nat_stats = defaultdict(lambda: {'m': 0, 'f': 0})
    lv2_stats = defaultdict(lambda: {'esp_m': 0, 'esp_f': 0, 'all_m': 0, 'all_f': 0})
    red_stats = defaultdict(lambda: {'red_m': 0, 'red_f': 0, 'nred_m': 0, 'nred_f': 0})

    niveaux_set = _school_levels(space)
    total_boys = 0
    total_girls = 0

    for st in students:
        adm = st.admission_student
        ext = getattr(st, 'extended_profile', None)
        gender = 'F' if (adm.gender or '').upper() == 'F' else 'M'
        if gender == 'M':
            total_boys += 1
        else:
            total_girls += 1

        niveau, classe = _division(adm.choosen_department.name, ext)
        niveaux_set.add(niveau)
        is_aff = student_terms(st)[1] == 'assigned'

        # 1. Niveau & Statut
        key = 'aff_m' if (is_aff and gender == 'M') else 'aff_f' if is_aff else ('naff_m' if gender == 'M' else 'naff_f')
        niveau_statut[niveau][key] += 1

        # 2. Classe & Statut (filtré si niveau choisi)
        if not selected_niveau or niveau == selected_niveau:
            classe_statut[classe][key] += 1

        # 3. Tranche d'âge
        bucket = _age_bucket(_student_age(adm.date_of_birth))
        age_stats[bucket]['m' if gender == 'M' else 'f'] += 1

        # 4. Nationalité
        nat = (ext.nationalite if ext and ext.nationalite else 'IVOIRIENNE').upper()
        nat_stats[nat]['m' if gender == 'M' else 'f'] += 1

        # 5. LV2 (Espagnol / Allemand)
        lv2 = ext.lv2.strip().casefold() if ext else ''
        if lv2 == 'espagnol':
            lv2_stats[niveau]['esp_m' if gender == 'M' else 'esp_f'] += 1
        elif lv2 == 'allemand':
            lv2_stats[niveau]['all_m' if gender == 'M' else 'all_f'] += 1

        # 6. Redoublant / Non-Redoublant
        is_red = bool(ext.est_redoublant) if ext else False
        rkey = 'red_m' if (is_red and gender == 'M') else 'red_f' if is_red else ('nred_m' if gender == 'M' else 'nred_f')
        red_stats[niveau][rkey] += 1

    level_order = {level: i for i, level in enumerate(level for group in CYCLES.values() for level in group)}

    def report_order(label):
        return level_order.get(label, len(level_order)), rank(label), _natural_order(label)

    def _build_dual_rows(mapping, k1m, k1f, k2m, k2f):
        rows = []
        totals = {'a_m': 0, 'a_f': 0, 'a_t': 0, 'b_m': 0, 'b_f': 0, 'b_t': 0, 't_m': 0, 't_f': 0, 't_all': 0}
        for label in sorted(mapping, key=_natural_order if mapping is classe_statut else report_order):
            d = mapping[label]
            a_m, a_f = d[k1m], d[k1f]
            b_m, b_f = d[k2m], d[k2f]
            a_t, b_t = a_m + a_f, b_m + b_f
            t_m, t_f = a_m + b_m, a_f + b_f
            t_all = t_m + t_f
            rows.append({
                'label': label, 'a_m': a_m, 'a_f': a_f, 'a_t': a_t,
                'b_m': b_m, 'b_f': b_f, 'b_t': b_t,
                't_m': t_m, 't_f': t_f, 't_all': t_all,
            })
            for k, v in [('a_m', a_m), ('a_f', a_f), ('a_t', a_t), ('b_m', b_m), ('b_f', b_f), ('b_t', b_t), ('t_m', t_m), ('t_f', t_f), ('t_all', t_all)]:
                totals[k] += v
        return rows, totals

    niveau_rows, niveau_totals = _build_dual_rows(niveau_statut, 'aff_m', 'aff_f', 'naff_m', 'naff_f')
    classe_rows, classe_totals = _build_dual_rows(classe_statut, 'aff_m', 'aff_f', 'naff_m', 'naff_f')
    lv2_rows, lv2_totals = _build_dual_rows(lv2_stats, 'esp_m', 'esp_f', 'all_m', 'all_f')
    red_rows, red_totals = _build_dual_rows(red_stats, 'red_m', 'red_f', 'nred_m', 'nred_f')

    age_order = ['Moins de 11 ans', '11 - 13 ans', '14 - 16 ans', '17 - 19 ans', '20 ans et plus', 'Non renseigné']
    age_rows = [
        {'label': b, 'm': age_stats[b]['m'], 'f': age_stats[b]['f'], 't': age_stats[b]['m'] + age_stats[b]['f']}
        for b in age_order if (age_stats[b]['m'] + age_stats[b]['f']) > 0
    ]
    nat_rows = [
        {'label': n, 'm': d['m'], 'f': d['f'], 't': d['m'] + d['f']}
        for n, d in sorted(nat_stats.items())
    ]

    total_abs_hours = StudentConductAbsence.objects.filter(student__in=enrolled).aggregate(s=Sum('absence_hours'))['s'] or 0
    absences = StudentConductAbsence.objects.filter(student__in=enrolled).select_related('student__admission_student').order_by('-absence_hours')[:25]

    return render(request, 'school_modules/statistiques_hub.html', {
        'active_tab': active_tab,
        'selected_niveau': selected_niveau,
        'niveaux_list': [n for n in LEVELS if n in niveaux_set] + sorted(niveaux_set - set(LEVELS), key=rank),
        'space': space,
        'total_students': len(students),
        'total_boys': total_boys,
        'total_girls': total_girls,
        'total_abs_hours': total_abs_hours,
        'niveau_rows': niveau_rows,
        'niveau_totals': niveau_totals,
        'classe_rows': classe_rows,
        'classe_totals': classe_totals,
        'age_rows': age_rows,
        'nat_rows': nat_rows,
        'lv2_rows': lv2_rows,
        'lv2_totals': lv2_totals,
        'lv2_excluded': len(students) - lv2_totals['t_all'],
        'red_rows': red_rows,
        'red_totals': red_totals,
        'absences': absences,
    })


def _enrollment_batch(space, user, sess, niveau_label, index, exclude=None):
    """Verrouiller la classe avant de contrôler la dernière place disponible."""
    dept = ouvrir_classe(space.school, user, niveau_label, index, sess)

    # Éviter que deux inscriptions concurrentes prennent la dernière place.
    dept = Department.objects.select_for_update().get(pk=dept.pk)
    limits = ClassCapacity.objects.filter(department=dept)
    capacity = limits.filter(ac_session=sess).first() or limits.filter(ac_session=None).first()
    from .services_reinscription import class_headcount
    if capacity and class_headcount(dept, sess, exclude) >= capacity.max_students:
        raise ValidationError("L’effectif maximum de cette classe est atteint.")
    return lot_annuel(dept, sess)


def _local_number(value):
    digits = re.sub(r'[^0-9]', '', value or '')
    if len(digits) == 13 and digits.startswith('225'):
        return digits[3:]
    return digits


def _keep_entry(view):
    """Une erreur de saisie ne fait pas perdre la fiche : elle est rendue une seule fois au formulaire."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        if request.method == 'POST' and getattr(response, 'url', '').startswith(
                reverse('school_modules:inscription_complete')):
            request.session['saisie_inscription'] = {
                key: value[:200] for key, value in list(request.POST.items())[:80]
                if value and key not in ('csrfmiddlewaretoken', 'preinscription', 'fiche_complete')}
        return response
    return wrapped


@login_required
@never_cache
@_keep_entry
@with_request
def inscription_complete_view(request):
    """Fiche complète d'inscription d'un nouvel élève (sans champ département)."""
    import uuid
    from decimal import Decimal, InvalidOperation
    from django.utils import timezone
    from django.utils.text import slugify
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    active_institute = space.school

    active_session = school_session(active_institute)
    choix = ChoixClasse(active_institute, active_session, space.level_open)
    NATIONALITES = [
        'IVOIRIENNE', 'BURKINABE', 'MALIENNE', 'BENINOISE', 'GUINEENNE',
        'TOGOLAISE', 'GHANEENNE', 'SENEGALAISE', 'NIGERIANE', 'NIGERIENNE',
        'LIBERIENNE', 'MAURITANIENNE', 'FRANCAISE', 'LIBANAISE', 'AUTRE',
    ]
    COMMUNES_CI = [
        'ABOBO', 'ANYAMA', 'ADJAMÉ', 'ATTÉCOUBÉ', 'COCODY', 'KOUMASSI',
        'MARCORY', 'PLATEAU', 'PORT-BOUËT', 'TREICHVILLE', 'YOPOUGON',
        'BINGERVILLE', 'SONGON', 'AUTRE',
    ]

    if request.method == 'POST':
        nom = (request.POST.get('nom') or '').strip().upper()
        prenoms = (request.POST.get('prenoms') or '').strip().upper()
        full_name = f"{nom} {prenoms}".strip()
        try:
            niveau_label, index = choix.lire(request.POST.get('niveau_label'), request.POST.get('classe_indice'))
        except ValidationError as error:
            messages.error(request, error.messages[0])
            return redirect('school_modules:inscription_complete')
        if not nom or not prenoms:
            messages.error(request, "Veuillez renseigner le nom et les prénoms de l'élève.")
            return redirect('school_modules:inscription_complete')

        matricule = (request.POST.get('matricule') or '').strip().upper()
        if len(matricule) > 20 or len(full_name) > 100:
            messages.error(request, 'Le matricule est limité à 20 caractères et le nom complet à 100.')
            return redirect('school_modules:inscription_complete')
        if request.POST.get('fiche_complete'):
            required = ('lieunaiss', 'commune', 'quartier', 'etab_passe', 'classe_anterieure',
                        'moy_passee', 'statut_affecte', 'regime', 'idorphelin', 'correspondant_type')
            if any(not request.POST.get(k, '').strip() for k in required):
                messages.error(request, 'Complétez les champs obligatoires de la fiche.')
                return redirect('school_modules:inscription_complete')
        phone = _local_number(request.POST.get('telephonewh'))
        if not re.fullmatch(r'[0-9]{10}', phone):
            messages.error(request, 'Renseignez un numéro WhatsApp à dix chiffres, avec ou sans +225.')
            return redirect('school_modules:inscription_complete')
        if request.POST.get('idsexe') not in ('M', 'F', '1', '2', 'MASCULIN', 'FEMININ'):
            messages.error(request, 'Sélectionnez le sexe de l’élève.')
            return redirect('school_modules:inscription_complete')
        for key, field in [('statut_affecte', 'statut_affecte'), ('lv2', 'lv2'),
                           ('regime', 'regime_bourse'), ('handicap', 'handicap')]:
            if request.POST.get(key) and request.POST[key] not in dict(StudentExtendedProfile._meta.get_field(field).choices):
                messages.error(request, 'Vérifiez les choix de la fiche d’inscription.')
                return redirect('school_modules:inscription_complete')
        if matricule and Student._base_manager.filter(registration_number__iexact=matricule).exists():
            messages.error(request, f"Le matricule « {matricule} » est déjà attribué à un autre élève.")
            return redirect('school_modules:inscription_complete')
        if matricule and Enrollment.objects.filter(
            institute=active_institute, matricule__iexact=matricule, student=None,
        ).exclude(status='rejected').exists():
            messages.error(request, f"Un dossier existe déjà pour le matricule « {matricule} ». "
                                    'Finalisez-le depuis les nouveaux affectés ou les inscriptions en cours.')
            return redirect('school_modules:inscription_complete')

        # Date de naissance : accepte YYYY-MM-DD ou jour/mois/annee
        dob_val = None
        dob_raw = (request.POST.get('date_naissance') or '').strip()
        if dob_raw:
            try:
                dob_val = date.fromisoformat(dob_raw)
            except ValueError:
                dob_val = None
        else:
            j = (request.POST.get('jour') or '').strip()
            m = (request.POST.get('mois') or '').strip()
            a = (request.POST.get('annee') or '').strip()
            if j and m and a:
                try:
                    dob_val = date(int(a), int(m), int(j))
                except ValueError:
                    dob_val = None

        # Moyenne annuelle passée (tolère virgule ou vide)
        moy_val = None
        moy_raw = (request.POST.get('moy_passee') or '').strip().replace(',', '.')
        if moy_raw:
            try:
                d_moy = Decimal(moy_raw)
                if Decimal('0') <= d_moy <= Decimal('99.99'):
                    moy_val = d_moy
            except (InvalidOperation, ValueError):
                moy_val = None

        # Résolution / création automatique de l'année scolaire, du semestre, du niveau (Department) et du Batch
        if not dob_val or dob_val > timezone.localdate():
            messages.error(request, "La date de naissance est invalide ou future.")
            return redirect('school_modules:inscription_complete')
        if moy_raw and (moy_val is None or moy_val > 20):
            messages.error(request, "La moyenne doit être comprise entre 0 et 20.")
            return redirect('school_modules:inscription_complete')
        try:
            with transaction.atomic():
                sess = school_session(active_institute)
                if not sess:
                    sess, _ = AcademicSession.objects.get_or_create(
                        year=timezone.localdate().year, defaults={'created_by': request.user})

                sem = Semester.objects.order_by('number').first()
                if not sem:
                    sem = Semester.objects.create(number=1, created_by=request.user)

                # Double clic ou seconde saisie : même élève, même année.
                InstituteProfile.objects.select_for_update().get(pk=active_institute.pk)
                check_new(active_institute, sess, full_name, dob_val)
                batch = _enrollment_batch(space, request.user, sess, niveau_label, index)
                dept = batch.department

                gender = 'F' if (request.POST.get('idsexe') or '').strip().upper() in ('F', '2', 'FEMININ') else 'M'
                whatsapp_raw = (request.POST.get('telephonewh') or '').strip()
                whatsapp = re.sub(r'[^0-9+]', '', whatsapp_raw)[:25]

                email_slug = slugify(nom)[:30] or 'eleve'
                safe_email = f"{email_slug}.{uuid.uuid4().hex[:6]}@ecole.local"

                commune_val = (request.POST.get('commune') or '').strip().upper()
                quartier_val = (request.POST.get('quartier') or '').strip().upper()
                address_val = f"{commune_val} {quartier_val}".strip() or 'ABIDJAN'

                orphelin_map = {'60': 'NON', '61': 'PERE', '62': 'MERE', '63': 'DEUX'}
                raw_orphelin = (request.POST.get('idorphelin') or 'NON').strip().upper()
                statut_orphelin = orphelin_map.get(raw_orphelin, raw_orphelin if raw_orphelin in ('NON', 'PERE', 'MERE', 'DEUX') else 'NON')

                corresp_map = {'650': 'MERE', '651': 'PERE', '652': 'TUTEUR'}
                raw_corresp = (request.POST.get('correspondant_type') or request.POST.get('idtypeparent') or 'PERE').strip().upper()
                correspondant_type = corresp_map.get(raw_corresp, raw_corresp if raw_corresp in ('PERE', 'MERE', 'TUTEUR') else 'PERE')

                selected = _local_number(request.POST.get('contact_' + correspondant_type.lower()))
                contact_guardian = selected or phone
                if len(contact_guardian) > 11:
                    raise ValidationError('Vérifiez le contact du correspondant.')

                adm = AdmissionStudent.objects.create(
                    name=full_name[:100],
                    gender=gender,
                    date_of_birth=dob_val,
                    fathers_name=((request.POST.get('nom_pere') or 'Non renseigné').strip().upper())[:100],
                    mothers_name=((request.POST.get('nom_mere') or 'Non renseigné').strip().upper())[:100],
                    email=safe_email,
                    current_address=address_val,
                    permanent_address=address_val,
                    mobile_number=contact_guardian,
                    guardian_mobile_number=contact_guardian,
                    department_choice=dept,
                    choosen_department=dept,
                    admitted=True,
                    paid=True,
                )
                student = Student.objects.create(
                    admission_student=adm,
                    registration_number=matricule or None,
                    semester=sem,
                    ac_session=sess,
                    batch=batch,
                    guardian_mobile=contact_guardian,
                    admitted_by=request.user,
                )
                StudentExtendedProfile.objects.create(
                    student=student,
                    lieu_naissance=((request.POST.get('lieunaiss') or '').strip().upper())[:100],
                    nationalite=((request.POST.get('nationalite') or 'IVOIRIENNE').strip().upper())[:60],
                    commune=commune_val[:80],
                    quartier=quartier_val[:120],
                    maladie_chronique=((request.POST.get('maladie') or 'Néant').strip())[:120],
                    handicap=(request.POST.get('handicap') or 'NON')[:30],
                    etablissement_anterieur=((request.POST.get('etab_passe') or '').strip().upper())[:150],
                    classe_anterieure=(request.POST.get('classe_anterieure') or '')[:40],
                    moyenne_passee=moy_val,
                    statut_affecte=request.POST.get('statut_affecte') or 'Non Affecté',
                    niveau_label=niveau_label[:40],
                    classe_indice=index[:10],
                    lv2=(request.POST.get('lv2') or '')[:20],
                    regime_bourse=(request.POST.get('regime') or 'Non Boursier')[:25],
                    est_redoublant=request.POST.get('est_redoublant') == 'oui',
                    statut_orphelin=statut_orphelin,
                    correspondant_type=correspondant_type,
                    profession_pere=((request.POST.get('profession_pere') or '').strip().upper())[:100],
                    lieu_service_pere=((request.POST.get('lieuservice_pere') or '').strip().upper())[:100],
                    contact_pere=_local_number(request.POST.get('contact_pere'))[:20],
                    profession_mere=((request.POST.get('profession_mere') or '').strip().upper())[:100],
                    lieu_service_mere=((request.POST.get('lieuservice_mere') or '').strip().upper())[:100],
                    contact_mere=_local_number(request.POST.get('contact_mere'))[:20],
                    nom_tuteur=((request.POST.get('nom_tuteur') or '').strip().upper())[:150],
                    profession_tuteur=((request.POST.get('profession_tuteur') or '').strip().upper())[:100],
                    lieu_service_tuteur=((request.POST.get('lieuservice_tuteur') or '').strip().upper())[:100],
                    contact_tuteur=_local_number(request.POST.get('contact_tuteur'))[:20],
                    whatsapp_correspondant=whatsapp,
                )
                attach_student(space, request.POST.get('preinscription'), student)
        except ValidationError as error:
            messages.error(request, error.messages[0])
            return redirect('school_modules:inscription_complete')
        except (IntegrityError, ValueError):
            messages.error(request, "Inscription impossible. Vérifiez le matricule et les champs obligatoires.")
            return redirect('school_modules:inscription_complete')

        messages.success(
            request,
            f"Élève {full_name} inscrit avec succès en {class_name(niveau_label, index)} (ID : {student.registration_number or student.temporary_id}).",
        )
        request.session['enrolled'] = student.pk
        return redirect('school_modules:inscription_hub')

    return render(request, 'school_modules/inscription_complete.html', {
        'saisie': request.session.pop('saisie_inscription', None),
        'quartiers': Quartier.objects.all(),
        'communes': COMMUNES_CI,
        'choix_classe': choix,
        # Un élève du primaire ne vient jamais du secondaire ; ailleurs, toute classe antérieure est possible.
        'previous_levels': list(dict.fromkeys([*(
            LEVELS if workspace(request).offre.trimestres else PRESCHOOL + PRIMARY), *levels_for(active_institute)])),
        'today': timezone.localdate().isoformat(),
        'nationalites': NATIONALITES,
        'active_academic_year': str(active_session) if active_session else f"{timezone.localdate().year} - {timezone.localdate().year + 1}",
    })


def _update_identity(data, student, space):
    """Corriger le nom ou la date de naissance, sans créer un second dossier pour la même personne."""
    person = student.admission_student
    name = ' '.join(data.get('nom_complet', '').split()).upper()
    raw = data.get('date_naissance', '').strip()
    if not name and not raw:
        return
    if len(name) > 100:
        raise ValidationError('Le nom complet est limité à 100 caractères.')
    try:
        born = date.fromisoformat(raw) if raw else person.date_of_birth
    except ValueError:
        raise ValidationError('Vérifiez la date de naissance.') from None
    if born and not date(1900, 1, 1) <= born <= date.today():
        raise ValidationError('La date de naissance est impossible ou future.')
    person.name, person.date_of_birth = name or person.name, born
    others = [s for s in known(space.school, [born]).get((identity(person.name), born), ()) if s.pk != student.pk]
    if others:
        raise ValidationError(f'Un autre dossier de votre école porte déjà ce nom et cette date de naissance '
                              f'({others[-1].ac_session}).')
    Enrollment.objects.filter(institute=space.school, student=student, academic_session=student.ac_session).update(
        full_name=person.name, date_of_birth=born)


def _restore(student, space):
    """Remettre dans sa classe un élève retiré par erreur cette année."""
    if departed(Student._base_manager.filter(pk=student.pk)).exists():
        raise ValidationError('Cet élève a rejoint une autre école. Demandez un transfert de retour.')
    department = Department.objects.select_for_update().get(pk=student.admission_student.choosen_department_id)
    from .services_reinscription import _department_capacity_info
    if _department_capacity_info(department, student.ac_session)['is_full']:
        raise ValidationError('L’effectif maximum de cette classe est atteint.')
    student.is_dropped = False
    student.save(update_fields=['is_dropped'])


def _update_enrollment(data, student, space):
    admission = student.admission_student
    profile, _ = StudentExtendedProfile.objects.get_or_create(student=student)
    level = data.get('niveau_label', '').strip()
    index = data.get('classe_indice', '').strip()
    if level or index:
        level = level or profile.niveau_label or _division(admission.choosen_department.name)[0]
        level, index = ChoixClasse(space.school, student.ac_session, space.level_open).lire(level, index)
        check_level(space, student, level)
        student.batch = _enrollment_batch(space, space.user, student.ac_session, level, index, student.pk)
        admission.choosen_department = admission.department_choice = student.batch.department
        profile.niveau_label, profile.classe_indice = level, index

    matricule = data.get('matricule', '').strip().upper()
    if matricule:
        if len(matricule) > 20 or Student._base_manager.exclude(pk=student.pk).filter(registration_number__iexact=matricule).exists():
            raise ValidationError('Ce matricule est invalide ou déjà attribué.')
        student.registration_number = matricule
    _update_identity(data, student, space)
    if data.get('gender'):
        if data['gender'] not in ('M', 'F'):
            raise ValidationError('Sexe non reconnu.')
        admission.gender = data['gender']
    if data.get('guardian_mobile'):
        number = _local_number(data['guardian_mobile'])
        if len(number) != 10:
            raise ValidationError('Le contact doit comporter dix chiffres, avec ou sans +225.')
        student.guardian_mobile = admission.guardian_mobile_number = number
        setattr(profile, 'contact_' + profile.correspondant_type.lower(), number)
    for field in ('lv2', 'statut_affecte', 'regime_bourse', 'quartier', 'whatsapp_correspondant'):
        value = data.get(field, '').strip()
        if value:
            if field == 'whatsapp_correspondant' and len(_local_number(value)) != 10:
                raise ValidationError('Vérifiez le numéro WhatsApp du correspondant.')
            if field == 'lv2' and value == 'aucune':
                value = ''
            setattr(profile, field, value)
    if data.get('droit_examen_paye'):
        amount = data['droit_examen_paye']
        if not re.fullmatch(r'[0-9]{1,10}', amount):
            raise ValidationError('Indiquez les droits d’examen en francs CFA entiers et positifs ou nuls.')
        # Relevé d'avant le guichet : conservé tel quel, un nouveau paiement passe par la comptabilité.
        if int(amount) != profile.droit_examen_paye:
            raise ValidationError('Les droits d’examen s’encaissent à la comptabilité, avec un reçu.')
    for field in ('est_redoublant', 'transport', 'cantine'):
        if data.get(field) in ('on', 'off'):
            setattr(profile, field, data[field] == 'on')
    profile.full_clean()
    student.save()
    profile.save()
    # Le dossier annuel pilote les tarifs et les statistiques : il suit la correction.
    changes = {}
    if level or index:
        changes = {'department': student.batch.department, 'batch': student.batch, 'level': niveau_dossier(level)}
    if data.get('statut_affecte', '').strip():
        changes['assigned_status'] = 'N' if profile.statut_affecte.casefold() == 'non affecté' else 'Y'
    if changes:
        Enrollment.objects.filter(
            institute=space.school, student=student, academic_session=student.ac_session,
            status__in=('approved', 'completed'),
        ).update(**changes)


@login_required
@never_cache
@transaction.atomic
def modif_inscription_view(request):
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    students = space.current_students
    # Un élève parti par transfert ne revient que par un transfert de retour.
    removed = Student._base_manager.filter(
        admission_student__choosen_department__institute=space.school, ac_session=space.session, is_dropped=True)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_quartier':
            nom = request.POST.get('nom_quartier', '').strip().upper()
            commune = request.POST.get('commune', '').strip().upper()
            if not 0 < len(nom) <= 120 or not 0 < len(commune) <= 80:
                messages.error(request, 'Vérifiez la commune et le nom du quartier.')
            else:
                quartier, created = Quartier.objects.get_or_create(nom=nom, defaults={'commune': commune})
                if created:
                    messages.success(request, f'Quartier {quartier} ajouté.')
                else:
                    messages.info(request, f'Quartier déjà enregistré sous {quartier}.')
            return redirect('school_modules:modif_inscription')
        student_id = request.POST.get('student_id', '')
        if not re.fullmatch(r'[0-9]{1,18}', student_id):
            messages.error(request, 'Sélectionnez un élève.')
            return redirect('school_modules:modif_inscription')
        if action == 'restore_enrollment':
            student = get_object_or_404(removed.select_for_update(of=('self',)), pk=student_id)
            try:
                _restore(student, space)
            except ValidationError as error:
                messages.error(request, error.messages[0])
            else:
                messages.success(request, f'{student.admission_student.name} est de nouveau dans l’effectif.')
            return redirect('school_modules:modif_inscription')
        student = get_object_or_404(students.select_related(None).select_for_update(), pk=student_id)
        if action == 'update_profile':
            try:
                with transaction.atomic():
                    _update_enrollment(request.POST, student, space)
            except ValidationError as error:
                messages.error(request, error.messages[0])
            except IntegrityError:
                messages.error(request, 'Vérifiez le matricule et la classe puis réessayez.')
            else:
                messages.success(request, f'Inscription de {student.admission_student.name} mise à jour.')
        elif action == 'drop_enrollment':
            if space.permissions and not space.permissions.can_delete:
                raise PermissionDenied
            student.is_dropped = True
            student.save(update_fields=['is_dropped'])
            messages.warning(request, f'Inscription de {student.admission_student.name} retirée (archivée).')
        return redirect('school_modules:modif_inscription')

    query = request.GET.get('q', '').strip()[:100]
    students = students.order_by('admission_student__name', 'pk')
    if query:
        students = students.filter(Q(admission_student__name__icontains=query)
                                   | Q(registration_number__icontains=query) | Q(temporary_id__icontains=query))
    page = Paginator(students, 40).get_page(request.GET.get('page'))
    return render(request, 'school_modules/modif_inscription.html', {
        'students': page,
        'removed': removed.exclude(pk__in=departed(removed).values('pk')).select_related(
            'admission_student__choosen_department').order_by('admission_student__name', 'pk')[:100],
        'can_photos': space.leads('photos'),
        'quartiers': Quartier.objects.all(),
        'choix_classe': ChoixClasse(space.school, space.session, space.level_open),
        'query': query,
    })


@login_required
def reinscription_ancien_view(request, student_id=None):
    from .views_reinscription import reinscription_ancien_view as reenroll
    return reenroll(request, student_id)
