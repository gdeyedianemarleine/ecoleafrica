from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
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
from django_school_management.institute.models import InstituteProfile
from permission_handlers.administrative import user_is_admin_or_su
from permission_handlers.basic import user_is_verified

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


def _get_user_institute(user):
    institute = getattr(user, 'institute', None)
    if not institute:
        institute = InstituteProfile.objects.filter(active=True).first()
    return institute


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
    institute = _get_user_institute(request.user)
    if not institute:
        messages.error(
            request, 'Aucun établissement configuré. Contactez l\'administration.')
        return redirect('dashboard')

    active_session = _get_active_session(institute)

    # Réutiliser un brouillon existant non soumis pour cet utilisateur/établissement/session
    draft = Enrollment.objects.filter(
        institute=institute, created_by=request.user,
        status='draft',
        academic_session=active_session,
    ).order_by('-created').first()

    if not draft:
        with transaction.atomic():
            draft = Enrollment.objects.create(
                institute=institute,
                created_by=request.user,
                academic_session=active_session,
                status='draft',
            )

    return redirect('students:enrollment_step', pk=draft.pk, step='identity')


@login_required
def enrollment_step(request, pk, step):
    """
    Affiche et traite une étape du wizard d'inscription.
    Les données sont enregistrées en brouillon (status=draft) à chaque étape.
    """
    valid_steps = [s[0] for s in ENROLLMENT_STEPS]
    if step not in valid_steps:
        raise Http404('Étape inconnue.')

    enrollment = get_object_or_404(
        Enrollment, pk=pk, created_by=request.user, status='draft')
    institute = enrollment.institute

    # Formulaire courant selon l'étape
    form = None
    if step == 'identity':
        form = EnrollmentIdentityForm(
            request.POST or None, instance=enrollment,
            institute=institute, user=request.user)
    elif step == 'academic':
        form = EnrollmentAcademicForm(
            request.POST or None, instance=enrollment,
            institute=institute, academic_session=enrollment.academic_session)
    elif step == 'financial':
        form = EnrollmentFinancialForm(
            request.POST or None, instance=enrollment)
    elif step == 'review':
        form = EnrollmentReviewForm(
            request.POST or None, instance=enrollment)
    else:
        # étapes sans formulaire dédié (guardians, documents gérés par AJAX)
        form = EnrollmentReviewForm(instance=enrollment)

    if request.method == 'POST' and form and form.is_valid():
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
            enrollment.save(update_fields=['status'])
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
def enrollment_add_guardian(request, pk):
    """Ajoute un responsable légal via AJAX."""
    enrollment = get_object_or_404(
        Enrollment, pk=pk, created_by=request.user, status='draft')
    form = EnrollmentGuardianForm(request.POST)
    if form.is_valid():
        guardian = form.save(commit=False)
        guardian.enrollment = enrollment
        guardian.save()
        return JsonResponse({'status': 'ok', 'id': guardian.pk,
                             'name': guardian.full_name,
                             'relation': guardian.get_relation_display()})
    return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)


@login_required
@require_POST
def enrollment_remove_guardian(request, pk, guardian_pk):
    """Supprime un responsable légal."""
    enrollment = get_object_or_404(
        Enrollment, pk=pk, created_by=request.user, status='draft')
    guardian = get_object_or_404(
        EnrollmentGuardian, pk=guardian_pk, enrollment=enrollment)
    guardian.delete()
    return JsonResponse({'status': 'ok'})


@login_required
@require_POST
def enrollment_upload_document(request, pk):
    """Télécharge une pièce justificative via AJAX."""
    enrollment = get_object_or_404(
        Enrollment, pk=pk, created_by=request.user, status='draft')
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
def enrollment_remove_document(request, pk, document_pk):
    """Supprime une pièce justificative."""
    enrollment = get_object_or_404(
        Enrollment, pk=pk, created_by=request.user, status='draft')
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
    form = DuplicateCheckForm(request.GET)
    if not form.is_valid():
        return JsonResponse({'status': 'error', 'errors': form.errors}, status=400)

    full_name = form.cleaned_data['full_name']
    dob = form.cleaned_data['date_of_birth']
    phone = form.cleaned_data['phone']

    institute = _get_user_institute(request.user)
    matches = []
    if institute:
        # Cherche parmi les élèves déjà inscrits (modèle Student)
        students = Student.objects.filter(
            admission_student__department_choice__institute=institute)
        for st in students:
            ad = st.admission_student
            if (ad.name.lower() == full_name.lower()
                    and ad.date_of_birth == dob
                    and ad.guardian_mobile_number == phone):
                matches.append({
                    'type': 'student',
                    'id': st.pk,
                    'name': ad.name,
                    'matricule': st.roll or st.temporary_id,
                    'department': str(ad.choosen_department) if ad.choosen_department else '',
                })

        # Cherche parmi les dossiers d'inscription en cours
        # On ne peut pas comparer le nom directement car pas stocké sur Enrollment;
        # on signale simplement les doublons potentiels sur session/niveau.
    return JsonResponse({'status': 'ok', 'duplicates': matches})


@login_required
@require_GET
def enrollment_generate_matricule(request, pk):
    """Génère (ou régénère) le matricule d'un dossier d'inscription."""
    enrollment = get_object_or_404(Enrollment, pk=pk, created_by=request.user)
    matricule = enrollment.generate_matricule()
    enrollment.save(update_fields=['matricule'])
    return JsonResponse({'status': 'ok', 'matricule': matricule})


