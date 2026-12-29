from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import UserPassesTestMixin
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.generic import ListView, UpdateView

from django_school_management.academics.models import Batch
from django_school_management.mixins.no_permission import LoginRequiredNoPermissionMixin
from django_school_management.school_modules.workspace import workspace
from django_school_management.students.filters import AlumniFilter
from django_school_management.students.forms import (
    AdmissionForm, CounselingDataForm, StudentRegistrantUpdateForm, StudentUpdateForm,
)
from django_school_management.students.models import AdmissionStudent, CounselingComment, Student
from django_school_management.students.tasks import send_admission_confirmation_email
from permission_handlers.basic import user_is_verified


def _school(request):
    """École sélectionnée. Sans école, aucune liste : jamais les dossiers de toutes les écoles."""
    space = workspace(request)
    if not space.school or not space.enrollment:
        raise PermissionDenied
    if request.method == 'POST' and not space.can_edit:
        raise PermissionDenied
    return space.school


def _applicant(request, pk):
    """Candidat de l'école sélectionnée, pas encore inscrit. Ensuite, son dossier élève fait foi."""
    school = _school(request)
    rows = AdmissionStudent.objects.filter(assigned_as_student=False).filter(
        Q(choosen_department__institute=school) | Q(choosen_department=None, department_choice__institute=school))
    scope = workspace(request).scope
    if scope is not None:
        rows = rows.filter(Q(choosen_department__in=scope) | Q(choosen_department=None, department_choice__in=scope))
    return get_object_or_404(rows, pk=pk)


def can_remove(space):
    """Retirer un élève de l'effectif : direction, censeur, ou agent à qui l'école a donné ce droit."""
    right = ('inscription', 'delete')
    given = right in space.settings.user_grants or right in space.settings.role_grants
    return bool(space.enrollment and space.allows(*right) and (
        space.management or space.role == 'academic_officer' or given))


@login_required
def get_json_batch_data(request, department_code):
    """Promotions de l'année active pour une classe de l'école."""
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    batches = Batch.objects.filter(department__code=department_code, department__in=space.departments)
    if space.session:
        batches = batches.filter(year=space.session)
    return JsonResponse({"data": list(batches.values('id', 'number', 'year_id', 'department_id'))})


@login_required
def admit_student(request, pk):
    """
    Admit applicant into chosen department.
    For polytechnic: show form to set choosen_department (counselling).
    For school/madrasah: no counselling; choosen_department is set to department_choice.
    """
    applicant = _applicant(request, pk)
    institute = getattr(applicant.department_choice, 'institute', None) if applicant.department_choice_id else None
    is_polytechnic = institute and institute.is_polytechnic

    if request.method == "POST":
        if not applicant.paid:
            messages.error(request, 'Notez d’abord le règlement des frais de dossier.')
            return redirect('students:all_applicants')
        applicant.rejected = False
        if is_polytechnic:
            form = AdmissionForm(request.POST, instance=applicant)
            if form.is_valid():
                student = form.save(commit=False)
                student.admitted = True
                student.admission_date = date.today()
                student.save()
                try:
                    send_admission_confirmation_email.delay(student.id)
                except Exception:
                    pass
                messages.success(request, f"{applicant.name} est admis(e). Terminez l’inscription ci-dessous.")
                return redirect("students:admitted_student_list")
        else:
            # La classe demandée devient la classe d’admission.
            applicant.choosen_department = applicant.department_choice or applicant.choosen_department
            applicant.admitted = True
            applicant.admission_date = date.today()
            applicant.save()
            try:
                send_admission_confirmation_email.delay(applicant.id)
            except Exception:
                pass
            messages.success(request, f"{applicant.name} est admis(e). Terminez l’inscription ci-dessous.")
            return redirect("students:admitted_student_list")
    else:
        form = AdmissionForm(instance=applicant) if is_polytechnic else None

    context = {
        "form": form,
        "applicant": applicant,
        "show_department_choice": is_polytechnic,
        "department_label": institute.department_label if institute else "Classe",
    }
    return render(request, "students/dashboard_admit_student.html", context)


@login_required
def reject_applicant(request, pk):
    """Reject an applicant with an optional reason."""
    applicant = _applicant(request, pk)
    if request.method == "POST":
        applicant.rejected = True
        applicant.admitted = False
        applicant.save()
        messages.success(request, f"La candidature de {applicant.name} est refusée.")
    return redirect("students:all_applicants")


@login_required
def mark_as_paid_or_unpaid(request):
    """Noter les frais de dossier réglés, ou annuler cette mention."""
    if request.method != "POST":
        return redirect("students:all_applicants")
    pk = request.POST.get("registrant_id") or ""
    if not pk.isdecimal() or len(pk) > 18:
        raise Http404
    applicant = _applicant(request, pk)
    applicant.paid = not applicant.paid
    applicant.save()
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"data": applicant.paid})
    messages.success(request, f"Frais de dossier de {applicant.name} : {'réglés' if applicant.paid else 'non réglés'}.")
    return redirect("students:all_applicants")


