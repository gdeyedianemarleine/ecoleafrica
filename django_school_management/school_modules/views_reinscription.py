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
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from django_school_management.academics.models import AcademicSession, Department
from django_school_management.students.models import Student
from django_school_management.students.enrollment_forms import ALLOWED_DOC_EXTENSIONS, MAX_UPLOAD_SIZE_MB

from .models import (
    AnnualAcademicResult,
    CLASS_INDICES,
    CANONICAL_LEVEL_CHOICES,
    PromotionRuleConfig,
    Quartier,
    ReenrollmentAuditLog,
    ReenrollmentDerogation,
    StudentExtendedProfile,
)
from .services_reinscription import (
    school_alumni,
    PREVIEW_LIMIT,
    ReenrollmentRuleError,
    compute_and_sync_annual_results,
    evaluate_student_reenrollment,
    execute_reenrollment,
    get_active_and_previous_sessions,
    normalize_level_and_serie,
    preview_collective_reenrollment,
    reenrollment_candidates,
)
from .niveaux import parse
from .planning import selected
from .classes_ecole import ChoixClasse, libelle, par_ordre
from .workspace import workspace


def _get_current_institute(request):
    return workspace(request).school


def _alumni(request, institute):
    return workspace(request).limit(school_alumni(institute))


def _can_approve_derogation(space):
    """Le rôle tenu dans l'école sélectionnée décide seul : ni compte technique, ni permission globale."""
    return bool(space.school and space.management and space.enrollment and space.can_edit)


def _can_manage_promotion_rules(space):
    """Toute la direction clôture l'année : chef d'établissement, directeur général et fondateur compris."""
    return _can_approve_derogation(space)


def _known(value, choices):
    """Refuser les valeurs hors liste : un niveau inconnu bloquerait ensuite la réinscription."""
    if value not in dict(choices):
        raise ValidationError('Vérifiez le niveau, la décision et le statut choisis.')
    return value


def canonical_choices(school):
    """Niveaux communs, puis années des formations professionnelles de l’école."""
    from .school_setup import levels_for
    found = [parse(level) for level in levels_for(school)] if school else []
    extra = dict.fromkeys(item.canonical for item in found if item and item.professional)
    return [*CANONICAL_LEVEL_CHOICES, *((level, level) for level in extra)]


def offered_choices(school):
    """Niveaux suivis dans l’école, pour saisir un résultat annuel."""
    from .services_reinscription import normalize_level_and_serie
    from .school_setup import levels_for
    offered = {normalize_level_and_serie(level)[0] for level in levels_for(school)} if school else set()
    return [row for row in canonical_choices(school) if row[0] in offered] or canonical_choices(school)


