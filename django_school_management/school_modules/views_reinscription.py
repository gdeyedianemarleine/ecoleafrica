"""
Vues métier sécurisées pour la réinscription intelligente des anciens élèves
(individuelle, collective, paramétrage des règles de passage, validation MGA,
dérogations officielles et journal d'audit).
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Enrollment, Student

from .models import (
    AnnualAcademicResult,
    CANONICAL_LEVEL_CHOICES,
    PromotionRuleConfig,
    Quartier,
    ReenrollmentAuditLog,
    ReenrollmentDerogation,
    StudentExtendedProfile,
)
from .services_reinscription import (
    school_alumni,
    ReenrollmentRuleError,
    compute_and_sync_annual_results,
    evaluate_student_reenrollment,
    execute_reenrollment,
    get_active_and_previous_sessions,
    normalize_level_and_serie,
    preview_collective_reenrollment,
)
from .views_stats_inscription import CLASS_INDICES
from .school_setup import configured_classes


def _get_current_institute(request):
    from .workspace import workspace
    return workspace(request).school


def _can_approve_derogation(user):
    """Seul un super-administrateur ou un Chef d'établissement habilité peut approuver une dérogation."""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff:
        return True
    role = getattr(user, 'requested_role', '') or ''
    if role in ('admin', 'director', 'principal'):
        return True
    return user.has_perm('school_modules.change_reenrollmentderogation')


def _can_manage_promotion_rules(user):
    if not user or not user.is_authenticated:
        return False
    return user.is_superuser or user.is_staff or user.has_perm('school_modules.change_promotionruleconfig')


