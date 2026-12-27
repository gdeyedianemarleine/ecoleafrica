from datetime import date, timedelta, datetime
from collections import OrderedDict

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.core.exceptions import PermissionDenied
from django_school_management.school_modules.workspace import workspace
from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponseNotFound, JsonResponse
from django.urls import reverse_lazy
from django.views.generic import ListView, DetailView, UpdateView
from django.contrib.auth.decorators import user_passes_test
from django.contrib.auth.mixins import UserPassesTestMixin

from django_school_management.academics.models import (
    Department,
    Semester,
    Batch,
    AcademicSession,
)
from django_school_management.mixins.no_permission import (
    LoginRequiredNoPermissionMixin,
)
from django_school_management.result.models import SubjectGroup
from django_school_management.students.models import (
    Student,
    AdmissionStudent,
    CounselingComment,
)
from django_school_management.students.forms import (
    StudentForm,
    AdmissionForm,
    StudentRegistrantUpdateForm,
    CounselingDataForm,
    StudentUpdateForm,
    StudentSearchForm,
)
from django_school_management.students.filters import AlumniFilter
from django_school_management.students.tasks import (
    send_admission_confirmation_email,
)
from permission_handlers.administrative import (
    user_is_admin_su_or_ac_officer,
)
from permission_handlers.basic import user_is_student, user_is_teacher, user_is_verified
from django_school_management.mixins.institute import get_user_institute, get_active_institute


def _school(request):
    """École sélectionnée. Sans école, aucune liste : jamais les dossiers de toutes les écoles."""
    space = workspace(request)
    if not space.school or not space.enrollment:
        raise PermissionDenied
    return space.school


def _applicant(request, pk):
    """Dossier d'un candidat de l'école sélectionnée. Celui d'une autre école est introuvable."""
    school = _school(request)
    return get_object_or_404(AdmissionStudent.objects.filter(
        Q(choosen_department__institute=school)
        | Q(choosen_department=None, department_choice__institute=school)), pk=pk)


@user_passes_test(user_is_admin_su_or_ac_officer)
def students_dashboard_index(request):
    """
    Dashboard for online admission system.
    """
    institute = _school(request)

    # List of months since first application registration date
    try:
        first_application_date = datetime.strftime(
            datetime.now() - timedelta(days=365), "%Y-%m-%d"
        )
        last_application_date = date.today()
        dates = [str(first_application_date), str(last_application_date)]
        months_start, months_end = [
            datetime.strptime(_, "%Y-%m-%d") for _ in dates
        ]
        month_list = OrderedDict(
            ((months_start + timedelta(_)).strftime(r"%B-%Y"), None)
            for _ in range((months_end - months_start).days)
        ).keys()
    except IndexError:
        month_list = []

    base_qs = AdmissionStudent.objects.filter(assigned_as_student=False)
    if institute:
        base_qs = base_qs.filter(department_choice__institute=institute)

    unpaid_registrants = base_qs.filter(paid=False)
    all_applicants = base_qs.order_by("-created")
    admitted_students = base_qs.filter(admitted=True, paid=True)
    paid_registrants = base_qs.filter(paid=True, admitted=False)
    rejected_applicants = base_qs.filter(rejected=True)
    offline_applicants = base_qs.filter(application_type="2")

    context = {
        "all_applicants": all_applicants,
        "unpaid_registrants": unpaid_registrants,
        "admitted_students": admitted_students,
        "paid_registrants": paid_registrants,
        "rejected_applicants": rejected_applicants,
        "offline_applicants": offline_applicants,
        "month_list": month_list,
        "show_counsel_reports": institute and institute.is_polytechnic,
    }
    return render(request, "students/dashboard_index.html", context)


