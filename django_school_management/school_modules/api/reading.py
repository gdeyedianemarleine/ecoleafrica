"""Consultations de l'API : classes, absences, bulletins, professeurs et finances, dans vos droits."""
from django.core.exceptions import ValidationError as ModelError
from django.db.models import Count, F, Q
from django_filters import rest_framework as filters
from rest_framework import serializers, viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from django_school_management.academics.models import Department
from django_school_management.api.support import IdFilter, SchoolFilterSet
from django_school_management.teachers.models import Teacher
from .. import bulletins
from ..billing import PAYABLE, balances
from ..finance_lists import previous_balances
from ..models import ClassCapacity, DailyAttendance, FeeInvoice, GradeDeadline, PaymentAllocation, ProfesseurPrincipal
from ..vie_views import accessible_calls
from ..views_finance import direct_balances
from ..workspace import workspace


class Reading:
    """`allowed(space)` reprend la condition de la page correspondante."""
    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.space = workspace(request)
        if not self.space.school or not self.allowed(self.space):
            raise PermissionDenied()

    def get_queryset(self):
        return self.queryset.none() if getattr(self, 'swagger_fake_view', False) else self.rows()


def person(student):
    return {'id': student.pk, 'name': student.admission_student.name,
            'matricule': student.registration_number or student.temporary_id or '',
            'class': str(student.admission_student.choosen_department or '')}


class ClassSerializer(serializers.ModelSerializer):
    students = serializers.SerializerMethodField(help_text='Vide si vos droits ne couvrent pas les dossiers.')
    girls = serializers.SerializerMethodField()
    boys = serializers.SerializerMethodField()
    capacity = serializers.SerializerMethodField(help_text='Plafond fixé par l’école, vide si aucun.')
    main_teacher = serializers.SerializerMethodField()

    class Meta:
        model = Department
        fields = ('id', 'name', 'students', 'girls', 'boys', 'capacity', 'main_teacher')

    def _count(self, row, key):
        space = self.context['view'].space
        if not (space.academic or space.enrollment):
            return None
        if 'counts' not in self.context:
            self.context['counts'] = {item.pop('department'): item for item in space.current_students.order_by().values(
                department=F('admission_student__choosen_department_id')).annotate(
                    students=Count('pk'), girls=Count('pk', filter=Q(admission_student__gender='F')),
                    boys=Count('pk', filter=Q(admission_student__gender='M')))}
        return self.context['counts'].get(row.pk, {}).get(key, 0)

    def get_students(self, row) -> int:
        return self._count(row, 'students')

    def get_girls(self, row) -> int:
        return self._count(row, 'girls')

    def get_boys(self, row) -> int:
        return self._count(row, 'boys')

    def _latest(self, model, name, row):
        """Priorité à la valeur de l'année, puis à la valeur permanente. Une seule requête par liste."""
        if name not in self.context:
            year = self.context['view'].space.session
            found = {}
            for item in model.objects.filter(Q(ac_session=year) | Q(ac_session=None), department__institute=(
                    self.context['view'].space.school)).order_by('ac_session_id', 'pk'):
                if item.ac_session_id or item.department_id not in found:
                    found[item.department_id] = item
            self.context[name] = found
        return self.context[name].get(row.pk)

    def get_capacity(self, row) -> int:
        limit = self._latest(ClassCapacity, 'limits', row)
        return limit.max_students if limit else None

    def get_main_teacher(self, row) -> str:
        chosen = self._latest(ProfesseurPrincipal, 'principals', row)
        return chosen.teacher.name if chosen else ''


class ClassViewSet(Reading, viewsets.ReadOnlyModelViewSet):
    """Classes de l'année qui ont au moins un élève. Une classe naît à l'inscription, jamais par l'API."""
    queryset = Department.objects.all()
    serializer_class = ClassSerializer
    search_fields = ['name']

    def allowed(self, space):
        return space.academic or space.enrollment or space.can_plan

    def rows(self):
        return self.space.populated_departments()


