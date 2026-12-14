import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render

from django_school_management.academics.models import (
    AcademicSession,
    Batch,
    Department,
    Semester,
)
from django_school_management.students.models import AdmissionStudent, Student

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.views.decorators.cache import never_cache
from .fee_rules import billing_students, level_code, student_terms
from .workspace import workspace
from .school_setup import LEVELS, class_name, class_plan, indices, school_session
from .models import (
    CLASS_INDICES,
    ClassCapacity,
    Quartier,
    StudentConductAbsence,
    StudentExtendedProfile,
)


def _class_options(school):
    config = class_plan(school)
    if not config:
        return {}
    return {level: indices(config['nommage'], count) for level, count in config['plan'].items()}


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
    level = next((n for n in LEVELS if name.casefold() == n.casefold()
                  or name.casefold().startswith(n.casefold() + ' ')), None)
    level = level or _LEVEL_CODES.get(level_code(name))
    if not level:
        label = getattr(profile, 'niveau_label', '') or name
        level = _LEVEL_CODES.get(level_code(label), label)
    index = getattr(profile, 'classe_indice', '')
    if index and name.casefold() == level.casefold():
        name = class_name(level, index)
    return level, name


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


def _roster(request, space, students, selected_niveau):
    query = request.GET.get('q', '').strip()[:100]
    selected_class = request.GET.get('classe', '').strip()
    classes = defaultdict(Counter)
    for department in space.departments.order_by('name').values_list('name', flat=True):
        level, name = _division(department)
        classes[level][name] = 0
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
    levels = [n for n in LEVELS if n in _SECONDARY or n in classes]
    levels.extend(sorted(set(classes) - set(levels)))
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
    active_tab = request.GET.get('tab') or 'eleves'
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

    niveaux_set = set(_SECONDARY)
    for department in space.departments.values_list('name', flat=True):
        level, name = _division(department)
        niveaux_set.add(level)
        if not selected_niveau or selected_niveau == level:
            classe_statut[name]  # Conserver aussi les classes vides dans le rapport.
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
        lv2 = (ext.lv2 if ext else '') or ''
        if lv2 == 'Espagnol':
            lv2_stats[niveau]['esp_m' if gender == 'M' else 'esp_f'] += 1
        elif lv2 == 'Allemand':
            lv2_stats[niveau]['all_m' if gender == 'M' else 'all_f'] += 1

        # 6. Redoublant / Non-Redoublant
        is_red = bool(ext.est_redoublant) if ext else False
        rkey = 'red_m' if (is_red and gender == 'M') else 'red_f' if is_red else ('nred_m' if gender == 'M' else 'nred_f')
        red_stats[niveau][rkey] += 1

    def _build_dual_rows(mapping, k1m, k1f, k2m, k2f):
        rows = []
        totals = {'a_m': 0, 'a_f': 0, 'a_t': 0, 'b_m': 0, 'b_f': 0, 'b_t': 0, 't_m': 0, 't_f': 0, 't_all': 0}
        for label in sorted(mapping, key=_natural_order if mapping is classe_statut else None):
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
        'niveaux_list': [n for n in LEVELS if n in niveaux_set] + sorted(niveaux_set - set(LEVELS)),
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
        'red_rows': red_rows,
        'red_totals': red_totals,
        'absences': absences,
    })


