from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse, Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_POST, require_GET
from django.views.generic import ListView, DetailView

from django_school_management.academics.models import (
    AcademicSession, Semester,
)
from django_school_management.school_modules.fee_rules import FEE_FIELDS, current_schedules, level_code, restriction
from django_school_management.school_modules.workspace import workspace

from .models import (
    Enrollment, EnrollmentGuardian, EnrollmentDocument, EnrollmentFee,
    Installment, Student, AdmissionStudent,
)
from .enrollment_forms import (
    EnrollmentIdentityForm, EnrollmentGuardianForm, EnrollmentDocumentForm,
    EnrollmentAcademicForm, EnrollmentFinancialForm, EnrollmentReviewForm,
    EnrollmentSearchForm, DuplicateCheckForm,
)

ENROLLMENT_STEPS = [
    ('identity', 'Informations élève'),
    ('guardians', 'Responsables légaux'),
    ('documents', 'Pièces justificatives'),
    ('academic', 'Affectation scolaire'),
    ('financial', 'Informations financières'),
    ('review', 'Récapitulatif'),
]


def _enrollment_space(request, permission='read'):
    space = workspace(request)
    if not space.school or not space.enrollment:
        raise PermissionDenied
    allowed = {
        'read': True, 'create': space.can_create, 'edit': space.can_edit,
        'delete': not space.permissions or space.permissions.can_delete,
        'approve': space.allows('inscription', 'validate'),
        'export': space.can_export, 'print': space.can_print,
    }
    if not allowed[permission]:
        raise PermissionDenied
    return space


def enrollment_queryset(request, permission='read'):
    space = _enrollment_space(request, permission)
    school = space.school
    return space.limit(Enrollment.objects.filter(
        Q(batch=None) | Q(batch__department__institute=school),
        Q(student=None) | Q(student__admission_student__choosen_department__institute=school),
        Q(admission_student=None) | Q(admission_student__department_choice__institute=school),
        institute=school, department__institute=school,
    ), 'department')


def _draft(request, pk, permission='edit'):
    qs = enrollment_queryset(request, permission)
    if request.method == 'POST':
        qs = qs.select_for_update(of=('self',))
    return get_object_or_404(qs, pk=pk, status='draft')


def _get_active_session(institute):
    if institute and institute.current_session_id:
        return institute.current_session
    return AcademicSession.objects.order_by('-year').first()


def _enrollment_step_context(enrollment, current_step):
    """Return context for the multi-step wizard template."""
    step_index = next(
        (i for i, (slug, _) in enumerate(ENROLLMENT_STEPS) if slug == current_step), 0)
    steps = []
    for i, (slug, label) in enumerate(ENROLLMENT_STEPS):
        steps.append({
            'slug': slug,
            'label': label,
            'index': i,
            'active': i == step_index,
            'completed': i < step_index,
        })
    return steps


@login_required
def enrollment_create(request):
    """
    Entrée du wizard d'inscription multi-étapes.
    Crée un brouillon (draft) et redirige vers l'étape 1.
    """
    space = _enrollment_space(request, 'create')
    if request.method != 'POST':
        # Ouvrir une adresse ne crée rien : le bouton « Nouveau dossier » envoie un formulaire.
        return redirect('students:enrollment_list')
    institute = space.school
    active_session = space.session
    department = space.departments.order_by('name', 'pk').first()
    if not active_session:
        messages.error(request, 'Configurez l’année scolaire avant de commencer.')
        return redirect('students:enrollment_list')
    if not department:
        messages.info(request, 'Première inscription : choisissez le niveau et l’indice, la classe s’ouvrira toute seule.')
        return redirect('school_modules:inscription_complete')

    # Réutiliser un brouillon existant non soumis pour cet utilisateur/établissement/session
    draft = enrollment_queryset(request).filter(
        Q(matricule=None) | Q(matricule=""), full_name="", student=None, admission_student=None,
        institute=institute, created_by=request.user,
        status='draft',
        academic_session=active_session,
    ).order_by('-created').first()

    if not draft:
        with transaction.atomic():
            draft = Enrollment.objects.create(
                department=department,
                institute=institute,
                created_by=request.user,
                academic_session=active_session,
                status='draft',
            )

    return redirect('students:enrollment_step', pk=draft.pk, step='identity')


