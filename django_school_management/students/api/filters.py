import django_filters

from django_school_management.api.support import IdFilter, SchoolFilterSet
from ..models import Student


class StudentFilterSet(SchoolFilterSet):
    """`department` désigne la classe d'inscription de l'élève."""
    department = IdFilter(field_name='admission_student__choosen_department')
    start_date = django_filters.DateFilter(field_name='created', lookup_expr='date__gte')
    end_date = django_filters.DateFilter(field_name='created', lookup_expr='date__lte')

    class Meta:
        model = Student
        fields = ['batch', 'is_alumni', 'is_dropped']