@user_passes_test(user_is_admin_su_or_ac_officer)
def all_applicants(request):
    """Display all registered students list"""
    institute = _school(request)
    registrants = AdmissionStudent.objects.all().order_by("-created")
    if institute:
        registrants = registrants.filter(department_choice__institute=institute)
    ctx = {
        "registrants": registrants,
    }
    return render(request, "students/all_applicants.html", ctx)


@user_passes_test(user_is_admin_su_or_ac_officer)
def admitted_students_list(request):
    """
    Returns list of students admitted from online registration.
    """
    space = workspace(request)
    if not space.school or not space.enrollment:
        raise PermissionDenied
    admitted_students = AdmissionStudent.objects.filter(
        admitted=True, paid=True, assigned_as_student=False,
        choosen_department__institute=space.school,
    )
    context = {
        "admitted_students": admitted_students,
    }
    return render(
        request, "students/dashboard_all_cleared_students.html", context
    )


@user_passes_test(user_is_admin_su_or_ac_officer)
def paid_registrants(request):
    """
    Returns list of students already paid from online registration.
    """
    institute = _school(request)
    paid_students = AdmissionStudent.objects.filter(paid=True, admitted=False)
    if institute:
        paid_students = paid_students.filter(
            department_choice__institute=institute
        )
    context = {
        "paid_students": paid_students,
    }
    return render(request, "students/dashboard_paid_students.html", context)


@user_passes_test(user_is_admin_su_or_ac_officer)
def unpaid_registrants(request):
    """
    Returns list of students haven't paid admission fee yet.
    """
    institute = _school(request)
    unpaid_registrants_list = AdmissionStudent.objects.filter(paid=False)
    if institute:
        unpaid_registrants_list = unpaid_registrants_list.filter(
            department_choice__institute=institute
        )
    context = {
        "unpaid_applicants": unpaid_registrants_list,
    }
    return render(request, "students/unpaid_applicants.html", context)


@user_passes_test(user_is_admin_su_or_ac_officer)
def rejected_registrants(request):
    institute = _school(request)
    rejected = AdmissionStudent.objects.filter(rejected=True)
    if institute:
        rejected = rejected.filter(department_choice__institute=institute)
    ctx = {
        "rejected_registrants": rejected,
    }
    return render(request, "students/list/rejected_registrants.html", ctx)


def get_json_batch_data(request, *args, **kwargs):
    """Return batches for the given department, restricted to the active academic session."""
    selected_department_code = kwargs.get("department_code")
    institute = get_user_institute(request.user)
    if institute and institute.current_session_id:
        active_session = institute.current_session
    else:
        active_session = AcademicSession.objects.order_by("-year").first()
    qs = Batch.objects.filter(department__code=selected_department_code)
    if active_session:
        qs = qs.filter(year=active_session)
    department_batches = list(qs.values())
    return JsonResponse({"data": department_batches})