@login_required
@transaction.atomic
def enrollment_step(request, pk, step):
    """
    Affiche et traite une étape du wizard d'inscription.
    Les données sont enregistrées en brouillon (status=draft) à chaque étape.
    """
    valid_steps = [s[0] for s in ENROLLMENT_STEPS]
    if step not in valid_steps:
        raise Http404('Étape inconnue.')

    enrollment = _draft(request, pk)
    institute = enrollment.institute

    # Formulaire courant selon l'étape
    form = None
    if step == 'identity':
        form = EnrollmentIdentityForm(
            request.POST if request.method == 'POST' else None, instance=enrollment,
            institute=institute, user=request.user)
    elif step == 'academic':
        form = EnrollmentAcademicForm(
            request.POST if request.method == 'POST' else None, instance=enrollment,
            institute=institute, academic_session=enrollment.academic_session, user=request.user)
    elif step == 'financial':
        form = EnrollmentFinancialForm(
            request.POST if request.method == 'POST' else None, instance=enrollment)
    elif step in ('review', 'guardians', 'documents'):
        form = EnrollmentReviewForm(
            request.POST if request.method == 'POST' else None, instance=enrollment)
        form.fields.pop('status')

    if step == 'review' and request.method == 'POST' and (not enrollment.full_name.strip() or not enrollment.level):
        messages.error(request, 'Complétez l’identité et le niveau avant la soumission.')
        return redirect('students:enrollment_step', pk=pk, step='identity')
    if request.method == 'POST' and form.is_valid():
        if step in ('identity', 'academic', 'financial'):
            form.save()
        # Passer à l'étape suivante
        current_index = next(
            (i for i, (s, _) in enumerate(ENROLLMENT_STEPS) if s == step), 0)
        if current_index + 1 < len(ENROLLMENT_STEPS):
            next_step = ENROLLMENT_STEPS[current_index + 1][0]
            return redirect('students:enrollment_step', pk=pk, step=next_step)
        else:
            # Toutes les étapes remplies : soumettre le dossier
            enrollment.status = 'submitted'
            enrollment.save(update_fields=['status', 'matricule'])
            messages.success(
                request,
                f'Dossier {enrollment.matricule or enrollment.pk} soumis avec succès.'
                ' Il est en attente de validation administrative.')
            return redirect('students:enrollment_list')

    context = {
        'enrollment': enrollment,
        'step': step,
        'step_label': next(l for s, l in ENROLLMENT_STEPS if s == step),
        'steps': _enrollment_step_context(enrollment, step),
        'form': form,
        'institute': institute,
        'guardians': enrollment.guardians.all(),
        'documents': enrollment.documents.all(),
        'guardian_form': EnrollmentGuardianForm(),
        'document_form': EnrollmentDocumentForm(),
        'previous_step': _previous_step(step),
        'next_step': _next_step(step),
    }
    return render(request, 'students/enrollment_step.html', context)


def _previous_step(step):
    idx = next((i for i, (s, _) in enumerate(ENROLLMENT_STEPS) if s == step), 0)
    return ENROLLMENT_STEPS[idx - 1][0] if idx > 0 else None


def _next_step(step):
    idx = next((i for i, (s, _) in enumerate(ENROLLMENT_STEPS) if s == step), 0)
    return ENROLLMENT_STEPS[idx + 1][0] if idx + 1 < len(ENROLLMENT_STEPS) else None


@login_required
@require_POST
@transaction.atomic
def enrollment_add_guardian(request, pk):
    """Ajoute un responsable légal via AJAX."""
    enrollment = _draft(request, pk)
    form = EnrollmentGuardianForm(request.POST)
    if form.is_valid():
        guardian = form.save(commit=False)
        guardian.enrollment = enrollment
        if guardian.is_primary:
            enrollment.guardians.filter(is_primary=True).update(is_primary=False)
        guardian.save()
        return JsonResponse({'status': 'ok', 'id': guardian.pk,
                             'name': guardian.full_name,
                             'relation': guardian.get_relation_display()})
    return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)


@login_required
@require_POST
@transaction.atomic
def enrollment_remove_guardian(request, pk, guardian_pk):
    """Supprime un responsable légal."""
    enrollment = _draft(request, pk, 'delete')
    guardian = get_object_or_404(
        EnrollmentGuardian, pk=guardian_pk, enrollment=enrollment)
    guardian.delete()
    return JsonResponse({'status': 'ok'})


