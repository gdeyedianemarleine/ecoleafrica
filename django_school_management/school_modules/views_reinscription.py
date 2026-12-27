"""
Vues métier sécurisées pour la réinscription intelligente des anciens élèves
(individuelle, collective, paramétrage des règles de passage, validation MGA,
dérogations officielles et journal d'audit).
"""

from datetime import date
from decimal import Decimal, InvalidOperation

from django import forms
from django.core.paginator import Paginator
from django.db import transaction
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import FileExtensionValidator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from django_school_management.academics.models import AcademicSession, Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.enrollment_forms import ALLOWED_DOC_EXTENSIONS, MAX_UPLOAD_SIZE_MB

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
from .planning import selected
from .school_setup import configured_classes
from .workspace import workspace


def _get_current_institute(request):
    return workspace(request).school


def _can_approve_derogation(space):
    """Seule la direction de l'école sélectionnée statue : le rôle tenu dans une autre école ne compte pas."""
    user = space.user
    return bool(user.is_superuser or space.role in ('admin', 'director', 'principal')
                or (user.is_staff and space.management)
                or user.has_perm('school_modules.change_reenrollmentderogation'))


def _can_manage_promotion_rules(space):
    user = space.user
    return bool(user.is_superuser or (user.is_staff and space.management)
                or user.has_perm('school_modules.change_promotionruleconfig'))


def _known(value, choices):
    """Refuser les valeurs hors liste : un niveau inconnu bloquerait ensuite la réinscription."""
    if value not in dict(choices):
        raise ValidationError('Vérifiez le niveau, la décision et le statut choisis.')
    return value


class DerogationForm(forms.Form):
    derogation_level = forms.ChoiceField(choices=CANONICAL_LEVEL_CHOICES)
    derogation_reason = forms.CharField(max_length=2000)
    official_reference = forms.CharField(max_length=120, required=False)
    supporting_document = forms.FileField(required=False, validators=[
        FileExtensionValidator(ALLOWED_DOC_EXTENSIONS)])

    def clean_supporting_document(self):
        document = self.cleaned_data.get('supporting_document')
        if document and document.size > MAX_UPLOAD_SIZE_MB * 1024 * 1024:
            raise ValidationError(f'La pièce justificative dépasse {MAX_UPLOAD_SIZE_MB} Mo.')
        return document


PROFILE_FIELDS = {
    'lieunaiss': 'lieu_naissance', 'idnationalite': 'nationalite', 'idcommune': 'commune',
    'idquartier': 'quartier', 'maladie': 'maladie_chronique', 'idhandicap': 'handicap',
    'etab_passe': 'etablissement_anterieur', 'statut_affecte': 'statut_affecte',
    'idlv2': 'lv2', 'regime': 'regime_bourse', 'idorphelin': 'statut_orphelin',
    'idtypeparent': 'correspondant_type', 'telephonewh': 'whatsapp_correspondant',
    'nom_tuteur': 'nom_tuteur',
}
for relation in ('pere', 'mere', 'tuteur'):
    PROFILE_FIELDS[f'profession_{relation}'] = f'profession_{relation}'
    PROFILE_FIELDS[f'lieuservice_{relation}'] = f'lieu_service_{relation}'
    PROFILE_FIELDS[f'contact_{relation}'] = f'contact_{relation}'