@login_required
def reinscription_ancien_view(request, student_id=None):
    """
    Réinscription intelligente d'un ancien élève basée sur la MGA officielle.
    - Étape 1/2 : recherche instantanée par matricule national, matricule interne, nom ou prénom
      avec affichage automatique du statut (ADMIS / REDOUBLANT / EN ATTENTE / FIN DE CYCLE).
    - Étape 2/2 : fiche complète avec carte des résultats annuels en lecture seule,
      présélection automatique du niveau autorisé, classes compatibles filtrées,
      recalcul intégral côté serveur lors du POST (anti-contournement).
    """
    institute = _get_current_institute(request)
    active_session, previous_session = get_active_and_previous_sessions(institute)
    config = PromotionRuleConfig.for_institute(institute) if institute else None

    nationalites = [
        'IVOIRIENNE', 'BURKINABE', 'MALIENNE', 'BENINOISE', 'GUINEENNE',
        'TOGOLAISE', 'GHANEENNE', 'SENEGALAISE', 'NIGERIANE', 'NIGERIENNE',
        'FRANCAISE', 'LIBANAISE', 'LIBERIENNE', 'MAURITANIENNE', 'AUTRE',
    ]
    communes = [
        'ABOBO', 'ANYAMA', 'COCODY', 'YOPOUGON', 'ADJAME', 'PLATEAU',
        'MARCORY', 'KOUMASSI', 'PORT-BOUET', 'TREICHVILLE', 'AUTRE',
    ]

    # ── ÉTAPE 1/2 : Recherche instantanée d'anciens élèves ──
    if student_id is None:
        q = (request.GET.get('q') or '').strip()
        qs = school_alumni(institute).select_related(
            'admission_student', 'admission_student__choosen_department',
            'ac_session', 'semester', 'extended_profile'
        ).order_by('-id')

        if q:
            qs = qs.filter(
                Q(admission_student__name__icontains=q)
                | Q(registration_number__icontains=q)
                | Q(temporary_id__icontains=q)
                | Q(enrollments__matricule__icontains=q)
            ).distinct()

        student_rows = []
        for st in qs[:50]:
            ev = evaluate_student_reenrollment(
                student=st,
                institute=institute,
                target_session=active_session,
                previous_session=previous_session,
            )
            student_rows.append({'student': st, 'ev': ev})

        return render(request, 'school_modules/reinscription_ancien.html', {
            'step': 1,
            'query': q,
            'student_rows': student_rows,
            'active_session': active_session,
            'previous_session': previous_session,
            'promo_config': config,
            'can_manage_rules': _can_manage_promotion_rules(request.user),
        })

    # ── ÉTAPE 2/2 : Fiche récapitulative automatique & Validation sécurisée ──
    student = get_object_or_404(
        school_alumni(institute).select_related(
            'admission_student', 'admission_student__choosen_department', 'ac_session', 'semester'
        ),
        pk=student_id,
    )
    adm = student.admission_student
    ext, _ = StudentExtendedProfile.objects.get_or_create(student=student)

    ev = evaluate_student_reenrollment(
        student=student,
        institute=institute,
        target_session=active_session,
        previous_session=previous_session,
    )

    if request.method == 'POST':
        action = request.POST.get('action') or 'reenroll'

        # Circuit distinct de demande de dérogation officielle (si activé par l'établissement)
        if action == 'request_derogation':
            if not config or not config.allow_derogations:
                messages.error(
                    request,
                    "Les demandes de dérogation sont désactivées dans la configuration de cet établissement."
                )
                return redirect('school_modules:reinscription_ancien_detail', student_id=student.pk)

            requested_level = (request.POST.get('derogation_level') or '').strip()
            reason = (request.POST.get('derogation_reason') or '').strip()
            official_ref = (request.POST.get('official_reference') or '').strip()
            supporting_doc = request.FILES.get('supporting_document')

            if not requested_level or not reason:
                messages.error(request, "Veuillez indiquer le niveau demandé et le motif détaillé de la dérogation.")
                return redirect('school_modules:reinscription_ancien_detail', student_id=student.pk)

            ReenrollmentDerogation.objects.create(
                institute=institute,
                student=student,
                from_session=previous_session,
                to_session=active_session,
                annual_result=ev.annual_result,
                from_level=ev.previous_level or '',
                requested_level=requested_level,
                reason=reason,
                official_reference=official_ref,
                supporting_document=supporting_doc,
                status=ReenrollmentDerogation.STATUS_PENDING,
                requested_by=request.user,
            )
            messages.info(
                request,
                "Demande de dérogation enregistrée et transmise à la direction pour approbation. "
                "La moyenne générale annuelle originale reste inchangée."
            )
            return redirect('school_modules:reinscription_ancien_detail', student_id=student.pk)

        # Réinscription officielle (le backend ignore toute MGA/statut envoyé par le navigateur)
        dept_id = request.POST.get('target_department_id')
        target_dept = Department.objects.filter(institute=institute, pk=dept_id).first() if dept_id else None
        if target_dept is None:
            # Formulaire de référence : le niveau demandé est envoyé via libelleniveau (+ indice)
            # et est résolu strictement parmi les classes compatibles de l'évaluation.
            requested_level = (request.POST.get('libelleniveau') or '').strip()
            if requested_level:
                req_lvl, _ = normalize_level_and_serie(requested_level)
                for cap in ev.compatible_departments:
                    d_lvl, _ = normalize_level_and_serie(cap['department'].name)
                    if d_lvl == req_lvl:
                        target_dept = cap['department']
                        break

        # Préparer les mises à jour administratives autorisées (hors résultats scolaires qui restent en lecture seule)
        nom = (request.POST.get('nom') or '').strip().upper()
        prenoms = (request.POST.get('prenoms') or '').strip().upper()
        if nom or prenoms:
            adm.name = f"{nom} {prenoms}".strip()

        jour = (request.POST.get('jour') or '').strip()
        mois = (request.POST.get('mois') or '').strip()
        annee = (request.POST.get('annee') or '').strip()
        if jour and mois and annee:
            try:
                adm.date_of_birth = date(int(annee), int(mois), int(jour))
            except ValueError:
                pass

        sexe = request.POST.get('idsexe') or ''
        if sexe in ('M', 'F', 'male', 'female'):
            adm.gender = 'M' if sexe in ('M', 'male') else 'F'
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
        if request.FILES.get('photo'):
            adm.photo = request.FILES['photo']

        extra_profile = {
            'lieu_naissance': (request.POST.get('lieunaiss') or '').strip().upper() or ext.lieu_naissance,
            'nationalite': (request.POST.get('idnationalite') or '').strip().upper() or ext.nationalite,
            'lv2': (request.POST.get('idlv2') or '').strip() or ext.lv2,
            'regime_bourse': (request.POST.get('regime') or '').strip() or ext.regime_bourse,
            'statut_affecte': (request.POST.get('libellestatut_affecte') or '').strip() or ext.statut_affecte,
            'quartier': quartier or ext.quartier,
            'etablissement_anterieur': (request.POST.get('etab_passe') or '').strip() or ext.etablissement_anterieur,
            'maladie_chronique': (request.POST.get('maladie') or '').strip() or ext.maladie_chronique,
            'handicap': (request.POST.get('idhandicap') or '').strip() or ext.handicap,
            'statut_orphelin': (request.POST.get('idorphelin') or '').strip() or ext.statut_orphelin,
            'correspondant_type': (request.POST.get('idtypeparent') or '').strip() or ext.correspondant_type,
            'whatsapp_correspondant': (request.POST.get('telephonewh') or '').strip() or ext.whatsapp_correspondant,
            'contact_pere': (request.POST.get('contact_pere') or '').strip() or ext.contact_pere,
            'contact_mere': (request.POST.get('contact_mere') or '').strip() or ext.contact_mere,
            'nom_tuteur': (request.POST.get('nom_tuteur') or '').strip().upper() or ext.nom_tuteur,
            'contact_tuteur': (request.POST.get('contact_tuteur') or '').strip() or ext.contact_tuteur,
        }
        classe_indice = (request.POST.get('libelleindice') or '').strip()

        try:
            new_enr, audit, ev_after = execute_reenrollment(
                student=student,
                institute=institute,
                target_department=target_dept,
                user=request.user,
                classe_indice=classe_indice,
                target_session=active_session,
                previous_session=previous_session,
                extra_profile_data=extra_profile,
                is_collective=False,
            )
            # Sauvegarder les infos civiles mises à jour uniquement après validation atomique
            adm.save(update_fields=[
                'name', 'date_of_birth', 'gender', 'fathers_name',
                'mothers_name', 'current_address', 'permanent_address', 'photo'
            ])
            messages.success(
                request,
                f"Réinscription validée pour {adm.name} en {target_dept.name} "
                f"{classe_indice} ({active_session}) — Statut : {ev_after.status_label} "
                f"(MGA {ev_after.mga}/20, N° inscription #{new_enr.pk})."
            )
            return redirect('school_modules:reinscription_ancien_detail', student_id=student.pk)
        except ReenrollmentRuleError as exc:
            messages.error(request, f"Réinscription refusée ({exc.code}) : {exc.message}")
            # Recharger l'évaluation à jour
            ev = evaluate_student_reenrollment(
                student=student,
                institute=institute,
                target_session=active_session,
                previous_session=previous_session,
            )

    parts = (adm.name or '').strip().split(' ', 1)
    nom_initial = parts[0] if parts else ''
    prenoms_initial = parts[1] if len(parts) > 1 else ''
    dob = getattr(adm, 'date_of_birth', None)

    pending_derogations = ReenrollmentDerogation.objects.filter(
        institute=institute,
        student=student,
        to_session=active_session,
    ).order_by('-created')[:5] if institute else []

    recent_audits = ReenrollmentAuditLog.objects.filter(
        institute=institute,
        student=student,
    ).select_related('performed_by', 'from_session', 'to_session')[:10] if institute else []

    return render(request, 'school_modules/reinscription_ancien.html', {
        'step': 2,
        'student': student,
        'adm': adm,
        'ext': ext,
        'ev': ev,
        'nom_initial': nom_initial,
        'prenoms_initial': prenoms_initial,
        'dob_day': dob.day if dob else '',
        'dob_month': dob.month if dob else '',
        'dob_year': dob.year if dob else '',
        'indices': [] if configured_classes(institute) else CLASS_INDICES,
        'nationalites': nationalites,
        'communes': communes,
        'quartiers': Quartier.objects.all(),
        'canonical_levels': CANONICAL_LEVEL_CHOICES,
        'promo_config': config,
        'pending_derogations': pending_derogations,
        'recent_audits': recent_audits,
        'can_manage_rules': _can_manage_promotion_rules(request.user),
        'days': range(1, 32),
        'months': [
            (1, 'Janvier'), (2, 'Février'), (3, 'Mars'), (4, 'Avril'),
            (5, 'Mai'), (6, 'Juin'), (7, 'Juillet'), (8, 'Août'),
            (9, 'Septembre'), (10, 'Octobre'), (11, 'Novembre'), (12, 'Décembre'),
        ],
        'years': range(date.today().year - 5, 1989, -1),
    })