@login_required
@require_POST
@transaction.atomic
def enrollment_upload_document(request, pk):
    """Télécharge une pièce justificative via AJAX."""
    enrollment = _draft(request, pk)
    form = EnrollmentDocumentForm(request.POST, request.FILES)
    if form.is_valid():
        document = form.save(commit=False)
        document.enrollment = enrollment
        document.save()
        return JsonResponse({
            'status': 'ok', 'id': document.pk,
            'type': document.get_document_type_display(),
            'url': document.file.url,
        })
    return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)


@login_required
@require_POST
@transaction.atomic
def enrollment_remove_document(request, pk, document_pk):
    """Supprime une pièce justificative."""
    enrollment = _draft(request, pk, 'delete')
    document = get_object_or_404(
        EnrollmentDocument, pk=document_pk, enrollment=enrollment)
    document.file.delete(save=False)
    document.delete()
    return JsonResponse({'status': 'ok'})


@login_required
@require_GET
def enrollment_check_duplicate(request):
    """
    Vérifie si un élève avec le même nom, date de naissance et téléphone
    existe déjà (détection de doublon).
    """
    space = _enrollment_space(request)
    form = DuplicateCheckForm(request.GET)
    if not form.is_valid():
        return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)

    full_name = form.cleaned_data['full_name']
    dob = form.cleaned_data['date_of_birth']
    phone = form.cleaned_data['phone']

    students = space.students.filter(
        admission_student__name__iexact=full_name, admission_student__date_of_birth=dob,
        admission_student__guardian_mobile_number=phone)
    matches = [{
        'type': 'student', 'id': st.pk, 'name': st.admission_student.name,
        'matricule': st.roll or st.temporary_id,
        'department': str(st.admission_student.choosen_department),
    } for st in students]
    return JsonResponse({'status': 'ok', 'duplicates': matches})


@login_required
@require_POST
@transaction.atomic
def enrollment_generate_matricule(request, pk):
    """Génère (ou régénère) le matricule d'un dossier d'inscription."""
    enrollment = _draft(request, pk)
    matricule = enrollment.generate_matricule()
    enrollment.save(update_fields=['matricule'])
    return JsonResponse({'status': 'ok', 'matricule': matricule})


@login_required
@require_POST
@transaction.atomic
def enrollment_calculate_fees(request, pk):
    """
    Calcule les frais scolaires selon le niveau et les options (transport, cantine).
    Retourne le détail pour affichage frontend.
    """
    enrollment = _draft(request, pk)
    level = enrollment.level

    # Uniquement le tarif publié par l'école. Sans tarif, aucun montant n'est proposé.
    status = 'assigned' if enrollment.assigned_status == 'Y' else 'unassigned'
    code = level_code(level)
    rate = current_schedules(
        workspace(request).school, enrollment.academic_session_id, code, status).filter(batch=None).order_by('-valid_from', '-pk').first()

    def amount_of(kind):
        return getattr(rate, FEE_FIELDS[kind]) if rate and not restriction(kind, code, status) else 0

    registration_fee, tuition = amount_of('registration'), amount_of('tuition')
    transport_fee = amount_of('transport') if enrollment.transport_needed else 0
    canteen_fee = amount_of('canteen') if enrollment.canteen_needed else 0
    total = registration_fee + tuition + transport_fee + canteen_fee

    # Supprimer les anciens frais et recréer
    EnrollmentFee.objects.filter(enrollment=enrollment).delete()
    Installment.objects.filter(enrollment=enrollment).delete()

    fees = []
    for fee_type, label, amount in [
        ('registration', 'Frais d\'inscription', registration_fee),
        ('tuition', f'Scolarité {level}', tuition),
    ]:
        if amount > 0:
            EnrollmentFee.objects.create(
                enrollment=enrollment, fee_type=fee_type, label=label,
                amount=amount, academic_session=enrollment.academic_session)
            fees.append({'type': fee_type, 'label': label, 'amount': float(amount)})
    if transport_fee > 0:
        EnrollmentFee.objects.create(
            enrollment=enrollment, fee_type='transport', label='Transport scolaire',
            amount=transport_fee, academic_session=enrollment.academic_session)
        fees.append({'type': 'transport', 'label': 'Transport scolaire', 'amount': float(transport_fee)})
    if canteen_fee > 0:
        EnrollmentFee.objects.create(
            enrollment=enrollment, fee_type='canteen', label='Cantines',
            amount=canteen_fee, academic_session=enrollment.academic_session)
        fees.append({'type': 'canteen', 'label': 'Cantines', 'amount': float(canteen_fee)})

    enrollment.total_fees = total
    enrollment.save(update_fields=['total_fees'])

    # Générer un échéancier simple : 3 échéances
    installments = []
    if total > 0:
        per, extra = divmod(int(total), 3)
        base_date = date(enrollment.academic_session.year, 9, 1)
        for i in range(3):
            due = base_date + timedelta(days=30 * i)
            Installment.objects.create(
                enrollment=enrollment, due_date=due, amount=per + (0 if i else extra))
            installments.append({
                'due_date': due.isoformat(),
                'amount': float(per + (0 if i else extra)),
            })

    return JsonResponse({
        'status': 'ok',
        'total_fees': float(total),
        'fees': fees,
        'installments': installments,
    })


