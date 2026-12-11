from collections import defaultdict
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render

from django_school_management.academics.models import (
    AcademicSession,
    Batch,
    Department,
    Semester,
)
from django_school_management.students.models import AdmissionStudent, Student

from .models import (
    CLASS_INDICES,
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


@login_required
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
    selected_niveau = (request.GET.get('niveau') or request.POST.get('libelleniveau') or '').strip()
    active_tab = request.GET.get('tab') or ('classe_statut' if selected_niveau else 'niveau_statut')

    students = list(
        Student.objects.select_related(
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

    niveaux_set = set()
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

        niveau = (ext.niveau_label if ext and ext.niveau_label else str(adm.choosen_department))
        niveaux_set.add(niveau)
        classe = f"{niveau} {ext.classe_indice}".strip() if (ext and ext.classe_indice) else niveau
        statut = ext.statut_affecte if ext else 'Non Affecté'
        is_aff = statut == 'Affecté'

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
        for label in sorted(mapping.keys()):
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

    total_abs_hours = StudentConductAbsence.objects.aggregate(s=Sum('absence_hours'))['s'] or 0
    absences = StudentConductAbsence.objects.select_related('student__admission_student').order_by('-absence_hours')[:25]

    return render(request, 'school_modules/statistiques_hub.html', {
        'active_tab': active_tab,
        'selected_niveau': selected_niveau,
        'niveaux_list': sorted(niveaux_set),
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
    """Fiche complète d'inscription d'un élève (inscription.php)."""
    if request.method == 'POST':
        nom = (request.POST.get('nom') or '').strip().upper()
        prenoms = (request.POST.get('prenoms') or '').strip().upper()
        full_name = f"{nom} {prenoms}".strip()
        dept_id = request.POST.get('department') or None
        dept = Department.objects.filter(pk=dept_id).first() or Department.objects.first()
        sem = Semester.objects.first()
        sess = AcademicSession.objects.order_by('-year').first()

        if not full_name or not dept or not sem:
            messages.error(request, "Veuillez renseigner le nom, les prénoms et vérifier qu'au moins un département et un semestre existent.")
            return redirect('school_modules:inscription_complete')

        batch = Batch.objects.filter(department=dept).first()
        if not batch:
            batch = Batch.objects.create(department=dept, year=sess, number=1)

        dob_raw = request.POST.get('date_naissance') or None
        gender = 'F' if request.POST.get('idsexe') in ('F', '2') else 'M'
        whatsapp = (request.POST.get('telephonewh') or '').strip()
        contact_guardian = (
            request.POST.get('contact_tuteur')
            or request.POST.get('contact_pere')
            or request.POST.get('contact_mere')
            or whatsapp
            or '0000000000'
        )[:11]

        adm = AdmissionStudent.objects.create(
            name=full_name,
            gender=gender,
            date_of_birth=dob_raw,
            fathers_name=(request.POST.get('nom_pere') or 'Non renseigné').strip().upper(),
            mothers_name=(request.POST.get('nom_mere') or 'Non renseigné').strip().upper(),
            email=f"{nom.lower().replace(' ', '') or 'eleve'}@ecole.local",
            current_address=f"{request.POST.get('commune', '')} {request.POST.get('quartier', '')}".strip() or 'Abidjan',
            permanent_address=f"{request.POST.get('commune', '')} {request.POST.get('quartier', '')}".strip() or 'Abidjan',
            mobile_number=contact_guardian,
            guardian_mobile_number=contact_guardian,
            department_choice=dept,
            choosen_department=dept,
            admitted=True,
            paid=True,
        )
        student = Student.objects.create(
            admission_student=adm,
            registration_number=(request.POST.get('matricule') or '').strip().upper() or None,
            semester=sem,
            ac_session=sess,
            batch=batch,
            guardian_mobile=contact_guardian,
            admitted_by=request.user,
        )
        StudentExtendedProfile.objects.create(
            student=student,
            lieu_naissance=(request.POST.get('lieunaiss') or '').strip().upper(),
            nationalite=(request.POST.get('nationalite') or 'IVOIRIENNE').strip().upper(),
            commune=(request.POST.get('commune') or '').strip().upper(),
            quartier=(request.POST.get('quartier') or '').strip().upper(),
            maladie_chronique=(request.POST.get('maladie') or 'Néant').strip(),
            handicap=request.POST.get('handicap') or 'NON',
            etablissement_anterieur=(request.POST.get('etab_passe') or '').strip().upper(),
            classe_anterieure=request.POST.get('classe_anterieure') or '',
            moyenne_passee=request.POST.get('moy_passee') or None,
            statut_affecte=request.POST.get('statut_affecte') or 'Non Affecté',
            niveau_label=request.POST.get('niveau_label') or dept.name,
            classe_indice=request.POST.get('classe_indice') or '',
            lv2=request.POST.get('lv2') or '',
            regime_bourse=request.POST.get('regime') or 'Non Boursier',
            est_redoublant=request.POST.get('est_redoublant') == 'oui',
            statut_orphelin=request.POST.get('idorphelin') or 'NON',
            correspondant_type=request.POST.get('correspondant_type') or 'PERE',
            profession_pere=(request.POST.get('profession_pere') or '').strip().upper(),
            lieu_service_pere=(request.POST.get('lieuservice_pere') or '').strip().upper(),
            contact_pere=(request.POST.get('contact_pere') or '').strip(),
            profession_mere=(request.POST.get('profession_mere') or '').strip().upper(),
            lieu_service_mere=(request.POST.get('lieuservice_mere') or '').strip().upper(),
            contact_mere=(request.POST.get('contact_mere') or '').strip(),
            nom_tuteur=(request.POST.get('nom_tuteur') or '').strip().upper(),
            profession_tuteur=(request.POST.get('profession_tuteur') or '').strip().upper(),
            lieu_service_tuteur=(request.POST.get('lieuservice_tuteur') or '').strip().upper(),
            contact_tuteur=(request.POST.get('contact_tuteur') or '').strip(),
            whatsapp_correspondant=whatsapp,
        )
        messages.success(request, f"Élève {full_name} inscrit avec succès (ID : {student.registration_number or student.temporary_id}).")
        return redirect('school_modules:inscription_hub')

    return render(request, 'school_modules/inscription_complete.html', {
        'departments': Department.objects.all(),
        'quartiers': Quartier.objects.all(),
        'niveaux': ['6ème', '5ème', '4ème', '3ème', '2nde A', '2nde C', '1ère A', '1ère C', '1ère D', 'Tle A', 'Tle C', 'Tle D', 'CM2'],
        'indices': CLASS_INDICES,
        'nationalites': ['IVOIRIENNE', 'BURKINABE', 'MALIENNE', 'BENINOISE', 'GUINEENNE', 'TOGOLAISE', 'GHANEENNE', 'SENEGALAISE', 'NIGERIANE', 'NIGERIENNE', 'FRANCAISE', 'LIBANAISE', 'AUTRE'],
    })


@login_required
def modif_inscription_view(request):
    """Menu dédié aux modifications sur l'inscription (menu_modif_inscription.php)."""
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_quartier':
            nom = (request.POST.get('nom_quartier') or '').strip().upper()
            commune = (request.POST.get('commune') or 'ABOBO').strip().upper()
            if nom:
                Quartier.objects.get_or_create(nom=nom, defaults={'commune': commune})
                messages.success(request, f"Quartier {nom} ({commune}) ajouté.")
            return redirect('school_modules:modif_inscription')

        student = get_object_or_404(Student, pk=request.POST.get('student_id'))
        ext, _ = StudentExtendedProfile.objects.get_or_create(student=student)

        if action == 'update_profile':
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
    students = Student.objects.select_related('admission_student', 'extended_profile')
    if q:
        students = students.filter(
            Q(admission_student__name__icontains=q) | Q(registration_number__icontains=q)
        )
    return render(request, 'school_modules/modif_inscription.html', {
        'students': students[:60],
        'quartiers': Quartier.objects.all(),
        'indices': CLASS_INDICES,
        'query': q,
    })


@login_required
def reinscription_ancien_view(request, student_id=None):
    """
    Formulaire complet de réinscription d'un ancien élève inscrit l'année scolaire précédente
    (resul_reinscription.php — Étape 1/2 : sélection, Étape 2/2 : fiche complète pré-remplie).
    """
    niveaux_officiels = [
        '6ème', '5ème', '4ème', '3ème',
        '2nde A', '2nde C', '2nde AB',
        '1ère A', '1ère B', '1ère C', '1ère D',
        'Tle A', 'Tle B', 'Tle C', 'Tle D', 'CM2',
    ]
    indices_classe = CLASS_INDICES
    series_exam = ['A1', 'A2', 'B', 'C', 'D', 'F2', 'G1', 'G2']
    nationalites = [
        'IVOIRIENNE', 'BURKINABE', 'MALIENNE', 'BENINOISE', 'GUINEENNE',
        'TOGOLAISE', 'GHANEENNE', 'SENEGALAISE', 'NIGERIANE', 'NIGERIENNE',
        'FRANCAISE', 'LIBANAISE', 'LIBERIENNE', 'MAURITANIENNE', 'AUTRE',
    ]
    communes = ['ABOBO', 'ANYAMA', 'COCODY', 'YOPOUGON', 'ADJAME', 'PLATEAU', 'MARCORY', 'KOUMASSI', 'PORT-BOUET', 'TREICHVILLE', 'AUTRE']

    # Étape 1/2 : recherche d'un ancien élève (y compris élèves d'années précédentes ou archivés)
    if student_id is None:
        q = (request.GET.get('q') or '').strip()
        qs = Student._base_manager.select_related(
            'admission_student', 'ac_session', 'semester', 'extended_profile'
        ).order_by('-id')
        if q:
            qs = qs.filter(
                Q(admission_student__name__icontains=q)
                | Q(registration_number__icontains=q)
                | Q(temporary_id__icontains=q)
            )
        return render(request, 'school_modules/reinscription_ancien.html', {
            'step': 1,
            'query': q,
            'students': qs[:60],
        })

    # Étape 2/2 : fiche complète pré-remplie
    student = get_object_or_404(
        Student._base_manager.select_related('admission_student', 'ac_session', 'semester'),
        pk=student_id,
    )
    adm = student.admission_student
    ext, _ = StudentExtendedProfile.objects.get_or_create(student=student)

    # Découpage Nom / Prénoms et Date de naissance
    parts = (adm.name or '').strip().split(' ', 1)
    nom_initial = parts[0] if parts else ''
    prenoms_initial = parts[1] if len(parts) > 1 else ''
    dob = getattr(adm, 'date_of_birth', None)

    if request.method == 'POST':
        nom = (request.POST.get('nom') or '').strip().upper()
        prenoms = (request.POST.get('prenoms') or '').strip().upper()
        full_name = f"{nom} {prenoms}".strip() or adm.name

        jour = (request.POST.get('jour') or '').strip()
        mois = (request.POST.get('mois') or '').strip()
        annee = (request.POST.get('annee') or '').strip()
        if jour and mois and annee:
            try:
                adm.date_of_birth = date(int(annee), int(mois), int(jour))
            except ValueError:
                pass

        adm.name = full_name
        sexe = request.POST.get('idsexe') or ''
        if sexe in ('M', 'F', 'male', 'female'):
            adm.gender = 'male' if sexe in ('M', 'male') else 'female'
        if request.POST.get('nom_pere') is not None:
            adm.fathers_name = (request.POST.get('nom_pere') or '').strip().upper() or adm.fathers_name
        if request.POST.get('nom_mere') is not None:
            adm.mothers_name = (request.POST.get('nom_mere') or '').strip().upper() or adm.mothers_name

        commune = (request.POST.get('idcommune') or '').strip().upper()
        quartier = (request.POST.get('idquartier') or '').strip().upper()
        if commune or quartier:
            addr = f"{commune} {quartier}".strip()
            adm.current_address = addr
            adm.permanent_address = addr

        # Niveau actuel -> Department
        niveau_actuel = (request.POST.get('libelleniveau') or '').strip()
        if niveau_actuel:
            dept = Department.objects.filter(name__iexact=niveau_actuel).first()
            if dept:
                adm.choosen_department = dept
                adm.department_choice = dept

        whatsapp_raw = (request.POST.get('telephonewh') or '').strip()
        contact_corresp = (
            request.POST.get('contact_tuteur')
            or request.POST.get('contact_pere')
            or request.POST.get('contact_mere')
            or whatsapp_raw
            or student.guardian_mobile
            or ''
        ).strip()
        if contact_corresp:
            adm.guardian_mobile_number = contact_corresp[:11]
            student.guardian_mobile = contact_corresp[:11]

        adm.admitted = True
        adm.save()

        # Mise à jour Student (réinscription active + année scolaire cible)
        matricule = (request.POST.get('matricule') or '').strip().upper()
        if matricule:
            student.registration_number = matricule
        target_session_id = request.POST.get('ac_session')
        if target_session_id:
            student.ac_session_id = target_session_id
        student.is_dropped = False
        student.is_alumni = False
        student.save()

        # Mise à jour StudentExtendedProfile
        ext.lieu_naissance = (request.POST.get('lieunaiss') or ext.lieu_naissance or '').strip().upper()
        ext.nationalite = (request.POST.get('idnationalite') or ext.nationalite or 'IVOIRIENNE').strip().upper()
        ext.commune = commune or ext.commune
        ext.quartier = quartier or ext.quartier
        ext.maladie_chronique = (request.POST.get('maladie') or 'NEANT').strip().upper()
        ext.handicap = (request.POST.get('idhandicap') or 'NON').strip().upper()
        ext.etablissement_anterieur = (request.POST.get('etab_passe') or ext.etablissement_anterieur or '').strip().upper()
        ext.classe_anterieure = (request.POST.get('libelleniveau2') or ext.niveau_label or ext.classe_anterieure or '').strip()
        moy_passee = (request.POST.get('moy_passee') or '').strip().replace(',', '.')
        if moy_passee:
            try:
                ext.moyenne_passee = float(moy_passee)
            except ValueError:
                pass
        ext.statut_affecte = (request.POST.get('libellestatut_affecte') or ext.statut_affecte or 'Non Affecté').strip()
        if niveau_actuel:
            ext.niveau_label = niveau_actuel
        ext.classe_indice = (request.POST.get('libelleindice') or ext.classe_indice or '').strip()
        ext.lv2 = (request.POST.get('idlv2') or '').strip()
        ext.regime_bourse = (request.POST.get('regime') or ext.regime_bourse or 'Non Boursier').strip()
        ext.statut_orphelin = (request.POST.get('idorphelin') or 'NON').strip()
        ext.correspondant_type = (request.POST.get('idtypeparent') or 'PERE').strip()

        ext.profession_pere = (request.POST.get('profession_pere') or '').strip().upper()
        ext.lieu_service_pere = (request.POST.get('lieuservice_pere') or '').strip().upper()
        ext.contact_pere = (request.POST.get('contact_pere') or '').strip()

        ext.profession_mere = (request.POST.get('profession_mere') or '').strip().upper()
        ext.lieu_service_mere = (request.POST.get('lieuservice_mere') or '').strip().upper()
        ext.contact_mere = (request.POST.get('contact_mere') or '').strip()

        ext.nom_tuteur = (request.POST.get('nom_tuteur') or '').strip().upper()
        ext.profession_tuteur = (request.POST.get('profession_tuteur') or '').strip().upper()
        ext.lieu_service_tuteur = (request.POST.get('lieuservice_tuteur') or '').strip().upper()
        ext.contact_tuteur = (request.POST.get('contact_tuteur') or '').strip()
        if whatsapp_raw:
            ext.whatsapp_correspondant = f"+225{whatsapp_raw}" if not whatsapp_raw.startswith('+') else whatsapp_raw
        ext.save()

        messages.success(
            request,
            f"Réinscription validée avec succès pour {adm.name} ({ext.niveau_label} {ext.classe_indice}).",
        )
        return redirect('school_modules:reinscription_ancien')

    return render(request, 'school_modules/reinscription_ancien.html', {
        'step': 2,
        'student': student,
        'adm': adm,
        'ext': ext,
        'nom_initial': nom_initial,
        'prenoms_initial': prenoms_initial,
        'dob': dob,
        'sessions': AcademicSession.objects.all().order_by('-year'),
        'quartiers': Quartier.objects.all(),
        'niveaux': niveaux_officiels,
        'indices': indices_classe,
        'series': series_exam,
        'nationalites': nationalites,
        'communes': communes,
    })