@login_required
def inscription_complete_view(request):
    """Fiche complète d'inscription d'un nouvel élève (sans champ département)."""
    import re
    import uuid
    from decimal import Decimal, InvalidOperation
    from django.db import IntegrityError, transaction
    from django.utils import timezone
    from django.utils.text import slugify
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    active_institute = space.school

    options = _class_options(active_institute)
    NIVEAUX_SCOLAIRES = list(options) or [
        'CM2', '6ème', '5ème', '4ème', '3ème',
        '2nde A', '2nde C', '2nde AB',
        '1ère A', '1ère B', '1ère C', '1ère D',
        'Tle A', 'Tle B', 'Tle C', 'Tle D',
    ]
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
        niveau_label = (request.POST.get('niveau_label') or '').strip()

        index = request.POST.get('classe_indice', '').strip()
        if options and index not in options.get(niveau_label, []):
            messages.error(request, 'Sélectionnez une classe ouverte pour ce niveau.')
            return redirect('school_modules:inscription_complete')
        label = class_name(niveau_label, index) if options else niveau_label
        if not nom or not prenoms:
            messages.error(request, "Veuillez renseigner le nom et les prénoms de l'élève.")
            return redirect('school_modules:inscription_complete')

        if not niveau_label:
            messages.error(request, "Veuillez sélectionner le niveau actuel de l'élève.")
            return redirect('school_modules:inscription_complete')

        matricule = (request.POST.get('matricule') or '').strip().upper()[:20]
        if matricule and Student._base_manager.filter(registration_number=matricule).exists():
            messages.error(request, f"Le matricule « {matricule} » est déjà attribué à un autre élève.")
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
        if (dob_raw and not dob_val) or (dob_val and dob_val > timezone.localdate()):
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

                # Le niveau actuel remplace le champ département (créé automatiquement si absent)
                # Le nom est unique dans le schéma historique, même entre écoles.
                scoped_name = f"{label} · {active_institute.pk}"
                dept = space.departments.filter(name__in=[label, scoped_name]).first()
                if not dept and Department.objects.filter(name=label).exists():
                    department_name = scoped_name
                else:
                    department_name = label
                if not dept:
                    short_base = re.sub(r'[^A-Za-z0-9]', '', niveau_label).upper()[:5] or 'CL'
                    next_code = (Department.objects.order_by('-code').values_list('code', flat=True).first() or 100) + 1
                    dept = Department.objects.create(
                        name=department_name,
                        short_name=short_base,
                        code=next_code,
                        institute=active_institute,
                        created_by=request.user,
                    )

                # Éviter que deux inscriptions concurrentes prennent la dernière place.
                dept = Department.objects.select_for_update().get(pk=dept.pk)
                limits = ClassCapacity.objects.filter(department=dept)
                capacity = limits.filter(ac_session=sess).first() or limits.filter(ac_session=None).first()
                if capacity and space.students.filter(
                    admission_student__choosen_department=dept, ac_session=sess
                ).count() >= capacity.max_students:
                    messages.error(request, "L’effectif maximum de cette classe est atteint.")
                    return redirect('school_modules:inscription_complete')
                batch, _ = Batch.objects.get_or_create(
                    department=dept,
                    year=sess,
                    number=1,
                )

                gender = 'F' if (request.POST.get('idsexe') or '').strip().upper() in ('F', '2', 'FEMININ') else 'M'
                whatsapp_raw = (request.POST.get('telephonewh') or '').strip()
                whatsapp = re.sub(r'[^0-9+]', '', whatsapp_raw)[:25]

                def _clean_phone(val):
                    return re.sub(r'[^0-9]', '', (val or '').strip())[:11]

                contact_guardian = (
                    _clean_phone(request.POST.get('contact_tuteur'))
                    or _clean_phone(request.POST.get('contact_pere'))
                    or _clean_phone(request.POST.get('contact_mere'))
                    or _clean_phone(whatsapp)
                    or '0000000000'
                )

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
                    contact_pere=_clean_phone(request.POST.get('contact_pere'))[:20],
                    profession_mere=((request.POST.get('profession_mere') or '').strip().upper())[:100],
                    lieu_service_mere=((request.POST.get('lieuservice_mere') or '').strip().upper())[:100],
                    contact_mere=_clean_phone(request.POST.get('contact_mere'))[:20],
                    nom_tuteur=((request.POST.get('nom_tuteur') or '').strip().upper())[:150],
                    profession_tuteur=((request.POST.get('profession_tuteur') or '').strip().upper())[:100],
                    lieu_service_tuteur=((request.POST.get('lieuservice_tuteur') or '').strip().upper())[:100],
                    contact_tuteur=_clean_phone(request.POST.get('contact_tuteur'))[:20],
                    whatsapp_correspondant=whatsapp,
                )
        except (IntegrityError, ValueError):
            messages.error(request, "Inscription impossible. Vérifiez le matricule et les champs obligatoires.")
            return redirect('school_modules:inscription_complete')

        messages.success(
            request,
            f"Élève {full_name} inscrit avec succès en {niveau_label} (ID : {student.registration_number or student.temporary_id}).",
        )
        return redirect('school_modules:inscription_hub')

    active_session = school_session(active_institute)
    return render(request, 'school_modules/inscription_complete.html', {
        'quartiers': Quartier.objects.all(),
        'communes': COMMUNES_CI,
        'niveaux': NIVEAUX_SCOLAIRES,
        'options_classes': options,
        'indices': max(options.values(), key=len, default=CLASS_INDICES),
        'nationalites': NATIONALITES,
        'active_academic_year': str(active_session) if active_session else f"{timezone.localdate().year} - {timezone.localdate().year + 1}",
    })


