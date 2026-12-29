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


# Modules ajoutés par l'école qui affichent des élèves.
PUPIL_MODULES = ('photos', 'statistiques', 'recherche', 'fiches_examens', 'exports_excel', 'autres_actions', 'sms', 'profs',
                 'impressions', 'communication')


class Workspace:
    def __init__(self, request):
        self.request = request
        self.user = user = request.user
        self.ended_on = None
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
        # Le remplaçant perd l'accès dès le lendemain de son dernier jour, sans intervention.
        if self.staff_access and self.staff_access.expired:
            self.ended_on, self.school, self.role = self.staff_access.ends_on, None, ''

    @property
    def label(self):
        if not self.school:
            return 'Sans établissement actif'
        return dict(self.user.REQUESTED_ACCOUNT_TYPE_CHOICES).get(self.role, 'Compte sans affectation')

    @property
    def management(self):
        return self.role in ('admin', 'director', 'directeur_general', 'fondateur')

    # --- Droits fins : voir droits.py et docs/DROITS.md ------------------------------------------

    @cached_property
    def staff_access(self):
        """Fin d'accès et classes suivies ; la direction n'est jamais concernée."""
        from .role_policy import DIRECTION
        if not self.school or self.role in DIRECTION or self.role in ('student', 'parent', 'subscriber', ''):
            return None
        from .droits import staff_access
        return staff_access(self.school, self.user)

    @cached_property
    def settings(self):
        from .droits import Settings
        return Settings(self.school, self.role if self.school else '', self.user.pk)

    @cached_property
    def raw_permissions(self):
        """Ancien profil du compte, commun à toutes ses écoles."""
        from .models import UserModulePermission
        return UserModulePermission.objects.filter(user=self.user).first()

    @property
    def profile_limits(self):
        """Ancien profil encore appliqué ici : l'école peut lui préférer les droits du rôle."""
        return None if self.staff_access and self.staff_access.follow_role else self.raw_permissions

    @cached_property
    def permissions(self):
        """Profil global d'origine, ou droits du module affiché dès que l'école a réglé des droits."""
        if not self.settings and not (self.staff_access and self.staff_access.follow_role):
            return self.raw_permissions
        from .droits import ModuleActions
        return ModuleActions(self)

    @cached_property
    def denied(self):
        from .role_policy import restrictions
        excluded = set(self.settings.closed)
        excluded.update(UserMenuPermission.objects.filter(
            Q(institute=self.school) | Q(institute=None), user=self.user, granted=False).values_list('menu_item', flat=True))
        personal = self.settings.modules(self.settings.user_grants)
        return restrictions(self.role, self.profile_limits, excluded,
                            personal | self.settings.modules(self.settings.role_grants), personal)

    @cached_property
    def focus(self):
        """Module de la page ou de la ressource demandée ('' si elle n'en a pas)."""
        from .access import module_of
        return module_of(getattr(self.request, 'resolver_match', None))

    def opened(self, module, action='view'):
        """Droit ajouté par l'école, hors du profil habituel du rôle."""
        key = (module, action)
        return bool(
            self.school and (key in self.settings.user_grants or key in self.settings.role_grants)
            and key not in self.settings.refused and module not in self.denied
        )

    def added(self, module, action='view'):
        """Module étranger au métier du rôle, que l'école lui a confié avec cette action."""
        from .role_policy import in_profile
        return not in_profile(self.role, module) and self.opened(module) and self.opened(module, action)

    @property
    def planner(self):
        """Préparer l'emploi du temps des classes."""
        return (self.management or self.role in ('academic_officer', 'directeur_etudes')
                or any(self.added('emploi_du_temps', action) for action in ('create', 'edit', 'delete')))

    def allows(self, module, action):
        """L'action est-elle permise à qui peut déjà ouvrir le module ? (sans contrôler l'ouverture)"""
        from .role_policy import VIEW_ONLY, actions_of, in_profile, validates
        if (module, action) in self.settings.refused:
            return False
        if action == 'validate' and 'validate' not in actions_of(module, self.role):
            return False
        if (module, action) in self.settings.user_grants:
            return True
        # Ces modules n'ont qu'un droit : les ouvrir donne leurs documents.
        if module in VIEW_ONLY and self.added(module):
            return True
        flag = action == 'validate' and 'edit' or action
        if self.profile_limits and not getattr(self.profile_limits, 'can_' + flag, True):
            return False
        if action == 'validate' and (module, action) not in self.settings.role_grants:
            return validates(self.role, module)
        # Un module ajouté ne donne que les actions cochées.
        return (module, action) in self.settings.role_grants or in_profile(self.role, module) or not self.opened(module)

    def can(self, module, action='view'):
        """Question unique pour toutes les vues : `space.can('photos', 'edit')`."""
        if not self.school or module in self.denied:
            return False
        from .role_policy import in_profile
        if not in_profile(self.role, module) and not self.opened(module):
            return False
        if action == 'view':
            return True
        if self.role in ('student', 'parent'):
            return False
        if action == 'export' and 'exports_excel' in self.denied:
            return False
        return self.allows(module, action)

    def require(self, module, action='view'):
        if not self.can(module, action):
            from .droits import refusal
            raise refusal(self, module, action)

    def leads(self, *modules):
        """Pages réservées à la direction : elle-même, ou un agent à qui elle a ouvert le module."""
        from .role_policy import BASE
        if not self.school or self.denied.intersection(modules):
            return False
        return self.management or all(module not in BASE and self.opened(module) for module in modules)

    @cached_property
    def scope(self):
        """Classes suivies par cet agent, ou None s'il suit toute l'école."""
        from .role_policy import SCOPED_ROLES, canonical
        access = self.staff_access
        if not access or canonical(self.role) not in SCOPED_ROLES:
            return None
        chosen = set(access.departments.values_list('pk', flat=True))
        if not chosen and not access.levels:
            return None
        from .classes_ecole import decouper
        return {pk for pk, name in Department.objects.filter(institute=self.school).values_list('pk', 'name')
                if pk in chosen or decouper(name)[0] in access.levels}

    def limit(self, queryset, department='admission_student__choosen_department'):
        """Appliquer les classes suivies à une liste lue sans passer par `students`."""
        return queryset if self.scope is None else queryset.filter(**{department + '__in': self.scope})

    def level_open(self, level):
        """Niveau proposé à l'inscription par un agent limité à certaines classes."""
        if self.scope is None or level in self.staff_access.levels:
            return True
        from .classes_ecole import decouper
        return level in {decouper(name)[0] for name in self.departments.values_list('name', flat=True)}

    @property
    def can_grade(self):
        from .role_policy import EDUCATORS
        return self.academic and self.role not in EDUCATORS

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
        return self.finance and self.allows('comptabilite', 'create') and self.policy.finance_mode == 'open'

    @property
    def can_create_schedule(self):
        return self.can_plan and self.planner and self.allows('emploi_du_temps', 'create')

    @property
    def can_plan(self):
        return (self.academic_role or self.role == 'student' or self.opened('emploi_du_temps')) and 'emploi_du_temps' not in self.denied

    @property
    def profile(self):
        return self.school and 'personnel' not in self.denied

    @property
    def pointage(self):
        from .personnel_forms import NON_STAFF
        return self.profile and self.role not in NON_STAFF

    @property
    def configure(self):
        return (self.management or self.role == 'informaticien' or self.opened('parametrage')) and 'parametrage' not in self.denied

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
        return self.school and (self.management or self.role == 'econome' or self.opened('etablissement')) and 'etablissement' not in self.denied

    @property
    def payroll(self):
        return self.finance and (self.management or self.role in ('accountant', 'comptable', 'econome')) and 'payroll' not in self.denied

    @property
    def staff_time(self):
        return (self.management or self.role == 'informaticien' or self.opened('staff_time')) and 'staff_time' not in self.denied

    @property
    def desps(self):
        return (self.management or self.role in ('academic_officer', 'informaticien', 'directeur_etudes')
                or self.opened('controle_desps')) and 'controle_desps' not in self.denied

    @property
    def enrollment(self):
        return (self.management or self.role in ('academic_officer', 'secretaire', 'directeur_etudes')
                or self.opened('inscription')) and (
            'inscription' not in self.denied
        )

    @property
    def departments(self):
        if not self.school:
            return Department.objects.none()
        departments = Department.objects.filter(institute=self.school)
        if self.scope is not None:
            departments = departments.filter(pk__in=self.scope)
        if self.role == 'teacher':
            return departments.filter(
                Q(pk__in=self.assignments.values('department_id'))
                | Q(pk__in=self.assignments.values('batch__department_id'))
                | Q(pk__in=[pk for pk, _, _ in self.homerooms])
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
        return (self.management or self.role in ('accountant', 'econome', 'comptable', 'caissiere')
                or self.opened('comptabilite')) and (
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
        return (self.academic_role or self.opened('notes')) and 'notes' not in self.denied

    @cached_property
    def students(self):
        if not self.school:
            return Student.objects.none()
        students = Student.objects.filter(
            admission_student__choosen_department__institute=self.school
        ).select_related('admission_student', 'admission_student__choosen_department', 'batch', 'semester')
        identifier = self.user.employee_or_student_id
        if self.role == 'teacher' and identifier and self.academic:
            return self.for_assignments(self.assignments, self.homerooms)
        if self.role == 'student' and identifier:
            return students.filter(registration_number=identifier)
        students = self.limit(students)
        if self.role != 'teacher' and (self.academic or self.finance or self.enrollment or self.desps
                                       or any(self.opened(module) for module in PUPIL_MODULES)):
            return students
        return students.none()

    @property
    def assignments(self):
        return TeacherAssignment.objects.filter(
            teacher__institute=self.school, teacher__employee_id=self.user.employee_or_student_id or None
        )

    @cached_property
    def homerooms(self):
        """Classes du primaire et du préscolaire confiées à ce maître cette année, même sans affectation par matière.

        Mêmes règles que les compositions : (classe, division, divisions confiées à un autre maître).
        Au secondaire, la désignation du professeur principal n'ouvre rien de plus.
        """
        if self.role != 'teacher' or not self.user.employee_or_student_id or not self.session:
            return []
        from .primaire import LEVELS
        from .teaching_rules import current_principals
        from .views_stats_inscription import _division
        principals = current_principals(self.school)
        mine = [row for row in principals.filter(teacher__in=self.teachers).values_list(
            'department_id', 'classe_indice', 'department__name') if _division(row[2])[0] in LEVELS]
        if not mine:
            return []
        others = {}
        for pk, index in principals.filter(department__in=[row[0] for row in mine]).exclude(
                teacher__in=self.teachers).exclude(classe_indice='').values_list('department_id', 'classe_indice'):
            others.setdefault(pk, []).append(index)
        return [(pk, index, others.get(pk, [])) for pk, index, _ in mine]

    def for_assignments(self, assignments, homerooms=()):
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
        for department, index, others in homerooms:
            rule = Q(admission_student__choosen_department_id=department, ac_session=self.session)
            if index:
                rule &= Q(extended_profile__classe_indice=index)
            elif others:
                rule &= Q(extended_profile=None) | ~Q(extended_profile__classe_indice__in=others)
            scope |= rule
        return students.filter(scope)

    @property
    def invoices(self):
        if not self.finance:
            raise PermissionDenied
        return self.limit(FeeInvoice.objects.filter(
            institute=self.school, student__admission_student__choosen_department__institute=self.school
        ), 'student__admission_student__choosen_department').select_related('student__admission_student', 'student__batch__department', 'fee_schedule')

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
        return (self.management and self.academic or self.opened('statistiques')) and 'statistiques' not in self.denied

    @property
    def impressions(self):
        return self.can('impressions') and self.allows('impressions', 'print')

    @property
    def sms(self):
        return (self.management or self.finance or self.opened('sms')) and 'sms' not in self.denied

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
        request.space = space = workspace(request)
        # Ailleurs que dans les modules de l'école, la vue ne distingue pas les actions : direction seulement.
        match = getattr(request, 'resolver_match', None)
        if not space.management and not (
                match and match.namespace == 'school_modules' and space.focus and space.leads(space.focus)):
            from .droits import refusal
            raise refusal(space, space.focus)
        return view(request, *args, **kwargs)

    return checked