@user_passes_test(user_is_admin_su_or_ac_officer)
def admission_confirmation(request):
    """
    Create student profiles from admitted applicants. Applicants are already
    assigned to a department; filter by department (and batch for active session).
    For school/madrasah: use institute's current_session. For polytechnic: use latest session.
    """
    institute = _school(request)
    if institute and institute.current_session_id:
        active_session = institute.current_session
    else:
        active_session = AcademicSession.objects.order_by("-year").first()

    base_registrants = AdmissionStudent.objects.filter(
        admitted=True, paid=True, rejected=False, assigned_as_student=False
    )
    if institute:
        base_registrants = base_registrants.filter(
            choosen_department__institute=institute
        )
    departments = Department.objects.order_by("name")
    if institute:
        departments = departments.filter(institute=institute)

    department_id = request.GET.get("department_id")
    batch_id_param = request.GET.get("batch_id")

    if department_id:
        try:
            selected_department_id = int(department_id)
            selected_registrants = base_registrants.filter(
                choosen_department_id=selected_department_id
            )
            batches = (
                Batch.objects.filter(
                    department_id=selected_department_id,
                    year=active_session,
                )
                .order_by("number")
                if active_session
                else Batch.objects.none()
            )
        except (ValueError, TypeError):
            selected_department_id = None
            selected_registrants = base_registrants.none()
            batches = Batch.objects.none()
    else:
        selected_department_id = None
        selected_registrants = base_registrants.none()
        batches = Batch.objects.none()

    try:
        selected_batch_id_val = int(batch_id_param) if batch_id_param else None
    except (ValueError, TypeError):
        selected_batch_id_val = None

    ctx = {
        "departments": departments,
        "active_session": active_session,
        "no_active_session": active_session is None,
        "selected_registrants": selected_registrants,
        "selected_department_id": selected_department_id,
        "selected_batch_id": selected_batch_id_val,
        "batches": batches,
        "department_label": institute.department_label if institute else "Department",
        "semester_label": institute.semester_label if institute else "Semester",
    }

    if request.method == "POST":
        batch_id = request.POST.get("batch_id")
        checked_registrant_ids = [x.strip() for x in request.POST.getlist("registrant_choice") if x.strip()]

        if not batch_id:
            messages.error(request, "Please select a batch.")
            return render(request, "students/list/confirm_admission.html", ctx)

        if not checked_registrant_ids:
            messages.error(request, "Please select at least one applicant.")
            return render(request, "students/list/confirm_admission.html", ctx)

        try:
            batch = Batch.objects.get(id=batch_id)
        except (Batch.DoesNotExist, ValueError, TypeError):
            messages.error(request, "Please select or create a batch first.")
            return render(request, "students/list/confirm_admission.html", ctx)

        session = batch.year
        if active_session and session != active_session:
            messages.error(
                request,
                "Selected batch is not in the current academic session.",
            )
            return render(request, "students/list/confirm_admission.html", ctx)

        try:
            ids = [int(x) for x in checked_registrant_ids]
        except (ValueError, TypeError):
            messages.error(request, "Invalid applicant selection.")
            return render(request, "students/list/confirm_admission.html", ctx)

        to_be_admitted = base_registrants.filter(id__in=ids)
        invalid = to_be_admitted.exclude(choosen_department_id=batch.department_id)
        if invalid.exists():
            dept_label = institute.department_label if institute else "department"
            messages.error(
                request,
                f"All selected applicants must belong to the chosen batch's {dept_label}.",
            )
            return render(request, "students/list/confirm_admission.html", ctx)

        # Default semester/class 1; per-candidate admit_to_semester (e.g. 4 for HSC Science direct) when valid
        default_semester_number = 1
        semester_label = institute.semester_label if institute else "Semester"
        try:
            default_semester = Semester.objects.get(number=default_semester_number)
        except Semester.DoesNotExist:
            messages.error(
                request,
                f"{semester_label} {default_semester_number} not found! Please create it first.",
            )
            return render(request, "students/list/confirm_admission.html", ctx)

        students = []
        errors = []
        with transaction.atomic():
            for candidate in to_be_admitted:
                try:
                    sem_num = getattr(candidate, 'admit_to_semester', None)
                    if sem_num not in (1, 2, 3, 4, 5, 6, 7, 8):
                        sem_num = default_semester_number
                    try:
                        semester = Semester.objects.get(number=sem_num)
                    except Semester.DoesNotExist:
                        semester = default_semester
                    student = Student.objects.create(
                        admission_student=candidate,
                        semester=semester,
                        batch=batch,
                        ac_session=session,
                        admitted_by=request.user,
                    )
                    students.append(student)
                except Exception as e:
                    errors.append(f"{candidate.name}: {e}")

        if students:
            messages.success(
                request, f"{len(students)} student(s) created successfully."
            )
        if errors:
            for err in errors:
                messages.error(request, err)

        if students:
            return redirect("students:admission_confirmation")
        ctx["students"] = students
        return render(request, "students/list/confirm_admission.html", ctx)

    return render(request, "students/list/confirm_admission.html", ctx)