class AbsenceFilter(SchoolFilterSet):
    start = filters.DateFilter(field_name='day', lookup_expr='gte')
    end = filters.DateFilter(field_name='day', lookup_expr='lte')

    class Meta:
        model = DailyAttendance
        fields = ['student', 'department', 'status', 'day']


class AbsenceSerializer(serializers.ModelSerializer):
    student = serializers.SerializerMethodField()
    status_label = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = DailyAttendance
        fields = ('id', 'day', 'student', 'department', 'status', 'status_label', 'note')

    def get_student(self, row) -> dict:
        return person(row.student)


class AbsenceViewSet(Reading, viewsets.ReadOnlyModelViewSet):
    """Appels quotidiens : absents, justifiés et retards. `?status=present` donne les présents."""
    queryset = DailyAttendance.objects.all()
    serializer_class = AbsenceSerializer
    filterset_class = AbsenceFilter

    def allowed(self, space):
        return space.academic

    def rows(self):
        calls = accessible_calls(self.space).select_related('student__admission_student__choosen_department')
        if self.action == 'list' and not self.request.query_params.get('status'):
            calls = calls.exclude(status='present')
        return calls.order_by('-day', '-pk')


class ReportCardViewSet(Reading, viewsets.ViewSet):
    """Moyennes et rangs, calculés comme les bulletins imprimés.

    Paramètres : `class` ou `student`, `term` = 1, 2, 3 ou `annuel`, `year` pour une année d'archives."""

    def allowed(self, space):
        return bulletins.can_issue(space)

    def list(self, request):
        query, space = request.query_params, self.space
        term = query.get('term', '1')
        if term not in ('1', '2', '3', 'annuel'):
            raise serializers.ValidationError({'term': 'Indiquez 1, 2, 3 ou annuel.'})
        params = {'year': query.get('year', ''), 'student': query.get('student', ''),
                  'department': query.get('class', '')}
        try:
            students, chosen = bulletins.selection(space, params)
            cards = (bulletins.annual_cards(space, students) if term == 'annuel'
                     else bulletins.cards_for(space, students, int(term)))
        except ModelError as exc:
            raise serializers.ValidationError(exc.messages)
        locked = {key for key, row in GradeDeadline.calendar(space.school).items() if row.is_locked}
        return Response([self._card(card, term, locked) for card in cards
                         if not chosen or card['student'].pk == int(chosen)])

    @staticmethod
    def _card(card, term, locked):
        data = {'student': person(card['student']), 'class': card['classroom'], 'term': term,
                **{key: card[key] for key in ('average', 'rank', 'size', 'ranked')}, 'class_average': card['mean']}
        if term == 'annuel':
            return {**data, 'term_averages': card['terms'], 'decision': card['decision'], 'published': card['published']}
        return {
            **data, 'locked': int(term) in locked, 'conduct': card['conduct_score'],
            'absence_hours': card['absence_hours'], 'appreciation': card['appreciation'],
            'subjects': [{'name': row.subject.name, 'score_20': row.score_20, 'coefficient': row.coeff,
                          'rank': row.rank, 'teacher': row.teacher_name} for row in card['results']],
        }


class TeacherSerializer(serializers.ModelSerializer):
    designation = serializers.CharField(source='designation.title', read_only=True)

    class Meta:
        model = Teacher
        fields = ('id', 'employee_id', 'name', 'designation', 'mobile', 'email')


class TeacherViewSet(Reading, viewsets.ReadOnlyModelViewSet):
    queryset = Teacher.objects.all()
    serializer_class = TeacherSerializer
    search_fields = ['name', 'employee_id']

    def allowed(self, space):
        return space.management and 'personnel' not in space.denied

    def rows(self):
        return self.space.teachers.select_related('designation').order_by('name', 'pk')


class InvoiceSerializer(serializers.ModelSerializer):
    student = serializers.SerializerMethodField()
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    paid = serializers.SerializerMethodField()
    remaining = serializers.SerializerMethodField()
    overdue = serializers.DecimalField(source='overdue_amount', max_digits=12, decimal_places=2, read_only=True)
    to_reconcile = serializers.BooleanField(source='reconciliation', read_only=True)

    class Meta:
        model = FeeInvoice
        fields = ('id', 'invoice_number', 'invoice_type', 'issue_date', 'due_date', 'student', 'status',
                  'status_label', 'total_amount', 'paid', 'remaining', 'overdue', 'to_reconcile')

    def get_student(self, row) -> dict:
        return person(row.student)

    def get_paid(self, row) -> int:
        return row._allocated

    def get_remaining(self, row) -> int:
        return max(row.total_amount - row._allocated, 0)


