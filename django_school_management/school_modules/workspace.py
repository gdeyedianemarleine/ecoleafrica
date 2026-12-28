"""Périmètre de travail de l'utilisateur pour l'école sélectionnée."""

from functools import cached_property

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils import timezone

from django_school_management.accounts.views_school_auth import (
    SESSION_SCHOOL_ID_KEY,
    get_selected_school_from_session,
)
from django_school_management.students.models import Student
from .models import (
    Department,
    FeeInvoice,
    StudentConductAbsence,
    Teacher,
    TeacherAssignment,
    UserMenuPermission,
    UserSchoolMembership,
)


class Workspace:
    def __init__(self, request):
        self.user = user = request.user
        selected = request.session.get(SESSION_SCHOOL_ID_KEY)
        self.school = get_selected_school_from_session(request) if selected else user.institute
        self.role = ''
        if user.is_superuser:
            # Le super-admin administre la plateforme, sans lire les données ni les salaires d'une école.
            self.school = None
            return
        if not self.school or not self.school.active or not user.is_active or user.approval_status != 'a':
            self.school = None
            return
        membership = UserSchoolMembership.objects.filter(user=user, institute=self.school).first()
        if membership and membership.is_active:
            self.role = membership.role
        elif not membership and self.school.pk == user.institute_id:
            self.role = user.requested_role
        else:
            self.school = None

    @property
    def label(self):
        if not self.school:
            return 'Sans établissement actif'
        return dict(self.user.REQUESTED_ACCOUNT_TYPE_CHOICES).get(self.role, 'Compte sans affectation')

    @property
    def management(self):
        return self.role in ('admin', 'director', 'directeur_general', 'fondateur')

    @cached_property
    def denied(self):
        denied = set(
            UserMenuPermission.objects.filter(
                Q(institute=self.school) | Q(institute=None), user=self.user, granted=False
            ).values_list('menu_item', flat=True)
        )

        from .role_policy import restrictions
        return restrictions(self.role, self.permissions, denied)

    @property
    def can_grade(self):
        from .role_policy import EDUCATORS
        return self.academic and self.role not in EDUCATORS

    @cached_property
    def permissions(self):
        from .models import UserModulePermission
        return UserModulePermission.objects.filter(user=self.user).first()

    @cached_property
    def policy(self):
        from .models import SchoolPolicy
        return SchoolPolicy.objects.filter(institute=self.school).first() or SchoolPolicy(institute=self.school)

    @property
    def can_create(self):
        return not self.permissions or self.permissions.can_create

    @property
    def can_edit(self):
        return not self.permissions or self.permissions.can_edit

    @property
    def can_print(self):
        return not self.permissions or self.permissions.can_print

    @property
    def can_export(self):
        return 'exports_excel' not in self.denied and (not self.permissions or self.permissions.can_export)

    @property
    def can_add_staff(self):
        return (self.school and self.role in ('admin', 'academic_officer')
                and self.role == self.user.requested_role and 'droits' not in self.denied
                and self.can_create)

    @property
    def can_collect(self):
        return self.finance and self.can_create and self.policy.finance_mode == 'open'

    @property
    def can_create_schedule(self):
        return self.can_plan and self.can_create and (
            self.management or self.role in ('academic_officer', 'directeur_etudes')
        )

    @property
    def can_plan(self):
        return (self.academic_role or self.role == 'student') and 'emploi_du_temps' not in self.denied

    @property
    def profile(self):
        return self.school and 'personnel' not in self.denied

    @property
    def pointage(self):
        from .personnel_forms import NON_STAFF
        return self.profile and self.role not in NON_STAFF

    @property
    def configure(self):
        return (self.management or self.role == 'informaticien') and 'parametrage' not in self.denied

    @cached_property
    def offre(self):
        from .enseignements import Offre
        return Offre(self.school)

    @cached_property
    def technical(self):
        from .school_setup import teaching_types
        return bool(self.school and {'technique', 'professionnel'}.intersection(teaching_types(self.school)))

    @property
    def patrimoine(self):
        return self.school and (self.management or self.role == 'econome') and 'etablissement' not in self.denied

    @property
    def payroll(self):
        return self.finance and (self.management or self.role in ('accountant', 'comptable', 'econome')) and 'payroll' not in self.denied

    @property
    def staff_time(self):
        return (self.management or self.role == 'informaticien') and 'staff_time' not in self.denied

    @property
    def desps(self):
        return (self.management or self.role in ('academic_officer', 'informaticien', 'directeur_etudes')) and 'controle_desps' not in self.denied

    @property
    def enrollment(self):
        return (self.management or self.role in ('academic_officer', 'secretaire', 'directeur_etudes')) and (
            'inscription' not in self.denied
        )

    @property
    def departments(self):
        if not self.school:
            return Department.objects.none()
        departments = Department.objects.filter(institute=self.school)
        if self.role == 'teacher':
            return departments.filter(
                Q(pk__in=self.assignments.values('department_id'))
                | Q(pk__in=self.assignments.values('batch__department_id'))
            )
        if self.role == 'student':
            return departments.filter(pk__in=self.students.values('admission_student__choosen_department_id'))
        return departments

    @property
    def teachers(self):
        teachers = Teacher.objects.filter(institute=self.school)
        if self.role == 'teacher':
            return teachers.filter(employee_id=self.user.employee_or_student_id or None)
        return teachers

    @property
    def finance(self):
        return (self.management or self.role in ('accountant', 'econome', 'comptable', 'caissiere')) and (
            'comptabilite' not in self.denied
        )

    @property
    def academic_role(self):
        return (
            self.management
            or self.role in ('academic_officer', 'directeur_etudes', 'educator', 'educateur', 'teacher')
        )

    @property
    def academic(self):
        return self.academic_role and 'notes' not in self.denied

    @cached_property
    def students(self):
        if not self.school:
            return Student.objects.none()
        students = Student.objects.filter(
            admission_student__choosen_department__institute=self.school
        ).select_related('admission_student', 'admission_student__choosen_department', 'batch', 'semester')
        identifier = self.user.employee_or_student_id
        if self.role == 'teacher' and identifier and self.academic:
            return self.for_assignments(self.assignments)
        if self.role == 'student' and identifier:
            return students.filter(registration_number=identifier)
        if self.role != 'teacher' and (self.academic or self.finance or self.enrollment or self.desps):
            return students
        return students.none()

    @property
    def assignments(self):
        return TeacherAssignment.objects.filter(
            teacher__institute=self.school, teacher__employee_id=self.user.employee_or_student_id or None
        )

    def for_assignments(self, assignments):
        students = Student.objects.filter(
            admission_student__choosen_department__institute=self.school
        ).select_related('admission_student', 'admission_student__choosen_department', 'semester', 'batch')
        scope = Q(pk__in=[])
        for assignment in assignments:
            if not assignment.batch_id and not assignment.department_id:
                continue
            rule = Q()
            if assignment.department_id:
                rule &= Q(admission_student__choosen_department_id=assignment.department_id)
            if assignment.batch_id:
                rule &= Q(batch_id=assignment.batch_id)
            if assignment.semester_id:
                rule &= Q(semester_id=assignment.semester_id)
            scope |= rule
        return students.filter(scope)

    @property
    def invoices(self):
        if not self.finance:
            raise PermissionDenied
        return FeeInvoice.objects.filter(
            institute=self.school, student__admission_student__choosen_department__institute=self.school
        ).select_related('student__admission_student', 'student__batch__department', 'fee_schedule')

    @cached_property
    def open_invoices(self):
        """Factures à régler avec leur solde rapproché, calculées une seule fois par page."""
        from .billing import PAYABLE, balances
        return balances(self.invoices.select_related('fee_schedule__academic_session', 'ac_session').filter(status__in=PAYABLE))

    @cached_property
    def session(self):
        from .school_setup import school_session
        return school_session(self.school) if self.school else None

    @property
    def current_students(self):
        return self.students.filter(ac_session=self.session) if self.session else self.students

    def populated_departments(self, students=None):
        # Restreindre le sélecteur au même périmètre que la liste affichée.
        if students is not None:
            roster = students
        elif self.can_plan and not self.academic and self.role != 'student':
            # Le droit de consulter le planning ne donne pas accès aux dossiers.
            # La liste externe reste limitée aux classes attribuées à cet utilisateur.
            roster = Student.objects.filter(
                admission_student__choosen_department__institute=self.school, ac_session=self.session,
            )
        else:
            roster = self.current_students
        from .classes_ecole import par_ordre
        return par_ordre(self.departments.filter(
            pk__in=roster.order_by().values('admission_student__choosen_department_id')))

    @property
    def statistics(self):
        return self.management and self.academic and 'statistiques' not in self.denied

    @property
    def impressions(self):
        return self.academic and 'impressions' not in self.denied and self.can_print

    def dashboard(self):
        today = timezone.localdate()
        students = self.current_students
        classes = self.populated_departments(students)
        data = {'today': today, 'school_year': self.session}
        if self.role == 'student':
            from .models import AnnouncementReceipt, DevoirMaison, TimetableSlot

            if 'communication' not in self.denied:
                data['unread'] = AnnouncementReceipt.objects.filter(
                    student__in=self.students, announcement__institute=self.school, read_at__isnull=True
                ).count()

            if self.can_plan:
                data['lessons'] = TimetableSlot.objects.filter(
                    department__in=classes, day_of_week=today.isoweekday()
                ).select_related('subject').order_by('start_time', 'pk')
        if self.role == 'student' and not {'notes', 'devoirs'} & self.denied:
            data['homework'] = (
                DevoirMaison.objects.filter(department__in=classes, due_date__gte=today)
                .select_related('subject')
                .order_by('due_date')[:6]
            )
        if self.enrollment and not self.academic:
            data.update(total_students=students.count(), total_departments=classes.count())
        if self.academic or (self.role == 'student' and 'notes' not in self.denied):
            from .models import DailyAttendance
            records = StudentConductAbsence.objects.filter(student__in=students)
            daily = DailyAttendance.objects.filter(
                institute=self.school, student__in=students, department__in=classes, day__range=(today.replace(day=1), today),
                status__in=[DailyAttendance.Status.ABSENT, DailyAttendance.Status.EXCUSED],
            )
            month = records.filter(month_label=today.strftime('%Y-%m'))
            data.update(
                total_students=students.count(),
                total_departments=classes.count(),
                total_teachers=(
                    Teacher.objects.filter(institute=self.school).count() if self.management else None
                ),
                absences=students.filter(
                    Q(pk__in=month.filter(absence_hours__gt=0).values('student_id'))
                    | Q(pk__in=daily.values('student_id'))
                ).count(),
                recent_calls=daily.select_related('student__admission_student').order_by('-day','-pk')[:5],
                recent_records=records.select_related('student__admission_student').order_by('-modified')[:5],
            )
        if self.finance:
            open_invoices = [inv for inv in self.open_invoices if inv.first_amount]
            open_invoices.sort(key=lambda inv: (inv.first_due, inv.pk))
            data.update(
                overdue=sum(inv.overdue_amount > 0 for inv in open_invoices),
                open_count=len(open_invoices),
                next_invoices=open_invoices[:5],
            )
        from .assistant import Assistant, available
        if available(self):
            data['alerts'] = Assistant(self).alerts()
        return data


def workspace(request):
    if not hasattr(request, '_workspace'):
        request._workspace = Workspace(request)
    return request._workspace


def management_required(view):
    from functools import wraps
    from django.contrib.auth.decorators import login_required

    @login_required
    @wraps(view)
    def checked(request, *args, **kwargs):
        request.space = workspace(request)
        if not request.space.management:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return checked