@user_passes_test(user_is_admin_su_or_ac_officer)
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
                messages.success(request, f"{applicant.name} has been admitted.")
                return redirect("students:admitted_student_list")
        else:
            # School/madrasah: no department choice change; set choosen_department = department_choice
            applicant.choosen_department = applicant.department_choice
            applicant.admitted = True
            applicant.admission_date = date.today()
            applicant.save()
            try:
                send_admission_confirmation_email.delay(applicant.id)
            except Exception:
                pass
            messages.success(request, f"{applicant.name} has been admitted.")
            return redirect("students:admitted_student_list")
    else:
        form = AdmissionForm(instance=applicant) if is_polytechnic else None

    context = {
        "form": form,
        "applicant": applicant,
        "show_department_choice": is_polytechnic,
        "department_label": institute.department_label if institute else "Department",
    }
    return render(request, "students/dashboard_admit_student.html", context)


@user_passes_test(user_is_admin_su_or_ac_officer)
def reject_applicant(request, pk):
    """Reject an applicant with an optional reason."""
    applicant = _applicant(request, pk)
    if request.method == "POST":
        applicant.rejected = True
        applicant.admitted = False
        applicant.save()
        messages.success(request, f"{applicant.name} has been rejected.")
    return redirect("students:all_applicants")


@user_passes_test(user_is_admin_su_or_ac_officer)
def mark_as_paid_or_unpaid(request):
    """Change student applicants payment status"""
    if request.method == "POST":
        registrant_pk = request.POST.get("registrant_id") or ""
        if not registrant_pk.isdecimal() or len(registrant_pk) > 18:
            return JsonResponse({"data": False}, status=404)
        applicant = _applicant(request, registrant_pk)
        if not applicant.paid:
            # If applicant didn't pay fee already, change to paid
            applicant.paid = True
            applicant.save()
            return JsonResponse({"data": True})
        # If applicant already paid the amount, change to unpaid
        applicant.paid = False
        applicant.save()
        return JsonResponse({"data": False})


@user_passes_test(user_is_admin_su_or_ac_officer)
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
            messages.success(request, f"{applicant.name} updated.")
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
        "department_label": institute.department_label if institute else "Department",
    }
    return render(
        request, "students/dashboard_update_online_applicant.html", context
    )


@user_passes_test(user_is_admin_su_or_ac_officer)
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


@user_passes_test(user_is_admin_su_or_ac_officer)
def add_student_view(request):
    """Offline admission form."""
    institute = _school(request)
    if request.method == "POST":
        form = StudentForm(request.POST, request.FILES, institute=institute)
        if form.is_valid():
            student = form.save(commit=False)
            student.application_type = "2"
            student.save()
            messages.success(request, f"{student.name} added as offline applicant.")
            return redirect("students:all_applicants")
    else:
        form = StudentForm(institute=institute)
    context = {"form": form}
    return render(request, "students/addstudent.html", context)


@user_passes_test(user_is_admin_su_or_ac_officer)
def students_view(request):
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    return render(request, "students/list/students_list.html", {
        "students": space.current_students,
        "departments": space.populated_departments(),
    })


@user_passes_test(user_is_admin_su_or_ac_officer)
def students_by_department_view(request, pk):
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    departments = space.populated_departments()
    department = get_object_or_404(departments, pk=pk)
    return render(request, "students/students_by_department.html", {
        "students": space.current_students.filter(admission_student__choosen_department=department),
        "departments": departments,
    })


class StudentUpdateView(
    LoginRequiredNoPermissionMixin, UserPassesTestMixin, UpdateView
):
    """
    renders a student update form to update students details.
    """

    model = Student
    form_class = StudentUpdateForm
    template_name = "students/update_student.html"

    def test_func(self):
        user = self.request.user
        return user_is_admin_su_or_ac_officer(user)

    def get_queryset(self):
        return Student._base_manager.filter(admission_student__choosen_department__institute=_school(self.request))

    def get_success_url(self):
        student_id = self.kwargs["pk"]
        return reverse_lazy(
            "students:student_sis", kwargs={"pk": student_id}
        )