@login_required
@transaction.atomic
def modif_inscription_view(request):
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    """Menu dédié aux modifications sur l'inscription (menu_modif_inscription.php)."""
    options = _class_options(space.school)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_quartier':
            nom = (request.POST.get('nom_quartier') or '').strip().upper()
            commune = (request.POST.get('commune') or 'ABOBO').strip().upper()
            if nom:
                Quartier.objects.get_or_create(nom=nom, defaults={'commune': commune})
                messages.success(request, f"Quartier {nom} ({commune}) ajouté.")
            return redirect('school_modules:modif_inscription')

        student = get_object_or_404(space.students, pk=request.POST.get('student_id'))
        ext, _ = StudentExtendedProfile.objects.get_or_create(student=student)

        if action == 'update_profile':
            level = request.POST.get('niveau_label', '').strip()
            index = request.POST.get('classe_indice', '').strip()
            if options and (level or index):
                if index not in options.get(level, []):
                    messages.error(request, 'Sélectionnez une classe ouverte pour ce niveau.')
                    return redirect('school_modules:modif_inscription')
                name = class_name(level, index)
                dept = get_object_or_404(space.departments.select_for_update(), name__in=[name, f'{name} · {space.school.pk}'])
                limits = ClassCapacity.objects.filter(department=dept)
                capacity = limits.filter(ac_session=student.ac_session).first() or limits.filter(ac_session=None).first()
                if capacity and space.students.exclude(pk=student.pk).filter(
                    admission_student__choosen_department=dept, ac_session=student.ac_session
                ).count() >= capacity.max_students:
                    messages.error(request, 'L’effectif maximum de cette classe est atteint.')
                    return redirect('school_modules:modif_inscription')
                admission = student.admission_student
                admission.choosen_department = admission.department_choice = dept
                admission.save(update_fields=['choosen_department', 'department_choice'])
                student.batch, _ = Batch.objects.get_or_create(department=dept, year=student.ac_session, number=1)
            if request.POST.get('matricule'):
                student.registration_number = request.POST['matricule'].strip().upper()
            if request.POST.get('gender'):
                student.admission_student.gender = request.POST['gender']
                student.admission_student.save(update_fields=['gender'])
            if request.POST.get('guardian_mobile'):
                student.guardian_mobile = request.POST['guardian_mobile'][:11]
            student.save()

            for field in ['niveau_label', 'classe_indice', 'lv2', 'statut_affecte', 'regime_bourse', 'quartier', 'whatsapp_correspondant']:
                val = request.POST.get(field)
                if val is not None and val != '':
                    setattr(ext, field, val)
            if request.POST.get('droit_examen_paye'):
                ext.droit_examen_paye = request.POST['droit_examen_paye']
            ext.est_redoublant = request.POST.get('est_redoublant') == 'on'
            ext.transport = request.POST.get('transport') == 'on'
            ext.cantine = request.POST.get('cantine') == 'on'
            ext.save()
            messages.success(request, f"Inscription de {student.admission_student.name} mise à jour.")
        elif action == 'drop_enrollment':
            student.is_dropped = True
            student.save(update_fields=['is_dropped'])
            messages.warning(request, f"Inscription de {student.admission_student.name} retirée (archivée).")
        return redirect('school_modules:modif_inscription')

    q = (request.GET.get('q') or '').strip()
    students = space.students.select_related('admission_student', 'extended_profile')
    if q:
        students = students.filter(
            Q(admission_student__name__icontains=q) | Q(registration_number__icontains=q)
        )
    return render(request, 'school_modules/modif_inscription.html', {
        'students': students[:60],
        'quartiers': Quartier.objects.all(),
        'options_classes': options,
        'indices': max(options.values(), key=len, default=CLASS_INDICES),
        'query': q,
    })


@login_required
def reinscription_ancien_view(request, student_id=None):
    from .views_reinscription import reinscription_ancien_view as reenroll
    return reenroll(request, student_id)