@login_required
def reinscription_collective_view(request):
    """
    Réinscription collective des anciens élèves :
    - Filtre par niveau/classe de l'année précédente.
    - Séparation automatique en Admis, Redoublants, En attente/Bloqués et Déjà réinscrits.
    - Prévisualisation avant validation.
    - Exécution atomique passant CHAQUE élève par execute_reenrollment() (aucun contournement).
    - Rapport détaillé des réussites et des refus.
    """
    institute = _get_current_institute(request)
    active_session, previous_session = get_active_and_previous_sessions(institute)
    dept_filter = request.GET.get('previous_department') or request.POST.get('previous_department') or ''
    dept_filter_id = int(dept_filter) if str(dept_filter).isdigit() else None

    execution_report = None

    if request.method == 'POST' and request.POST.get('action') == 'execute_collective':
        selected_ids = request.POST.getlist('student_ids')
        succeeded = []
        refused = []

        for raw_sid in selected_ids:
            if not str(raw_sid).isdigit():
                continue
            sid = int(raw_sid)
            st = school_alumni(institute).select_related('admission_student').filter(pk=sid).first()
            if not st:
                continue
            target_dept_id = request.POST.get(f'target_dept_{sid}')
            target_indice = (request.POST.get(f'target_indice_{sid}') or '').strip()
            target_dept = Department.objects.filter(institute=institute, pk=target_dept_id).first() if target_dept_id else None

            try:
                new_enr, audit, ev_done = execute_reenrollment(
                    student=st,
                    institute=institute,
                    target_department=target_dept,
                    user=request.user,
                    classe_indice=target_indice,
                    target_session=active_session,
                    previous_session=previous_session,
                    is_collective=True,
                )
                succeeded.append({
                    'student': st,
                    'enrollment': new_enr,
                    'target_department': target_dept,
                    'classe_indice': target_indice,
                    'status_label': ev_done.status_label,
                    'mga': ev_done.mga,
                })
            except ReenrollmentRuleError as exc:
                refused.append({
                    'student': st,
                    'code': exc.code,
                    'reason': exc.message,
                })

        execution_report = {
            'total_selected': len(selected_ids),
            'succeeded': succeeded,
            'refused': refused,
        }
        if succeeded:
            messages.success(request, f"{len(succeeded)} élève(s) réinscrit(s) avec succès.")
        if refused:
            messages.warning(request, f"{len(refused)} réinscription(s) refusée(s) conformément aux règles métier.")

    buckets = preview_collective_reenrollment(
        institute=institute,
        previous_department_id=dept_filter_id,
        target_session=active_session,
        previous_session=previous_session,
    )

    departments = Department.objects.filter(institute=institute)

    return render(request, 'school_modules/reinscription_collective.html', {
        'active_session': active_session,
        'previous_session': previous_session,
        'departments': departments,
        'selected_department_id': dept_filter_id,
        'buckets': buckets,
        'indices': [] if configured_classes(institute) else CLASS_INDICES,
        'execution_report': execution_report,
        'total_candidates': (
            len(buckets['admis']) + len(buckets['redoublants'])
            + len(buckets['bloques']) + len(buckets['deja_reinscrits'])
        ),
    })