class StudentSISView(
    LoginRequiredNoPermissionMixin, UserPassesTestMixin, DetailView
):
    """Canonical Student Information System (SIS) dashboard for admins."""
    model = Student
    context_object_name = "student"
    template_name = "students/student_sis.html"

    def test_func(self):
        from django_school_management.result.views import result_scope

        user = self.request.user
        self.space = result_scope(self.request)
        return user_is_admin_su_or_ac_officer(user) or user_is_teacher(user)

    def get_queryset(self):
        return self.space.students

    def get_context_data(self, **kwargs):
        from django_school_management.result.views import visible_results

        context = super().get_context_data(**kwargs)
        student = context["student"]
        sg = SubjectGroup.objects.filter(
            department=student.admission_student.choosen_department,
            semester=student.semester,
        ).first()
        context["subjects"] = sg
        context["subjects_list"] = sg.subjects.all() if sg else []
        context["results"] = visible_results(self.space).filter(student=student).select_related(
            "subject", "semester", "exam"
        ).order_by("-semester__number", "subject__name")
        context["is_teacher_view"] = user_is_teacher(self.request.user)
        if context["is_teacher_view"]:
            from django.urls import reverse
            context["action_items"] = [
                {"url": reverse("students:all_student"), "label": "Back to list", "icon": "fas fa-list"},
            ]
        else:
            context["action_items"] = self._get_action_items(student)
        return context

    def _get_action_items(self, student):
        from django.urls import reverse
        return [
            {"url": reverse("students:update_student", kwargs={"pk": student.pk}), "label": "Edit profile", "icon": "fas fa-user-edit"},
            {"url": reverse("result:result_entry") + f"?student={student.pk}", "label": "Add / edit result", "icon": "fas fa-pen-fancy"},
            {"url": reverse("students:all_student"), "label": "Back to list", "icon": "fas fa-list"},
            {"url": reverse("students:delete_student", kwargs={"pk": student.pk}), "label": "Delete student", "icon": "fas fa-trash-alt", "danger": True},
        ]


class StudentDetailsView(
    LoginRequiredNoPermissionMixin, UserPassesTestMixin, DetailView
):
    model = Student

    def test_func(self):
        return user_is_admin_su_or_ac_officer(self.request.user)

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        return redirect("students:student_sis", pk=self.object.pk)