@login_required
@require_GET
def enrollment_calculate_fees(request, pk):
    """
    Calcule les frais scolaires selon le niveau et les options (transport, cantine).
    Retourne le détail pour affichage frontend.
    """
    enrollment = get_object_or_404(Enrollment, pk=pk)
    level = enrollment.level

    # Barème simplifié (à adapter par établissement via configuration future)
    base_fees = {
        'PS': 50000, 'MS': 50000, 'GS': 55000,
        'CP': 60000, 'CE1': 60000, 'CE2': 60000, 'CM1': 65000, 'CM2': 65000,
        '6eme': 85000, '5eme': 85000, '4eme': 85000, '3eme': 90000,
        '2nde': 100000, '1ere': 105000, 'Tle': 110000,
    }
    registration_fee = 25000
    transport_fee = 40000 if enrollment.transport_needed else 0
    canteen_fee = 60000 if enrollment.canteen_needed else 0

    tuition = base_fees.get(level, 60000)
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
        per = total / 3
        base_date = date(enrollment.academic_session.year, 9, 1)
        for i in range(3):
            due = base_date + timedelta(days=30 * i)
            Installment.objects.create(
                enrollment=enrollment, due_date=due, amount=per)
            installments.append({
                'due_date': due.isoformat(),
                'amount': float(per),
            })

    return JsonResponse({
        'status': 'ok',
        'total_fees': float(total),
        'fees': fees,
        'installments': installments,
    })


class EnrollmentListView(LoginRequiredMixin, UserPassesTestMixin, ListView):
    """Liste des dossiers d'inscription avec recherche multicritère."""
    model = Enrollment
    template_name = 'students/enrollment_list.html'
    context_object_name = 'enrollments'
    paginate_by = 20

    def test_func(self):
        return user_is_verified(self.request.user)

    def get_queryset(self):
        user = self.request.user
        institute = _get_user_institute(user)
        qs = Enrollment.objects.all()
        if institute:
            qs = qs.filter(institute=institute)
        else:
            qs = qs.none()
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
        ctx['search_form'] = EnrollmentSearchForm(self.request.GET)
        ctx['steps'] = ENROLLMENT_STEPS
        # Statistiques pour les cartes de base
        base_qs = Enrollment.objects.filter(institute=self.request.user.institute) if hasattr(self.request.user, 'institute') else Enrollment.objects.all()
        ctx['stats'] = {
            'total': base_qs.count(),
            'approved': base_qs.filter(status='approved').count(),
            'draft': base_qs.filter(status='draft').count(),
        }
        return ctx


class EnrollmentDetailView(LoginRequiredMixin, UserPassesTestMixin, DetailView):
    """Détail d'un dossier d'inscription."""
    model = Enrollment
    template_name = 'students/enrollment_detail.html'
    context_object_name = 'enrollment'

    def test_func(self):
        return user_is_verified(self.request.user)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        enrollment = self.object
        ctx['guardians'] = enrollment.guardians.all()
        ctx['documents'] = enrollment.documents.all()
        ctx['fees'] = enrollment.fees.all()
        ctx['installments'] = enrollment.installments.all()
        ctx['total_paid'] = sum(
            (i.amount for i in enrollment.installments.filter(is_paid=True)),
            Decimal('0'))
        return ctx


@login_required
@user_passes_test(user_is_admin_or_su, login_url='account:permission_error')
def enrollment_admin_review(request, pk):
    """Validation ou rejet d'un dossier par l'administration."""
    enrollment = get_object_or_404(Enrollment, pk=pk)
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
                _create_student_from_enrollment(enrollment, request.user)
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


def _create_student_from_enrollment(enrollment, user):
    """Crée un modèle Student à partir d'un dossier d'inscription approuvé."""
    admission_student = enrollment.admission_student
    if not admission_student:
        # Créer un AdmissionStudent minimal à partir des infos du dossier
        admission_student = AdmissionStudent.objects.create(
            name=f'Élève {enrollment.matricule or enrollment.pk}',
            fathers_name='',
            mothers_name='',
            email='',
            mobile_number='',
            guardian_mobile_number='',
            department_choice=enrollment.department,
            admitted=True,
            admission_date=date.today(),
            paid=False,
            application_type='2',
        )
        enrollment.admission_student = admission_student
        enrollment.save(update_fields=['admission_student'])

    student = Student.objects.create(
        admission_student=admission_student,
        semester=enrollment.semester or Semester.objects.first(),
        ac_session=enrollment.academic_session,
        batch=enrollment.batch,
        admitted_by=user,
    )
    enrollment.student = student
    enrollment.save(update_fields=['student'])
    return student


@login_required
@require_POST
def enrollment_delete(request, pk):
    """Supprime un dossier d'inscription (brouillon uniquement)."""
    enrollment = get_object_or_404(
        Enrollment, pk=pk, created_by=request.user, status='draft')
    enrollment.delete()
    return JsonResponse({'status': 'ok'})


@login_required
def enrollment_dashboard(request):
    """Tableau de bord des inscriptions avec statistiques."""
    institute = _get_user_institute(request.user)
    qs = Enrollment.objects.filter(institute=institute) if institute else Enrollment.objects.none()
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
