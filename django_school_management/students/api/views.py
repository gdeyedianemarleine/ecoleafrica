"""Élèves et demandes d'admission de l'école sélectionnée.

L'inscription, la correction d'une fiche et l'admission passent par les pages de l'école : elles créent la
classe, le dossier annuel et les tarifs ensemble. L'API lit ces données et gère seulement l'effectif.
"""
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db.models import Count, F, Q
from django.db.models.functions import TruncMonth
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from django_school_management.school_modules.workspace import workspace
from ..models import AdmissionStudent, Student
from ..views.students_views import can_remove
from .filters import StudentFilterSet
from .serializers import AdmissionStudentSerializer, StudentBulkActionSerializer, StudentSerializer


class StudentViewSet(viewsets.ReadOnlyModelViewSet):
    """Élèves de l'année en cours. `?status=dropped` et `?status=alumni` donnent les anciens élèves."""
    queryset = Student.objects.all()
    serializer_class = StudentSerializer
    permission_classes = [IsAuthenticated]
    filterset_class = StudentFilterSet
    search_fields = ['admission_student__name', 'admission_student__email', 'roll', 'registration_number']
    ordering_fields = ['created', 'roll', 'registration_number', 'admission_student__name']
    ordering = ['-created', '-pk']
    module = 'inscription'

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        space = workspace(self.request)
        if not space.school or not (space.academic or space.enrollment):
            raise PermissionDenied
        students, wanted = space.current_students, self.request.query_params.get('status')
        if wanted in ('dropped', 'alumni'):
            if not (space.management or space.enrollment):
                raise PermissionDenied
            students = self._former(space).filter(**{'is_' + wanted: True})
        return students.select_related('admission_student__choosen_department__head', 'batch__department', 'batch__year')

    @staticmethod
    def _former(space):
        # Le gestionnaire courant écarte les élèves sortis de l'effectif.
        return space.limit(Student._base_manager.filter(admission_student__choosen_department__institute=space.school))

    @action(detail=False, methods=['post'])
    def bulk_action(self, request):
        """`deactivate` ou `delete` : retirer de l'effectif sans rien effacer. `activate` : réintégrer.
        `assign_batch` : changer de groupe à l'intérieur de la même classe."""
        from django_school_management.academics.models import Batch
        from django_school_management.school_modules.transfers import departed

        space = workspace(request)
        if not (space.management or space.enrollment):
            raise PermissionDenied
        serializer = StudentBulkActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        allowed = space.can_edit if data['action'] in ('activate', 'assign_batch') else can_remove(space)
        if not allowed:
            raise PermissionDenied
        wanted = {'pk__in': data['student_ids']}
        if data['action'] == 'activate':
            students = self._former(space).filter(is_dropped=True, **wanted)
            # Un élève transféré ne revient que par un transfert de retour.
            count = students.exclude(pk__in=departed(students).values('pk')).update(is_dropped=False)
            message = f'{count} élève(s) réintégré(s).'
        elif data['action'] == 'assign_batch':
            students = space.current_students.filter(**wanted)
            batch = Batch.objects.filter(
                pk=data['batch_id'], department__in=space.departments, year=space.session).first()
            if not batch or students.exclude(admission_student__choosen_department=batch.department).exists():
                raise serializers.ValidationError('Groupe incompatible avec la classe des élèves.')
            count = students.select_related(None).update(batch=batch)
            message = f'{count} élève(s) placé(s) dans le groupe.'
        else:
            count = space.current_students.filter(**wanted).select_related(None).update(is_dropped=True)
            message = f'{count} élève(s) retiré(s) de l’effectif.'
        return Response({'message': message, 'affected_count': count})

    @action(detail=False, methods=['get'])
    def analytics(self, request):
        """
        Get student analytics:
        - Total students by status
        - Students by department
        - Admission trends
        - Demographics
        """
        space = workspace(request)
        if not space.statistics:
            raise PermissionDenied
        students = space.current_students
        total_students = active_students = students.count()
        history = space.limit(Student._base_manager.filter(admission_student__choosen_department__institute=space.school))
        alumni_students = history.filter(is_alumni=True).count()
        dropped_students = history.filter(is_dropped=True).count()

        # Conserver la clé publique même si la promotion est antérieure à un changement de classe.
        department_stats = students.values(
            batch__department__name=F('admission_student__choosen_department__name')
        ).annotate(count=Count('id')).order_by('-count')

        # Admission trends (last 12 months)
        twelve_months_ago = timezone.now() - timedelta(days=365)
        admission_trends = students.filter(
            created__gte=twelve_months_ago
        ).annotate(
            month=TruncMonth('created')
        ).values('month').annotate(count=Count('id')).order_by('month')
        
        # Recent admissions
        recent_admissions = AdmissionStudent.objects.filter(
            choosen_department__in=space.populated_departments(),
            created__gte=timezone.now() - timedelta(days=30)
        ).count()
        
        return Response({
            'overview': {
                'total_students': total_students,
                'active_students': active_students,
                'alumni_students': alumni_students,
                'dropped_students': dropped_students,
                'recent_admissions': recent_admissions
            },
            'department_distribution': list(department_stats),
            'admission_trends': list(admission_trends)
        })

    @action(detail=True, methods=['get'])
    def academic_history(self, request, pk=None):
        """Résultats annuels validés, notes de toutes les années et appels de l'élève, selon vos droits."""
        from django_school_management.result.models import Result
        from django_school_management.school_modules.models import AnnualAcademicResult
        from django_school_management.school_modules.vie_views import accessible_calls

        student, space = self.get_object(), workspace(request)
        records, results, calls = [], [], []
        if space.can_grade:
            annual = AnnualAcademicResult.objects.filter(
                institute=space.school, student=student,
                validation_status__in=[AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED])
            records = annual.order_by('-academic_session__year').values(
                'academic_session__year', 'level_code', 'classe_label', 'avg_t1', 'avg_t2', 'avg_t3', 'mga',
                'council_decision')
            # Un professeur voit ses matières de l'année en cours ; la direction voit toutes les années.
            marks = (Result.objects.filter(subject__in=space.assignments.values('subject_id'))
                     if space.role == 'teacher' else Result.every_year)
            marks = marks.filter(student=student).select_related('subject', 'semester', 'ac_session', 'scale_record')
            results = [{
                'year': str(mark.ac_session or student.ac_session), 'term': mark.semester.number,
                'subject': mark.subject.name,
                'score_20': mark.scale_record.normalized_20 if hasattr(mark, 'scale_record') else mark.total_marks,
            } for mark in marks.order_by('semester__number', 'subject__name')]
        if space.academic:
            calls = accessible_calls(space).filter(student=student).exclude(status='present').values(
                'day', 'status', 'note')
        return Response({
            'student': self.get_serializer(student).data, 'academic_records': list(records),
            'results': results, 'attendance': list(calls),
        })

    @action(detail=False, methods=['get'])
    def export(self, request):
        """Classeur Excel de la liste, avec les mêmes filtres que la consultation."""
        from django_school_management.school_modules.services import export_tabular_response

        space = workspace(request)
        # Même règle que « Génération en Excel » : la liste porte le téléphone des responsables.
        if not space.can_export or not space.leads('exports_excel'):
            raise PermissionDenied
        rows = [[
            student.registration_number or student.temporary_id or student.roll or '', student.admission_student.name,
            student.admission_student.get_gender_display(), str(student.admission_student.choosen_department or ''),
            student.admission_student.date_of_birth, student.guardian_mobile,
        ] for student in self.filter_queryset(self.get_queryset())]
        return export_tabular_response(
            'eleves', ['Matricule', 'Nom et prénoms', 'Sexe', 'Classe', 'Date de naissance', 'Contact du responsable'], rows)


