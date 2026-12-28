"""Compatibilité des favoris de l’ancienne administration académique.

Les années et trimestres sont partagés entre écoles. Les anciennes vues
écrivaient sur ces objets et leurs dépendances sans périmètre d’école.
Les liens de consultation restent utilisables, sans rejouer les anciens
formulaires ni transmettre leurs identifiants aux nouveaux écrans.
"""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View
from django.views.decorators.http import require_http_methods, require_safe

from django_school_management.school_modules.workspace import management_required, workspace
from .forms import BatchForm
from .models import AcademicSession, Batch


@login_required
@require_safe
def _catalogue(request, pk=None):
    space = workspace(request)
    if not space.school:
        raise PermissionDenied
    route = request.resolver_match.url_name
    if route in {'departments', 'subject_list', 'setup_hub'}:
        if space.role == 'teacher' and space.academic:
            return redirect('school_modules:teacher_dashboard_ecolemedia')
    if route == 'setup_hub' and space.configure:
        return redirect('school_modules:configuration')
    if not space.management or 'profs' in space.denied:
        raise PermissionDenied
    if route.startswith('delete_'):
        messages.warning(request, 'Aucune suppression effectuée. Vérifiez les affectations dans le catalogue.')
    if route == 'update_subject' and space.can_edit:
        from django_school_management.school_modules.catalogue_matieres import _editable_catalog

        if _editable_catalog(space).filter(pk=pk).exists():
            return redirect(f"{reverse('school_modules:matieres')}?modifier={pk}")
    return redirect('school_modules:matieres' if 'subject' in route else 'school_modules:classes')


@login_required
@require_safe
def _configuration(request, pk=None):
    space = workspace(request)
    if not space.school or not space.configure:
        raise PermissionDenied
    if pk is not None:
        messages.info(request, 'Aucune modification effectuée. Vérifiez la scolarité dans la configuration de l’école.')
    return redirect('school_modules:configuration')


# Le routeur historique instancie cette vue avec .as_view().
class UpdateDepartment(View):
    def get(self, request, pk):
        return _catalogue(request, pk)


academic_setup_hub = departments = create_department = delete_department = _catalogue
delete_batch = _catalogue
subject_list = create_subject = update_subject = delete_subject = upload_subjects_csv = _catalogue
semesters = create_semester = create_semesters_bulk = update_semester = delete_semester = _configuration
academic_session = create_academic_semester = set_academic_session_current = _configuration
update_academic_session = delete_academic_session = _configuration


@management_required
@require_safe
def batch_list_view(request):
    space = request.space
    if 'profs' in space.denied:
        raise PermissionDenied
    batches = Batch.objects.filter(department__in=space.populated_departments(), year=space.session).select_related(
        'department', 'year'
    ).annotate(student_count=Count(
        'students', filter=Q(students__admission_student__choosen_department_id=F("department_id"),
                             students__ac_session_id=F("year_id"),
                             students__is_alumni=False, students__is_dropped=False)
    )).filter(student_count__gt=0).order_by('-year__year', 'department__name', 'number')
    return render(request, 'academics/batch_list.html', {'batches': batches})


class PromotionForm(BatchForm):
    ecole = forms.IntegerField(widget=forms.HiddenInput)
    number = forms.IntegerField(label='Numéro de promotion', min_value=1, max_value=2147483647)

    def __init__(self, space, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['ecole'].initial = space.school.pk
        self.fields['department'].label = 'Classe'
        self.fields['department'].queryset = space.departments.order_by('name')
        year = self.instance.year if self.instance.pk else space.session
        self.fields['year'].queryset = AcademicSession.objects.filter(pk=year.pk if year else None)
        self.fields['year'].label = 'Année scolaire'
        self.fields['year'].initial = year
        if self.instance.pk:
            # Ne pas déplacer des élèves, notes ou affectations entre classes et années.
            self.fields['department'].disabled = True
            self.fields['year'].disabled = True


@management_required
@require_http_methods(['GET', 'POST'])
def update_batch(request, pk):
    space = request.space
    if 'profs' in space.denied or not space.can_edit:
        raise PermissionDenied
    writing = request.method == 'POST'
    if writing and request.POST.get('ecole') != str(space.school.pk):
        raise PermissionDenied
    instance = get_object_or_404(Batch, pk=pk, department__institute=space.school)
    form = PromotionForm(space, request.POST if writing else None, instance=instance)
    if form.is_valid():
        try:
            with transaction.atomic():
                batch = get_object_or_404(Batch.objects.select_for_update(), pk=pk, department__institute=space.school)
                batch.number = form.cleaned_data['number']
                batch.save(update_fields=['number'])
        except IntegrityError:
            form.add_error('number', 'Ce numéro existe déjà pour cette classe et cette année.')
        else:
            return redirect('academics:batch_list')
    return render(request, 'academics/update_batch.html', {'form': form, 'object': instance})


@management_required
def create_batch_view(request):
    """Une promotion s'ouvre avec sa classe, à l'inscription du premier élève."""
    messages.info(request, 'La promotion s’ouvre avec sa classe, à l’inscription du premier élève.')
    return redirect('school_modules:inscription_complete' if request.space.can_create else 'academics:batch_list')