class EnrollmentListView(LoginRequiredMixin, ListView):
    """Liste des dossiers d'inscription avec recherche multicritère."""
    model = Enrollment
    template_name = 'students/enrollment_list.html'
    context_object_name = 'enrollments'
    paginate_by = 20

    def get_queryset(self):
        qs = enrollment_queryset(self.request)
        qs = qs.select_related('department', 'academic_session', 'created_by')
        form = EnrollmentSearchForm(self.request.GET)
        if form.is_valid():
            q = form.cleaned_data.get('q')
            if q:
                qs = qs.filter(
                    Q(full_name__icontains=q) |
                    Q(matricule__icontains=q) |
                    Q(guardians__full_name__icontains=q) |
                    Q(student__admission_student__name__icontains=q)
                ).distinct()
            status = form.cleaned_data.get('status')
            if status:
                qs = qs.filter(status=status)
            level = form.cleaned_data.get('level')
            if level:
                qs = qs.filter(level=level)
            enrollment_type = form.cleaned_data.get('enrollment_type')
            if enrollment_type:
                qs = qs.filter(enrollment_type=enrollment_type)
            session = form.cleaned_data.get('academic_session')
            if session:
                qs = qs.filter(academic_session=session)
            # Nouveaux filtres
            gender = form.cleaned_data.get('gender')
            if gender:
                qs = qs.filter(gender=gender)
            is_scholarship = form.cleaned_data.get('is_scholarship')
            if is_scholarship:
                qs = qs.filter(is_scholarship=is_scholarship)
            assigned_status = form.cleaned_data.get('assigned_status')
            if assigned_status:
                qs = qs.filter(assigned_status=assigned_status)
            has_transport = form.cleaned_data.get('has_transport')
            if has_transport:
                qs = qs.filter(transport_needed=True)
            has_canteen = form.cleaned_data.get('has_canteen')
            if has_canteen:
                qs = qs.filter(canteen_needed=True)
        return qs.order_by('-created')

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        levels = enrollment_queryset(self.request).order_by().values_list('level', flat=True).distinct()
        ctx['search_form'] = EnrollmentSearchForm(self.request.GET, levels=levels)
        ctx['steps'] = ENROLLMENT_STEPS
        ctx['can_validate'] = workspace(self.request).allows('inscription', 'validate')
        # Statistiques pour les cartes de base
        base_qs = enrollment_queryset(self.request)
        ctx['stats'] = {
            'total': base_qs.count(),
            'approved': base_qs.filter(status='approved').count(),
            'draft': base_qs.filter(status='draft').count(),
        }
        return ctx


class EnrollmentDetailView(LoginRequiredMixin, DetailView):
    """Détail d'un dossier d'inscription."""
    model = Enrollment
    template_name = 'students/enrollment_detail.html'
    context_object_name = 'enrollment'

    def get_queryset(self):
        return enrollment_queryset(self.request)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        enrollment = self.object
        space = workspace(self.request)
        ctx['can_review'] = space.allows('inscription', 'validate') and enrollment.status in ('submitted', 'under_review')
        ctx['guardians'] = enrollment.guardians.all()
        ctx['documents'] = enrollment.documents.all()
        ctx['fees'] = enrollment.fees.all()
        ctx['installments'] = enrollment.installments.all()
        ctx['total_paid'] = sum(
            (i.amount for i in enrollment.installments.filter(is_paid=True)),
            Decimal('0'))
        return ctx