class StudentListView(
    LoginRequiredNoPermissionMixin, UserPassesTestMixin, ListView
):
    """List view for registered students with advanced filtering."""
    model = Student
    context_object_name = "students"
    template_name = "students/student_list.html"
    paginate_by = 25

    # Level choices for school/madrasah (1-10 classes)
    LEVEL_CHOICES = [
        ('1', '1'), ('2', '2'), ('3', '3'), ('4', '4'), ('5', '5'),
        ('6', '6'), ('7', '7'), ('8', '8'), ('9', '9'), ('10', '10'),
    ]

    def test_func(self):
        user = self.request.user
        return user_is_admin_su_or_ac_officer(user)

    def get_queryset(self):
        space = workspace(self.request)
        if not space.enrollment:
            raise PermissionDenied
        queryset = space.current_students
        form = StudentSearchForm(self.request.GET, institute=space.school, students=queryset)
        self.search_form = form
        if form.is_valid():
            # Filter by search query
            q = form.cleaned_data.get('q')
            if q:
                queryset = queryset.filter(
                    admission_student__name__icontains=q
                )

            # Filter by level (using applying_for_class for school/madrasah)
            level = form.cleaned_data.get('level')
            if level:
                queryset = queryset.filter(
                    admission_student__applying_for_class=level
                )

            # Filter by batch/class
            batch = form.cleaned_data.get('batch')
            if batch:
                queryset = queryset.filter(batch=batch)

            # Filter by academic session
            academic_session = form.cleaned_data.get('academic_session')
            if academic_session:
                queryset = queryset.filter(ac_session=academic_session)

            # Filter by gender
            gender = form.cleaned_data.get('gender')
            if gender:
                queryset = queryset.filter(admission_student__gender=gender)

            # Filter by assigned status - all students in this list are already assigned
            # But we keep this for compatibility with the form
            assigned_status = form.cleaned_data.get('assigned_status')
            if assigned_status:
                if assigned_status == 'Y':
                    queryset = queryset.filter(
                        admission_student__assigned_as_student=True
                    )
                elif assigned_status == 'N':
                    queryset = queryset.filter(
                        admission_student__assigned_as_student=False
                    )

            # Filter by alumni status
            is_alumni = form.cleaned_data.get('is_alumni')
            if is_alumni:
                queryset = queryset.filter(is_alumni=True)

            # Filter by dropped status
            is_dropped = form.cleaned_data.get('is_dropped')
            if is_dropped:
                queryset = queryset.filter(is_dropped=True)

        return queryset.order_by('admission_student__name')

    def get_context_data(self, *args, **kwargs):
        context = super().get_context_data(*args, **kwargs)
        context['filter'] = self.search_form
        all_students = workspace(self.request).current_students

        assigned_count = all_students.filter(
            admission_student__assigned_as_student=True
        ).count()
        unassigned_count = all_students.filter(
            admission_student__assigned_as_student=False
        ).count()
        alumni_count = all_students.filter(is_alumni=True).count()

        context['stats'] = {
            'total': all_students.count(),
            'assigned': assigned_count,
            'unassigned': unassigned_count,
            'alumni': alumni_count,
        }

        # Pass choices for dynamic options to the template
        context['level_choices'] = self.LEVEL_CHOICES

        return context


@user_passes_test(user_is_admin_su_or_ac_officer)
def student_delete_view(request, pk):
    """Retirer un élève de l'effectif. Ses notes, versements et reçus sont conservés."""
    space = workspace(request)
    student = get_object_or_404(
        Student.objects.filter(admission_student__choosen_department__institute=_school(request)), pk=pk)
    if space.permissions and not space.permissions.can_delete:
        raise PermissionDenied
    if request.method != 'POST':
        return render(request, 'students/confirm_removal.html', {'student': student})
    student.is_dropped = True
    student.save(update_fields=['is_dropped'])
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'status': 'ok'})
    messages.warning(request, f'{student.admission_student.name} est retiré(e) de l’effectif. Son dossier est conservé.')
    return redirect("students:all_student")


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
        return Student.alumnus.filter(admission_student__choosen_department__institute=space.school)

    def get_context_data(self, *args, object_list=None, **kwargs):
        ctx = super().get_context_data(
            *args, object_list=object_list, **kwargs
        )
        alumnus = self.object_list
        f = AlumniFilter(self.request.GET, queryset=alumnus, request=self.request)
        ctx["filter"] = f
        return ctx


@user_passes_test(user_is_student)
def student_my_portal(request, student_id: str):
    if request.user.employee_or_student_id != student_id:
        return HttpResponseNotFound("Page not found!")

    student = Student.objects.get(temporary_id=student_id)

    department = student.admission_student.choosen_department
    subject_group = SubjectGroup.objects.filter(
        department=department, semester=student.semester
    ).first()
    subjects = subject_group.subjects.all() if subject_group else []
    classmates = (
        Student.objects.filter(
            batch=student.batch,
            semester=student.semester,
            admission_student__choosen_department=department,
        )
        .exclude(pk=student.pk)
        .select_related("admission_student")[:50]
    )
    ctx = {
        "student": student,
        "subjects": subjects,
        "classmates": classmates,
    }
    return render(request, "students/my-portal.html", ctx)