@login_required
def reinscription_admin_view(request):
    """
    Console d'administration des règles de réinscription :
    - Seuil MGA configurable (10/20 par défaut) & options (dérogations, Terminale, examens)
    - Calcul / synchronisation des résultats annuels, validation, clôture du conseil,
      orientation officielle (CM2/3ème) et correction officielle de MGA (versionnée)
    - Circuit d'approbation/rejet des dérogations officielles
    - Journal d'audit complet des réinscriptions (validées, refusées, bloquées)
    """
    institute = _get_current_institute(request)
    active_session, previous_session = get_active_and_previous_sessions(institute)
    config = PromotionRuleConfig.for_institute(institute) if institute else None

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'save_config':
            if not _can_manage_promotion_rules(request.user):
                raise PermissionDenied("Vous n'avez pas la permission de modifier les règles de passage.")
            if config:
                try:
                    seuil = Decimal((request.POST.get('passing_threshold') or '10.00').replace(',', '.'))
                    if Decimal('0') <= seuil <= Decimal('20'):
                        config.passing_threshold = seuil
                except InvalidOperation:
                    pass
                config.allow_derogations = request.POST.get('allow_derogations') == 'on'
                config.allow_terminale_repeat = request.POST.get('allow_terminale_repeat') == 'on'
                config.require_orientation_for_exam_classes = (
                    request.POST.get('require_orientation_for_exam_classes') == 'on'
                )
                try:
                    config.max_repeats_per_level = max(1, int(request.POST.get('max_repeats_per_level') or 2))
                except ValueError:
                    pass
                config.updated_by = request.user
                config.save()
                messages.success(
                    request,
                    f"Règles de passage enregistrées (Seuil MGA : {config.passing_threshold}/20, "
                    f"Dérogations : {'Activées' if config.allow_derogations else 'Désactivées'})."
                )
            return redirect('school_modules:reinscription_admin')

        if action == 'sync_results':
            if not _can_manage_promotion_rules(request.user):
                raise PermissionDenied("Permission insuffisante.")
            sess_id = request.POST.get('session_id')
            sess = AcademicSession.objects.filter(pk=sess_id).first() if sess_id else previous_session
            auto_publish = request.POST.get('auto_publish') == 'on'
            if institute and sess:
                count = compute_and_sync_annual_results(
                    institute=institute,
                    academic_session=sess,
                    user=request.user,
                    publish=auto_publish,
                )
                messages.success(
                    request,
                    f"{count} résultat(s) annuel(s) synchronisé(s) pour {sess} "
                    f"({'publiés & conseil clôturé' if auto_publish else 'en brouillon provisoire'})."
                )
            return redirect('school_modules:reinscription_admin')

        if action == 'upsert_result':
            if not _can_manage_promotion_rules(request.user):
                raise PermissionDenied("Permission insuffisante.")
            st = get_object_or_404(school_alumni(institute), pk=request.POST.get('student_id'))
            sess = AcademicSession.objects.filter(pk=request.POST.get('session_id')).first() or previous_session
            if not sess or st.ac_session_id != sess.pk:
                messages.error(request, "Sélectionnez l’année scolaire du dossier de cet élève.")
                return redirect('school_modules:reinscription_admin')
            level_code = request.POST.get('level_code') or '6ème'

            def _dec(name):
                raw = (request.POST.get(name) or '').strip().replace(',', '.')
                if not raw:
                    return None
                try:
                    return Decimal(raw)
                except InvalidOperation:
                    return None

            from .bulletins import rounded

            fields = ('avg_t1', 'avg_t2', 'avg_t3', 'mga')
            marks = {key: _dec(key) for key in fields if request.POST.get(key)}
            if any(v is None or not v.is_finite() or not 0 <= v <= 20 for v in marks.values()):
                messages.error(request, "Les moyennes doivent être comprises entre 0 et 20.")
                return redirect('school_modules:reinscription_admin')
            obj = AnnualAcademicResult.objects.filter(
                institute=institute, student=st, academic_session=sess,
            ).first() or AnnualAcademicResult(institute=institute, student=st, academic_session=sess)
            for field in fields[:3]:
                if field in marks:
                    setattr(obj, field, rounded(marks[field]))
            terms = (obj.avg_t1, obj.avg_t2, obj.avg_t3)
            mga = marks.get('mga', obj.mga)
            if None not in terms and not request.POST.get('correction_reason', '').strip():
                mga = rounded(sum(terms) / 3)
            was_published = obj.validation_status in (
                AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED
            )
            old_mga = obj.mga

            obj.level_code = level_code
            obj.classe_label = (request.POST.get('classe_label') or obj.classe_label or level_code).strip()
            obj.serie = (request.POST.get('serie') or '').strip().upper()
            obj.mga = mga
            if request.POST.get('annual_rank', '').isdigit():
                obj.annual_rank = int(request.POST['annual_rank'])
            if request.POST.get('class_size', '').isdigit():
                obj.class_size = int(request.POST['class_size'])
            obj.council_decision = request.POST.get('council_decision') or obj.council_decision
            obj.council_closed = request.POST.get('council_closed') == 'on'
            obj.orientation_approved = request.POST.get('orientation_approved') == 'on'
            obj.oriented_level = (request.POST.get('oriented_level') or '').strip()
            obj.oriented_serie = (request.POST.get('oriented_serie') or '').strip().upper()

            req_status = request.POST.get('validation_status') or obj.validation_status
            if was_published and old_mga != mga and request.POST.get('correction_reason'):
                obj.version += 1
                obj.validation_status = AnnualAcademicResult.STATUS_CORRECTED
                obj.correction_reason = request.POST.get('correction_reason', '').strip()
            else:
                obj.validation_status = req_status

            if obj.validation_status in (AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED):
                obj.validated_by = request.user
                obj.validated_at = timezone.now()
            obj.save()
            messages.success(
                request,
                f"Résultat annuel enregistré pour {st.admission_student.name} "
                f"(MGA : {obj.mga}/20, Statut : {obj.get_validation_status_display()}, v{obj.version})."
            )
            return redirect('school_modules:reinscription_admin')

        if action in ('approve_derogation', 'reject_derogation'):
            if not _can_approve_derogation(request.user):
                raise PermissionDenied("Seule la direction habilitée peut statuer sur une dérogation.")
            derog = get_object_or_404(ReenrollmentDerogation, pk=request.POST.get('derogation_id'), institute=institute)
            note = (request.POST.get('review_note') or '').strip()
            derog.status = (
                ReenrollmentDerogation.STATUS_APPROVED
                if action == 'approve_derogation'
                else ReenrollmentDerogation.STATUS_REJECTED
            )
            derog.approved_by = request.user
            derog.approved_at = timezone.now()
            derog.review_note = note
            derog.save()
            messages.success(
                request,
                f"Dérogation #{derog.pk} marquée comme « {derog.get_status_display()} ». "
                "La MGA originale de l'élève n'a pas été modifiée."
            )
            return redirect('school_modules:reinscription_admin')

    results_qs = AnnualAcademicResult.objects.filter(institute=institute).select_related(
        'student__admission_student', 'academic_session', 'validated_by'
    ).order_by('-academic_session__year', 'student__admission_student__name')[:100] if institute else []

    derogations_qs = ReenrollmentDerogation.objects.filter(institute=institute).select_related(
        'student__admission_student', 'requested_by', 'approved_by', 'from_session', 'to_session'
    ).order_by('-created')[:50] if institute else []

    audits_qs = ReenrollmentAuditLog.objects.filter(institute=institute).select_related(
        'student__admission_student', 'performed_by', 'from_session', 'to_session', 'derogation'
    ).order_by('-created')[:100] if institute else []

    students_list = school_alumni(institute).select_related('admission_student', 'ac_session').order_by('admission_student__name')
    sessions = AcademicSession.objects.all().order_by('-year')

    return render(request, 'school_modules/reinscription_admin.html', {
        'active_session': active_session,
        'previous_session': previous_session,
        'promo_config': config,
        'results': results_qs,
        'derogations': derogations_qs,
        'audits': audits_qs,
        'students_list': students_list,
        'sessions': sessions,
        'canonical_levels': CANONICAL_LEVEL_CHOICES,
        'decision_choices': AnnualAcademicResult.COUNCIL_DECISION_CHOICES,
        'validation_choices': AnnualAcademicResult.VALIDATION_STATUS_CHOICES,
        'can_manage_rules': _can_manage_promotion_rules(request.user),
        'can_approve_derogation': _can_approve_derogation(request.user),
    })