@login_required
@transaction.atomic
def enrollment_admin_review(request, pk):
    """Validation ou rejet d'un dossier par l'administration."""
    enrollment = get_object_or_404(
        enrollment_queryset(request, 'approve').select_for_update(of=('self',)),
        pk=pk, status__in=('submitted', 'under_review'))
    if request.method == 'POST':
        action = request.POST.get('action')
        rejection_reason = request.POST.get('rejection_reason', '').strip()
        if action == 'approve':
            enrollment.status = 'approved'
            enrollment.approved_by = request.user
            enrollment.approved_at = timezone.now()
            if not enrollment.matricule:
                enrollment.generate_matricule()
            if enrollment.enrollment_type == 'new' and not enrollment.student:
                try:
                    with transaction.atomic():
                        _create_student_from_enrollment(enrollment, request.user)
                except ValidationError as error:
                    messages.error(request, ' '.join(error.messages))
                    return redirect('students:enrollment_detail', pk=pk)
            enrollment.rejection_reason = ''
            enrollment.save()
            messages.success(request, f'Dossier {enrollment.matricule} approuvé.')
        elif action == 'reject':
            if not rejection_reason:
                messages.error(request, 'Un motif de rejet est obligatoire.')
                return render(request, 'students/enrollment_admin_review.html', {
                    'enrollment': enrollment, 'rejection_reason': rejection_reason,
                })
            enrollment.status = 'rejected'
            enrollment.rejection_reason = rejection_reason
            enrollment.save()
            messages.warning(request, f'Dossier {enrollment.matricule} rejeté.')
        return redirect('students:enrollment_detail', pk=pk)
    return render(request, 'students/enrollment_admin_review.html', {
        'enrollment': enrollment,
    })