class AdmissionStudentViewSet(viewsets.ReadOnlyModelViewSet):
    """Demandes d'admission. La décision et l'inscription se prennent dans « Inscriptions »."""
    queryset = AdmissionStudent.objects.all().select_related('department_choice')
    serializer_class = AdmissionStudentSerializer
    permission_classes = [IsAuthenticated]
    filterset_fields = ['department_choice', 'admitted', 'paid']
    search_fields = ['name', 'email', 'mobile_number']
    ordering_fields = ['name', 'created', 'gpa']
    ordering = ['-created']

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return self.queryset.none()
        space = workspace(self.request)
        if not space.school or not space.enrollment:
            raise PermissionDenied
        # Les demandes d’entrée doivent rester accessibles avant la première inscription.
        return space.limit(super().get_queryset().filter(
            department_choice__institute=space.school), 'department_choice')

    @action(detail=False, methods=['get'])
    def statistics(self, request):
        """
        Get admission statistics
        """
        space = workspace(request)
        if not space.enrollment:
            raise PermissionDenied
        applications = space.limit(
            AdmissionStudent.objects.filter(department_choice__institute=space.school), 'department_choice')
        total_applications = applications.count()
        admitted_count = applications.filter(admitted=True).count()
        paid_count = applications.filter(paid=True).count()
        pending_count = total_applications - admitted_count
        
        # Applications by department
        dept_stats = applications.filter(department_choice__in=space.populated_departments()).values('department_choice__name').annotate(
            count=Count('id'),
            admitted=Count('id', filter=Q(admitted=True))
        ).order_by('-count')
        
        return Response({
            'total_applications': total_applications,
            'admitted_count': admitted_count,
            'paid_count': paid_count,
            'pending_count': pending_count,
            'conversion_rate': round((admitted_count / total_applications * 100) if total_applications > 0 else 0, 2),
            'department_stats': list(dept_stats)
        })