@login_required
def update_online_registrant(request, pk):
    """Update applicant details and counseling information (counseling only for polytechnic)."""
    applicant = _applicant(request, pk)
    institute = getattr(applicant.department_choice, 'institute', None) if applicant.department_choice_id else None
    show_counseling = institute and institute.is_polytechnic

    counseling_records = CounselingComment.objects.filter(
        registrant_student=applicant
    )
    if request.method == "POST":
        form = StudentRegistrantUpdateForm(
            request.POST, request.FILES, instance=applicant,
            show_choosen_department=show_counseling,
        )
        if form.is_valid():
            form.save()
            messages.success(request, f"La candidature de {applicant.name} est modifiée.")
            return redirect("students:all_applicants")
    else:
        form = StudentRegistrantUpdateForm(
            instance=applicant,
            show_choosen_department=show_counseling,
        )
    counseling_form = CounselingDataForm()
    context = {
        "form": form,
        "applicant": applicant,
        "counseling_records": counseling_records,
        "counseling_form": counseling_form,
        "show_counseling": show_counseling,
        "department_label": institute.department_label if institute else "Classe",
    }
    return render(
        request, "students/dashboard_update_online_applicant.html", context
    )


@login_required
def add_counseling_data(request, student_id):
    registrant = _applicant(request, student_id)
    institute = getattr(registrant.department_choice, 'institute', None) if registrant.department_choice_id else None
    if institute and not institute.is_polytechnic:
        return redirect("students:update_online_registrant", pk=student_id)
    if request.method == "POST":
        form = CounselingDataForm(request.POST)
        if form.is_valid():
            counseling_comment = form.save(commit=False)
            counseling_comment.counselor = request.user
            counseling_comment.registrant_student = registrant
            counseling_comment.save()
            return redirect("students:update_online_registrant", pk=student_id)
    return redirect("students:update_online_registrant", pk=student_id)


@login_required
def students_by_department_view(request, pk):
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    department = get_object_or_404(space.populated_departments(), pk=pk)
    return redirect(f"{reverse('school_modules:student_directory')}?department={department.pk}")


class StudentUpdateView(LoginRequiredNoPermissionMixin, UpdateView):
    """
    renders a student update form to update students details.
    """

    model = Student
    form_class = StudentUpdateForm
    template_name = "students/update_student.html"

    def get_queryset(self):
        return workspace(self.request).limit(
            Student._base_manager.filter(admission_student__choosen_department__institute=_school(self.request)))

    def get_success_url(self):
        # Le dossier n'est plus ouvert pour un élève sorti de l'effectif.
        if self.object.is_dropped or self.object.is_alumni:
            return reverse("school_modules:student_directory")
        return reverse("school_modules:student_dossier", args=[self.object.pk])


@login_required
def student_sis(request, pk):
    """Ancienne fiche : le dossier élève réunit notes, présences, cours et factures."""
    from django_school_management.result.views import result_scope

    student = get_object_or_404(result_scope(request).students, pk=pk)
    return redirect('school_modules:student_dossier', pk=student.pk)


@login_required
def student_delete_view(request, pk):
    """Retirer un élève de l'effectif. Ses notes, versements et reçus sont conservés."""
    space = workspace(request)
    student = get_object_or_404(
        space.limit(Student.objects.filter(admission_student__choosen_department__institute=_school(request))), pk=pk)
    if not can_remove(space):
        raise PermissionDenied
    if request.method != 'POST':
        return render(request, 'students/confirm_removal.html', {'student': student})
    student.is_dropped = True
    student.save(update_fields=['is_dropped'])
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'status': 'ok'})
    messages.warning(request, f'{student.admission_student.name} est retiré(e) de l’effectif. Son dossier est conservé.')
    return redirect("school_modules:student_directory")


class AlumnusListView(
    LoginRequiredNoPermissionMixin, UserPassesTestMixin, ListView
):
    model = Student
    context_object_name = "alumnus"
    template_name = "students/list/alumnus.html"

    def test_func(self):
        user = self.request.user
        return user_is_verified(user)

    def get_queryset(self):
        space = workspace(self.request)
        if not space.enrollment:
            raise PermissionDenied
        return space.limit(Student.alumnus.filter(admission_student__choosen_department__institute=space.school))

    def get_context_data(self, *args, object_list=None, **kwargs):
        ctx = super().get_context_data(
            *args, object_list=object_list, **kwargs
        )
        alumnus = self.object_list
        f = AlumniFilter(self.request.GET, queryset=alumnus, request=self.request)
        params = self.request.GET.copy()
        params.pop("page", None)
        ctx.update(
            filter=f, page=Paginator(f.qs.select_related("admission_student__choosen_department", "ac_session"), 25).get_page(
                self.request.GET.get("page")),
            query=params.urlencode() + "&" if params else "",
            can_edit=workspace(self.request).can_edit,
        )
        return ctx


@login_required
def student_my_portal(request, student_id):
    space = workspace(request)
    if space.role != 'student' or request.user.employee_or_student_id != student_id:
        raise Http404
    return redirect('school_modules:my_schooling')