@transaction.atomic
def _create_student_from_enrollment(enrollment, user):
    """Convertir une inscription en fiche élève une seule fois, même après une nouvelle tentative."""
    from django_school_management.institute.models import InstituteProfile
    from django.db import IntegrityError
    from django_school_management.academics.models import Department
    from django_school_management.school_modules.models import ClassCapacity, StudentExtendedProfile
    from django_school_management.school_modules.views_stats_inscription import _local_number

    record = Enrollment.objects.select_for_update().get(pk=enrollment.pk, institute_id=enrollment.institute_id)
    if record.student_id:
        enrollment.student = record.student
        enrollment.admission_student = record.admission_student
        enrollment.batch = record.batch
        enrollment.semester = record.semester
        enrollment.matricule = record.matricule
        return record.student

    InstituteProfile.objects.select_for_update().get(pk=record.institute_id)
    dept = Department.objects.select_for_update().filter(
        pk=record.department_id, institute_id=record.institute_id,
    ).first()
    year = record.academic_session
    if not dept or (record.batch_id and (record.batch.department_id != dept.pk or record.batch.year_id != year.pk)):
        raise ValidationError("La classe ou le groupe ne correspond pas à l’établissement et à l’année du dossier.")
    limits = ClassCapacity.objects.filter(department=dept)
    limit = limits.filter(ac_session=year).first() or limits.filter(ac_session=None).first()
    from django_school_management.school_modules.classes_ecole import lot_annuel
    from django_school_management.school_modules.services_reinscription import class_headcount
    # Le dossier en cours de finalisation est déjà approuvé : il ne se compte pas lui-même.
    if limit and class_headcount(dept, year, dossier=enrollment.pk) >= limit.max_students:
        raise ValidationError("L’effectif maximum de cette classe est atteint.")

    admission = AdmissionStudent(application_type='2')
    if record.admission_student_id:
        admission = AdmissionStudent.objects.select_for_update().filter(
            pk=record.admission_student_id, department_choice__institute_id=record.institute_id,
        ).first()
        if not admission or admission.assigned_as_student or Student._base_manager.filter(admission_student=admission).exists():
            raise ValidationError("Dossier d’admission indisponible ou déjà associé à un élève.")
    name = (record.full_name or admission.name).strip()
    if not name or len(name) > 100:
        raise ValidationError("Indiquez le nom complet de l’élève en 100 caractères maximum.")
    matricule = record.matricule or enrollment.matricule or record.generate_matricule()
    if len(matricule) > 20 or Student._base_manager.filter(registration_number__iexact=matricule).exists():
        raise ValidationError("Matricule déjà utilisé ou supérieur à 20 caractères.")
    guardians = list(record.guardians.all())
    primary = guardians[0] if guardians else None
    contacts = {}
    for guardian in guardians:
        contacts.setdefault(guardian.relation, guardian)
    mobile = _local_number(record.mobile_number or admission.mobile_number)
    phone = _local_number((primary and primary.phone) or admission.guardian_mobile_number or mobile)
    if len(phone) > 11 or len(mobile) > 11:
        raise ValidationError("Vérifiez les numéros de téléphone de l’élève et du responsable.")
    birth = record.date_of_birth or admission.date_of_birth
    from django_school_management.school_modules.anciens_dossiers import check_new
    check_new(record.institute, year, name, birth)

    admission.name = name
    admission.gender = record.gender or admission.gender
    admission.date_of_birth = birth
    admission.fathers_name = record.fathers_name or getattr(contacts.get('father'), 'full_name', '')[:100] or admission.fathers_name
    admission.mothers_name = record.mothers_name or getattr(contacts.get('mother'), 'full_name', '')[:100] or admission.mothers_name
    admission.current_address = record.current_address or admission.current_address
    admission.permanent_address = record.permanent_address or admission.permanent_address
    admission.email = admission.email or getattr(primary, 'email', '') or ''
    admission.mobile_number = mobile or phone
    admission.guardian_mobile_number = phone
    admission.department_choice = admission.choosen_department = dept
    admission.admitted = True
    admission.admission_date = timezone.localdate()
    admission.paid = admission.paid or (record.total_fees > 0 and record.is_paid)
    admission.save()

    batch = record.batch or lot_annuel(dept, year)
    semester = record.semester or Semester.objects.get_or_create(number=1, defaults={'created_by': user})[0]
    try:
        student = Student.objects.create(
            admission_student=admission, registration_number=matricule, ac_session=year,
            batch=batch, semester=semester, guardian_mobile=phone, admitted_by=user,
        )
        enrollment.student = student
        enrollment.admission_student = admission
        enrollment.batch = batch
        enrollment.semester = semester
        enrollment.matricule = matricule
        enrollment.save(update_fields=['student', 'admission_student', 'batch', 'semester', 'matricule'])
    except IntegrityError as exc:
        raise ValidationError("Ce matricule ou cette inscription existe déjà.") from exc

    tutor = contacts.get('guardian') or contacts.get('other')
    # Série ou spécialité : « 1ère F2 » et « CAP 1 Couture » plutôt que « 1ère » et « CAP 1 ».
    from django_school_management.school_modules.niveaux import parse
    track = parse(record.department.name)
    StudentExtendedProfile.objects.create(
        student=student, niveau_label=track.level if track else record.get_level_display(),
        statut_affecte='Affecté' if record.assigned_status == 'Y' else 'Non Affecté',
        lieu_naissance=record.place_of_birth or '', nationalite=(record.nationality or '')[:60],
        etablissement_anterieur=(record.previous_school or '')[:150], classe_anterieure=record.previous_level or '',
        regime_bourse={'full': 'Boursier', 'partial': 'Demi-Boursier'}.get(record.is_scholarship, 'Non Boursier'),
        transport=record.transport_needed, cantine=record.canteen_needed,
        correspondant_type={'father': 'PERE', 'mother': 'MERE'}.get(getattr(primary, 'relation', ''), 'TUTEUR'),
        contact_pere=_local_number(getattr(contacts.get('father'), 'phone', '')),
        contact_mere=_local_number(getattr(contacts.get('mother'), 'phone', '')),
        nom_tuteur=getattr(tutor, 'full_name', ''), contact_tuteur=_local_number(getattr(tutor, 'phone', '')),
    )
    return student


@login_required
@require_POST
@transaction.atomic
def enrollment_delete(request, pk):
    """Supprime un dossier d'inscription (brouillon uniquement)."""
    enrollment = _draft(request, pk, 'delete')
    enrollment.delete()
    return JsonResponse({'status': 'ok'})


@login_required
def enrollment_dashboard(request):
    """Tableau de bord des inscriptions avec statistiques."""
    qs = enrollment_queryset(request)
    ctx = {
        'total': qs.count(),
        'draft': qs.filter(status='draft').count(),
        'submitted': qs.filter(status='submitted').count(),
        'approved': qs.filter(status='approved').count(),
        'rejected': qs.filter(status='rejected').count(),
        'completed': qs.filter(status='completed').count(),
        'recent': qs.order_by('-created')[:10],
    }
    return render(request, 'students/enrollment_dashboard.html', ctx)