class DerogationForm(forms.Form):
    derogation_level = forms.ChoiceField()

    def __init__(self, *args, institute=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['derogation_level'].choices = canonical_choices(institute)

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
        qs = _alumni(request, institute).select_related(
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
        _alumni(request, institute).select_related(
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

            request_form = DerogationForm(request.POST, request.FILES, institute=institute)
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
        classe = None
        if target_dept is None and request.POST.get('niveau_label'):
            try:
                classe = ChoixClasse(institute, active_session).lire(
                    request.POST['niveau_label'], request.POST.get('classe_indice'))
            except ValidationError as error:
                form.add_error(None, error)
        elif target_dept is None:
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
        if not classe and classe_indice and classe_indice not in CLASS_INDICES:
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
                    classe=classe,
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
                f"Réinscription validée pour {adm.name} en "
                f"{libelle(new_enr.department.name, classe_indice)} ({active_session}) — Statut : {ev_after.status_label} "
                f"({f'moyenne annuelle {ev_after.mga}/20, ' if ev_after.mga is not None else ''}inscription n° {new_enr.pk})."
            )
            return redirect('school_modules:reinscription_ancien_detail', student_id=student.pk)
        else:
            messages.error(request, 'Réinscription refusée : ' + refusal.message.removeprefix('Réinscription refusée : '))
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
        'choix_classe': ChoixClasse(institute, active_session, ev.niveaux_ouvrables.__contains__),
        'nationalites': nationalites,
        'communes': communes,
        'quartiers': Quartier.objects.all(),
        'canonical_levels': canonical_choices(institute),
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

    space = workspace(request)
    if space.scope is not None and dept_filter_id not in space.scope:
        # Agent limité à certaines classes : il réinscrit une de ses classes à la fois.
        first = space.departments.order_by('name', 'pk').first()
        dept_filter_id = first.pk if first else -1

    execution_report = None

    if request.method == 'POST' and request.POST.get('action') == 'execute_collective':
        selected_ids = request.POST.getlist('student_ids')
        succeeded = []
        refused = []
        tous = ChoixClasse(institute, active_session)

        for raw_sid in selected_ids:
            if not raw_sid.isdecimal() or len(raw_sid) > 18:
                continue
            sid = int(raw_sid)
            st = _alumni(request, institute).select_related('admission_student').filter(pk=sid).first()
            if not st:
                continue
            target_dept_id = request.POST.get(f'target_dept_{sid}') or ''
            target_indice = (request.POST.get(f'target_indice_{sid}') or '').strip()
            target_dept = (
                Department.objects.filter(institute=institute, pk=target_dept_id).first()
                if target_dept_id.isdecimal() and len(target_dept_id) < 19 else None
            )
            classe = None
            if not target_dept and request.POST.get(f'classe_{sid}'):
                level, _, index = request.POST[f'classe_{sid}'].partition('|')
                try:
                    classe = tous.lire(level, index)
                except ValidationError as error:
                    refused.append({'student': st, 'code': 'INVALID_CLASS', 'reason': error.messages[0]})
                    continue
            if target_indice and target_indice not in CLASS_INDICES:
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
                    classe=classe,
                )
                succeeded.append({
                    'student': st,
                    'enrollment': new_enr,
                    'classe': libelle(new_enr.department.name, classe[1] if classe else target_indice),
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

    # Une seule liste de classes par niveau autorisé : classes ouvertes puis prochains indices.
    propositions = {}
    for ev in buckets['admis'] + buckets['redoublants']:
        key = tuple(ev.niveaux_ouvrables)
        if key not in propositions:
            propositions[key] = ChoixClasse(institute, active_session, key.__contains__).propositions()
        ev.classes = propositions[key]
    # Classes de l'année précédente : celles qui avaient des élèves.
    departments = par_ordre(space.departments.filter(
        Q(enrollments__academic_session=previous_session, enrollments__status__in=('approved', 'completed'))
        | Q(pk__in=Student._base_manager.filter(ac_session=previous_session).values(
            'admission_student__choosen_department'))).distinct())
    found = reenrollment_candidates(institute, previous_session, dept_filter_id).count() if previous_session else 0
    if found > PREVIEW_LIMIT:
        messages.warning(request, f'{PREVIEW_LIMIT} élèves affichés sur {found}. Choisissez une classe pour voir les autres.')

    return render(request, 'school_modules/reinscription_collective.html', {
        'active_session': active_session,
        'previous_session': previous_session,
        'departments': departments,
        'selected_department_id': dept_filter_id,
        'buckets': buckets,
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


def _general_rules(request, config):
    """Règles de fin d'année du secondaire général : seuils vides = circulaire n° 3027."""
    weighting = request.POST['annual_weighting']
    if weighting not in dict(PromotionRuleConfig._meta.get_field('annual_weighting').choices):
        raise ValidationError('Choisissez le calcul de la moyenne annuelle.')
    limits = []
    for name in ('council_threshold', 'exclusion_threshold'):
        raw = request.POST.get(name, '').strip().replace(',', '.')
        limits.append(forms.DecimalField(min_value=0, max_value=20, max_digits=4, decimal_places=2).clean(raw)
                      if raw else None)
    config.annual_weighting = weighting
    config.council_threshold, config.exclusion_threshold = limits
    from .secondaire import Rules
    rules = Rules(config.institute, config)
    if not rules.exclusion <= rules.council <= rules.passing:
        raise ValidationError('Respectez l’ordre : seuil d’exclusion, seuil d’avis du conseil, puis seuil d’admission.')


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
                    config.passing_threshold = forms.DecimalField(
                        min_value=0, max_value=20, max_digits=4, decimal_places=2,
                    ).clean((request.POST.get('passing_threshold') or str(config.passing_threshold)).replace(',', '.'))
                    config.max_repeats_per_level = forms.IntegerField(min_value=1, max_value=20).clean(
                        request.POST.get('max_repeats_per_level') or config.max_repeats_per_level)
                except ValidationError:
                    messages.error(request, 'Règles non enregistrées. Indiquez un seuil de 0 à 20, avec deux décimales '
                                            'au plus, et un nombre de redoublements de 1 à 20.')
                    return redirect('school_modules:reinscription_admin')
                config.allow_derogations = request.POST.get('allow_derogations') == 'on'
                config.allow_terminale_repeat = request.POST.get('allow_terminale_repeat') == 'on'
                config.require_orientation_for_exam_classes = (
                    request.POST.get('require_orientation_for_exam_classes') == 'on'
                )
                if 'annual_weighting' in request.POST:
                    try:
                        _general_rules(request, config)
                    except ValidationError as error:
                        messages.error(request, error.messages[0])
                        return redirect('school_modules:reinscription_admin')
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

        if action == 'decide_result':
            if not _can_manage_promotion_rules(workspace(request)):
                raise PermissionDenied("Permission insuffisante.")
            from .secondaire import decide
            try:
                decide(request, institute)
            except ValidationError as error:
                messages.error(request, error.messages[0])
            return redirect(reverse('school_modules:reinscription_admin') + '#decisions')

        if action == 'upsert_result':
            if not _can_manage_promotion_rules(workspace(request)):
                raise PermissionDenied("Permission insuffisante.")
            st = selected(_alumni(request, institute), request.POST.get('student_id'))
            sess_id = request.POST.get('session_id')
            sess = selected(AcademicSession.objects, sess_id) if sess_id else previous_session
            if not sess or st.ac_session_id != sess.pk:
                messages.error(request, "Sélectionnez l’année scolaire du dossier de cet élève.")
                return redirect('school_modules:reinscription_admin')
            known_level, known_serie = normalize_level_and_serie(st.admission_student.choosen_department.name)
            level_code = request.POST.get('level_code') or (
                known_level if known_level in dict(CANONICAL_LEVEL_CHOICES) else '6ème')
            try:
                _known(level_code, canonical_choices(institute))
                if request.POST.get('council_decision'):
                    _known(request.POST['council_decision'], AnnualAcademicResult.COUNCIL_DECISION_CHOICES)
                if request.POST.get('validation_status'):
                    _known(request.POST['validation_status'], AnnualAcademicResult.VALIDATION_STATUS_CHOICES)
                if request.POST.get('exam_mention'):
                    _known(request.POST['exam_mention'], AnnualAcademicResult.MENTIONS)
                if (request.POST.get('oriented_level') or '').strip():
                    _known(request.POST['oriented_level'].strip(), canonical_choices(institute))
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
            from .secondaire import PROPOSALS, Rules, needs_reason, provisional, trace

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
            rules = Rules(institute)
            serie = (request.POST.get('serie') or '').strip().upper()[:20] or obj.serie or known_serie
            changed = obj.mga is None or any(field in marks for field in fields[:3])
            if changed and None not in terms and not request.POST.get('correction_reason', '').strip():
                mga = provisional(terms, rules.weights(level_code, serie, request.POST.get('classe_label')))
            partial = 0 < sum(v is not None for v in terms) < (2 if institute.is_polytechnic else 3)
            if partial and mga is not None and (
                    request.POST.get('council_closed') == 'on' or request.POST.get('validation_status') in (
                        AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED)):
                messages.error(request, 'Un trimestre manque : complétez-le avant de publier la moyenne annuelle.')
                return redirect('school_modules:reinscription_admin')
            was_published = obj.validation_status in (
                AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED
            )
            old_mga, old_decision = obj.mga, obj.council_decision
            if was_published and old_mga != mga and not request.POST.get('correction_reason', '').strip():
                messages.error(request, 'Ce résultat est publié. Indiquez le motif de la correction pour changer la moyenne.')
                return redirect('school_modules:reinscription_admin')

            obj.level_code = level_code
            obj.classe_label = (request.POST.get('classe_label') or obj.classe_label or level_code).strip()[:60]
            obj.serie = serie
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
            proposal = rules.for_result(obj)
            if proposal:
                obj.proposed_decision, obj.proposal_note = proposal.decision, proposal.note
                obj.exam_mention = request.POST.get('exam_mention') or obj.exam_mention or proposal.mention
                if obj.council_decision == AnnualAcademicResult.DECISION_ADMIS and proposal.level and not obj.oriented_level:
                    obj.oriented_level, obj.oriented_serie = proposal.level, obj.oriented_serie or proposal.serie
                reason = request.POST.get('council_reason', '').strip()[:500]
                settled = obj.council_reason and obj.council_decision == old_decision
                if obj.council_closed and obj.mga is not None and not reason and not settled and needs_reason(
                        proposal, obj.council_decision, obj.exam_mention, obj.oriented_serie):
                    messages.error(request, 'Indiquez le motif du conseil : la décision diffère de la proposition calculée '
                                            f'({PROPOSALS[proposal.decision]}).')
                    return redirect('school_modules:reinscription_admin')
                if reason:
                    trace(obj, request.user, obj.council_decision, reason)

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

    students_list = _alumni(request, institute).select_related('admission_student', 'ac_session').order_by('admission_student__name')
    sessions = AcademicSession.objects.all().order_by('-year')

    from .secondaire import Rules, pending, pending_forms

    return render(request, 'school_modules/reinscription_admin.html', {
        'general_rules': Rules(institute),
        'weighting_choices': PromotionRuleConfig._meta.get_field('annual_weighting').choices,
        'mention_choices': AnnualAcademicResult.MENTIONS,
        'pending_results': pending_forms(institute) if institute else [],
        'pending_total': pending(institute).count() if institute else 0,
        'active_session': active_session,
        'previous_session': previous_session,
        'promo_config': config,
        'results': results_qs,
        'derogations': derogations_qs,
        'audits': audits_qs,
        'students_list': students_list,
        'sessions': sessions,
        'canonical_levels': offered_choices(institute),
        'decision_choices': AnnualAcademicResult.COUNCIL_DECISION_CHOICES,
        'validation_choices': AnnualAcademicResult.VALIDATION_STATUS_CHOICES,
        'can_manage_rules': _can_manage_promotion_rules(workspace(request)),
        'can_approve_derogation': _can_approve_derogation(workspace(request)),
    })