class Finance(Reading):
    def allowed(self, space):
        return space.finance


class InvoiceViewSet(Finance, viewsets.ReadOnlyModelViewSet):
    """Factures avec réglé, reste et retard rapprochés. L'encaissement passe par la caisse."""
    queryset = FeeInvoice.objects.all()
    serializer_class = InvoiceSerializer
    filterset_fields = ['student', 'status', 'invoice_type']
    search_fields = ['invoice_number', 'student__admission_student__name', 'student__registration_number']

    def rows(self):
        return self.space.invoices.select_related(
            'student__admission_student__choosen_department').order_by('-issue_date', '-pk')

    def _settled(self, rows):
        found = {row.pk: row for row in balances(self.space.invoices.select_related(
            'student__admission_student__choosen_department').filter(pk__in=[row.pk for row in rows]))}
        return [found[row.pk] for row in rows if row.pk in found]

    def paginate_queryset(self, queryset):
        return self._settled(super().paginate_queryset(queryset))

    def get_object(self):
        return self._settled([super().get_object()])[0]


class ReceiptSerializer(serializers.ModelSerializer):
    student = serializers.SerializerMethodField()
    method_label = serializers.CharField(source='get_payment_method_display', read_only=True)

    class Meta:
        model = PaymentAllocation
        fields = ('id', 'receipt_number', 'payment_date', 'student', 'amount', 'payment_method', 'method_label',
                  'transaction_reference', 'transaction_status')

    def get_student(self, row) -> dict:
        return person(row.student)


class ReceiptViewSet(Finance, viewsets.ReadOnlyModelViewSet):
    """Reçus des factures. Les versements directs sont dans `modules/tuition-payments/`."""
    queryset = PaymentAllocation.objects.all()
    serializer_class = ReceiptSerializer
    filterset_fields = ['student', 'transaction_status', 'payment_method']
    search_fields = ['receipt_number', 'transaction_reference', 'student__admission_student__name']

    def rows(self):
        return PaymentAllocation.objects.filter(
            student__admission_student__choosen_department__institute=self.space.school,
        ).select_related('student__admission_student__choosen_department').order_by('-payment_date', '-pk')


class BalanceViewSet(Finance, viewsets.ViewSet):
    """Restes à payer de l'année et reliquats des années passées, comme dans la comptabilité."""

    def list(self, request):
        space = self.space
        rows = [{'student': person(row['student']), 'year': str(space.session or ''), 'due': row['du'],
                 'paid': row['paid'], 'reduction': row['reduction'], 'remaining': row['reste'],
                 'origin': 'Hors facture'} for row in direct_balances(space, space.current_students)]
        current = space.invoices.filter(status__in=PAYABLE).select_related(
            'fee_schedule__academic_session', 'student__admission_student__choosen_department')
        for invoice in balances(current):
            rest = invoice.total_amount - invoice._allocated
            year = invoice.fee_schedule.academic_session if invoice.fee_schedule else None
            if rest > 0 and not (year and space.session and year.year < space.session.year):
                rows.append({'student': person(invoice.student), 'year': str(year or ''), 'due': invoice.total_amount,
                             'paid': invoice._allocated, 'reduction': 0, 'remaining': rest,
                             'origin': 'À rapprocher' if invoice.reconciliation else f'Facture {invoice.invoice_number}'})
        for student, year, due, paid, rest, origin in previous_balances(space):
            rows.append({'student': person(student), 'year': str(year), 'due': due, 'paid': paid, 'reduction': 0,
                         'remaining': rest, 'origin': origin})
        return Response({'count': len(rows), 'total_remaining': sum(row['remaining'] for row in rows),
                         'results': rows})