class RenewalForm(forms.Form):
    nom = forms.CharField(max_length=100)
    prenoms = forms.CharField(max_length=100, required=False, label='Prénoms')
    date_naissance = forms.DateField(required=False, label='Date de naissance',
                                    widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    idsexe = forms.ChoiceField(required=False, label='Sexe', choices=[('', '—'), ('M', 'Masculin'), ('F', 'Féminin')])
    nom_pere = forms.CharField(max_length=100, required=False, label='Nom du père')
    nom_mere = forms.CharField(max_length=100, required=False, label='Nom de la mère')

    photo = forms.ImageField(required=False, label='Nouvelle photo')

    def __init__(self, data, adm, ext, files):
        name = adm.name.strip().partition(' ')
        initial = dict(nom=name[0], prenoms=name[2], date_naissance=adm.date_of_birth, idsexe=adm.gender,
                       nom_pere=adm.fathers_name, nom_mere=adm.mothers_name)
        initial.update({key: getattr(ext, field) for key, field in PROFILE_FIELDS.items()})
        languages = {key.upper(): key for key, _ in StudentExtendedProfile.LV2_CHOICES}
        initial['idlv2'] = languages.get(ext.lv2.upper(), ext.lv2)
        if data is not None:
            values = {**initial, **data.dict()}
            for key, alias in [('statut_affecte', 'libellestatut_affecte'), ('telephonewh', 'whatsapp_correspondant')]:
                if alias in data and key not in data:
                    values[key] = data[alias]
            if any(data.get(k) for k in ('annee', 'mois', 'jour')):
                values['date_naissance'] = '-'.join(data.get(k, '') for k in ('annee', 'mois', 'jour'))
            values['idlv2'] = languages.get(values['idlv2'].upper(), values['idlv2'])
            data = values
        super().__init__(data, files=files or None, initial=initial)
        labels = {
            'lieunaiss': 'Lieu de naissance', 'idnationalite': 'Nationalité', 'idcommune': 'Commune',
            'idquartier': 'Quartier', 'maladie': 'Maladie chronique', 'idhandicap': 'Handicap',
            'etab_passe': 'Établissement antérieur', 'statut_affecte': 'Statut d’affectation',
            'idlv2': 'Langue vivante 2', 'regime': 'Bourse', 'idorphelin': 'Orphelin',
            'idtypeparent': 'Correspondant', 'telephonewh': 'WhatsApp du correspondant',
            'nom_tuteur': 'Nom du tuteur',
        }
        for key, field in PROFILE_FIELDS.items():
            label = labels.get(key) or {'profession': 'Profession', 'lieuservice': 'Lieu de service',
                                        'contact': 'Contact'}[key.split('_')[0]]
            self.fields[key] = StudentExtendedProfile._meta.get_field(field).formfield(label=label)
        self.fields['idnationalite'] = forms.CharField(label='Nationalité', max_length=50)
        for key, field in self.fields.items():
            field.widget.attrs['class'] = 'form-control'
            if key in ('idquartier', 'idcommune', 'idnationalite'):
                field.widget.attrs['list'] = key + '-options'

    def clean(self):
        values = super().clean()
        name = f"{values.get('nom', '')} {values.get('prenoms', '')}".strip().upper()
        if len(name) > 100:
            self.add_error('nom', 'Le nom complet est limité à 100 caractères.')
        if values.get('date_naissance') and values['date_naissance'] > date.today():
            self.add_error('date_naissance', 'La date de naissance doit être passée.')
        return values


# Les imports historiques conservent parfois série et division dans le niveau
# (6ème B, 6e1, 2nde C 2, 2de AB, Seconde A). Un numéro seul ne suffit pas.
_ASSIGNMENT_LEVEL = (
    r'^\s*(6\s*[eèé](me)?|sixi[eèé]me|2\s*(nde|de|[eèé](me)?)|seconde)'
    r'[ _-]*([a-z]{1,2})?[ _-]*([0-9]+|[a-z])?\s*(·.*)?$'
)


@login_required
@require_safe
@never_cache
def nouveaux_affectes_view(request):
    from django_school_management.students.enrollment_views import enrollment_queryset
    space = workspace(request)
    if not space.school or not space.enrollment:
        raise PermissionDenied
    session = space.session
    query = (request.GET.get('q') or request.GET.get('nom') or '').strip()[:100]
    context = {'query': query, 'session': session, 'can_create': space.can_create, 'can_edit': space.can_edit}
    if session:
        # Toutes les conditions portent sur la même inscription annuelle.
        annual = enrollment_queryset(request).filter(academic_session=session).exclude(status='rejected')
        dossiers = annual.filter(enrollment_type='new', level__iregex=_ASSIGNMENT_LEVEL, assigned_status='Y')
        students = space.current_students.filter(
            extended_profile__statut_affecte='Affecté', extended_profile__est_redoublant=False,
        ).filter(
            Q(extended_profile__niveau_label__iregex=_ASSIGNMENT_LEVEL)
            | Q(extended_profile__niveau_label__regex=r'^\s*$',
                admission_student__choosen_department__name__iregex=_ASSIGNMENT_LEVEL)
        ).exclude(pk__in=annual.filter(student__isnull=False).values('student_id'))
        if query:
            dossiers = dossiers.filter(Q(full_name__icontains=query) | Q(matricule__icontains=query))
            students = students.filter(Q(admission_student__name__icontains=query)
                                       | Q(registration_number__icontains=query) | Q(temporary_id__icontains=query))
        context['dossiers'] = Paginator(
            dossiers.select_related('department').order_by('full_name', 'pk'), 30,
        ).get_page(request.GET.get('page'))
        context['students'] = Paginator(
            students.order_by('admission_student__name', 'pk'), 30,
        ).get_page(request.GET.get('local'))
    return render(request, 'school_modules/nouveaux_affectes.html', context)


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
        q = (request.GET.get('q') or request.GET.get('nom') or '').strip()[:100]
        qs = school_alumni(institute).select_related(
            'admission_student', 'admission_student__choosen_department',
            'ac_session', 'semester', 'extended_profile'
        ).order_by('-id')

        if q:
            qs = qs.filter(
                Q(admission_student__name__icontains=q)
                | Q(registration_number__icontains=q)
                | Q(temporary_id__icontains=q)
                | Q(enrollments__institute=institute, enrollments__matricule__icontains=q)
                | Q(roll__icontains=q)
                | (Q(pk=int(q)) if q.isdecimal() and len(q) < 19 else Q())
            ).distinct()

        student_rows = []
        page = Paginator(qs, 50).get_page(request.GET.get('page'))
        for st in page:
            ev = evaluate_student_reenrollment(
                student=st,
                institute=institute,
                target_session=active_session,
                previous_session=previous_session,
            )
            student_rows.append({'student': st, 'ev': ev})

        return render(request, 'school_modules/reinscription_ancien.html', {
            'step': 1, 'page': page,
            'query': q,
            'student_rows': student_rows,
            'active_session': active_session,
            'previous_session': previous_session,
            'promo_config': config,
            'can_manage_rules': _can_manage_promotion_rules(workspace(request)),
        })

    # ── ÉTAPE 2/2 : Fiche récapitulative automatique & Validation sécurisée ──
    student = get_object_or_404(
        school_alumni(institute).select_related(
            'admission_student', 'admission_student__choosen_department', 'ac_session', 'semester'
        ),
        pk=student_id,
    )
    adm = student.admission_student
    ext = getattr(student, 'extended_profile', None) or StudentExtendedProfile(student=student)
    form = RenewalForm(request.POST if request.method == 'POST' else None, adm, ext, request.FILES)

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

            request_form = DerogationForm(request.POST, request.FILES)
            if not previous_session or not active_session:
                messages.error(request, "L’année scolaire précédente n’est pas configurée.")
                return redirect('school_modules:reinscription_ancien_detail', student_id=student.pk)
            if not request_form.is_valid():
                messages.error(
                    request, 'Indiquez le niveau demandé et le motif, une référence de 120 caractères au plus '
                    f'et une pièce {", ".join(ALLOWED_DOC_EXTENSIONS)} de {MAX_UPLOAD_SIZE_MB} Mo au plus.')
                return redirect('school_modules:reinscription_ancien_detail', student_id=student.pk)

            ReenrollmentDerogation.objects.create(
                institute=institute,
                student=student,
                from_session=previous_session,
                to_session=active_session,
                annual_result=ev.annual_result,
                from_level=ev.previous_level or '',
                requested_level=request_form.cleaned_data['derogation_level'],
                reason=request_form.cleaned_data['derogation_reason'],
                official_reference=request_form.cleaned_data['official_reference'],
                supporting_document=request_form.cleaned_data['supporting_document'],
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
        target_dept = Department.objects.filter(institute=institute, pk=dept_id).first() if dept_id and dept_id.isdecimal() and len(dept_id) < 19 else None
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

        classe_indice = (request.POST.get('classe_indice') or request.POST.get('libelleindice') or '').strip()
        if configured_classes(institute):
            classe_indice = ''
        elif classe_indice and classe_indice not in CLASS_INDICES:
            form.add_error(None, 'Indice de classe invalide.')

    if request.method == 'POST' and form.is_valid():
        values = form.cleaned_data
        adm.name = f"{values['nom']} {values['prenoms']}".strip().upper()
        adm.date_of_birth = values['date_naissance']
        adm.gender = values['idsexe']
        if values['photo']:
            adm.photo = values['photo']
        adm.fathers_name = values['nom_pere']
        adm.mothers_name = values['nom_mere']
        if values['idcommune'] or values['idquartier']:
            adm.current_address = f"{values['idcommune']} {values['idquartier']}".strip()
        extra_profile = {field: values[key] for key, field in PROFILE_FIELDS.items()}

        refusal = None
        with transaction.atomic():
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
            except ReenrollmentRuleError as exc:
                # Ne pas laisser l'erreur sortir : elle annulerait la trace du refus au journal.
                refusal = exc
            else:
                # Sauvegarder les infos civiles mises à jour uniquement après validation atomique
                adm.save(update_fields=[
                    'name', 'date_of_birth', 'gender', 'fathers_name',
                    'mothers_name', 'current_address', 'photo'
                ])
        if refusal is None:
            messages.success(
                request,
                f"Réinscription validée pour {adm.name} en {target_dept.name} "
                f"{classe_indice} ({active_session}) — Statut : {ev_after.status_label} "
                f"(MGA {ev_after.mga}/20, N° inscription #{new_enr.pk})."
            )
            return redirect('school_modules:reinscription_ancien_detail', student_id=student.pk)
        else:
            messages.error(request, f"Réinscription refusée ({refusal.code}) : {refusal.message}")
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
        'step': 2, 'form': form,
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
        'can_manage_rules': _can_manage_promotion_rules(workspace(request)),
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
    dept_filter_id = int(dept_filter) if dept_filter.isdecimal() and len(dept_filter) < 19 else None

    execution_report = None

    if request.method == 'POST' and request.POST.get('action') == 'execute_collective':
        selected_ids = request.POST.getlist('student_ids')
        succeeded = []
        refused = []

        for raw_sid in selected_ids:
            if not raw_sid.isdecimal() or len(raw_sid) > 18:
                continue
            sid = int(raw_sid)
            st = school_alumni(institute).select_related('admission_student').filter(pk=sid).first()
            if not st:
                continue
            target_dept_id = request.POST.get(f'target_dept_{sid}') or ''
            target_indice = (request.POST.get(f'target_indice_{sid}') or '').strip()
            target_dept = (
                Department.objects.filter(institute=institute, pk=target_dept_id).first()
                if target_dept_id.isdecimal() and len(target_dept_id) < 19 else None
            )
            if configured_classes(institute):
                target_indice = ''
            elif target_indice and target_indice not in CLASS_INDICES:
                refused.append({'student': st, 'code': 'INVALID_INDEX', 'reason': 'Indice de classe invalide.'})
                continue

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


@transaction.atomic
def _decide_derogation(request, institute, action):
    if not _can_approve_derogation(workspace(request)):
        raise PermissionDenied("Seule la direction habilitée peut statuer sur une dérogation.")
    derog = selected(ReenrollmentDerogation.objects.select_for_update().filter(institute=institute),
                     request.POST.get('derogation_id'))
    if derog.status != ReenrollmentDerogation.STATUS_PENDING:
        messages.warning(request, 'Cette dérogation a déjà fait l’objet d’une décision.')
        return redirect('school_modules:reinscription_admin')
    if action == 'approve_derogation' and derog.requested_by_id == request.user.pk:
        messages.error(request, 'Une autre personne de la direction doit approuver votre demande.')
        return redirect('school_modules:reinscription_admin')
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
            if not _can_manage_promotion_rules(workspace(request)):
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
            if not _can_manage_promotion_rules(workspace(request)):
                raise PermissionDenied("Permission insuffisante.")
            sess_id = request.POST.get('session_id')
            sess = selected(AcademicSession.objects, sess_id) if sess_id else previous_session
            auto_publish = request.POST.get('auto_publish') == 'on'
            if institute and sess:
                synced = compute_and_sync_annual_results(
                    institute=institute,
                    academic_session=sess,
                    user=request.user,
                    publish=auto_publish,
                )
                messages.success(
                    request,
                    f"{len(synced)} résultat(s) annuel(s) synchronisé(s) pour {sess} "
                    f"({'publiés & conseil clôturé' if auto_publish else 'en brouillon provisoire'}). "
                    "Les résultats corrigés, déjà publiés ou saisis sans notes sont conservés."
                )
            return redirect('school_modules:reinscription_admin')

        if action == 'upsert_result':
            if not _can_manage_promotion_rules(workspace(request)):
                raise PermissionDenied("Permission insuffisante.")
            st = selected(school_alumni(institute), request.POST.get('student_id'))
            sess_id = request.POST.get('session_id')
            sess = selected(AcademicSession.objects, sess_id) if sess_id else previous_session
            if not sess or st.ac_session_id != sess.pk:
                messages.error(request, "Sélectionnez l’année scolaire du dossier de cet élève.")
                return redirect('school_modules:reinscription_admin')
            level_code = request.POST.get('level_code') or '6ème'
            try:
                _known(level_code, CANONICAL_LEVEL_CHOICES)
                if request.POST.get('council_decision'):
                    _known(request.POST['council_decision'], AnnualAcademicResult.COUNCIL_DECISION_CHOICES)
                if request.POST.get('validation_status'):
                    _known(request.POST['validation_status'], AnnualAcademicResult.VALIDATION_STATUS_CHOICES)
                if (request.POST.get('oriented_level') or '').strip():
                    _known(request.POST['oriented_level'].strip(), CANONICAL_LEVEL_CHOICES)
            except ValidationError as error:
                messages.error(request, error.messages[0])
                return redirect('school_modules:reinscription_admin')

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
            obj.classe_label = (request.POST.get('classe_label') or obj.classe_label or level_code).strip()[:60]
            obj.serie = (request.POST.get('serie') or '').strip().upper()[:20]
            obj.mga = mga
            for field in ('annual_rank', 'class_size'):
                number = request.POST.get(field, '')
                if number.isdecimal() and len(number) < 6:
                    setattr(obj, field, int(number))
            obj.council_decision = request.POST.get('council_decision') or obj.council_decision
            obj.council_closed = request.POST.get('council_closed') == 'on'
            obj.orientation_approved = request.POST.get('orientation_approved') == 'on'
            obj.oriented_level = (request.POST.get('oriented_level') or '').strip()
            obj.oriented_serie = (request.POST.get('oriented_serie') or '').strip().upper()[:20]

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
            return _decide_derogation(request, institute, action)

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
        'can_manage_rules': _can_manage_promotion_rules(workspace(request)),
        'can_approve_derogation': _can_approve_derogation(workspace(request)),
    })
