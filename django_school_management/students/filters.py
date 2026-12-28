import django_filters

from django_school_management.students.models import Student
from django_school_management.school_modules.workspace import workspace


class AlumniFilter(django_filters.FilterSet):
    class Meta:
        model = Student
        fields = [
            'admission_student__name',
            'admission_student__choosen_department',
            'roll',
            'ac_session',
            'batch'
        ]

    def __init__(self, *args, **kwargs):
        request = kwargs.pop('request', None)
        super(AlumniFilter, self).__init__(*args, **kwargs)
        self.filters['admission_student__name'].label = 'Nom'
        if request:
            space = workspace(request)
            departments = space.populated_departments()
            classes = self.filters['admission_student__choosen_department']
            classes.queryset = departments
            classes.label = space.school.department_label
            self.filters['batch'].queryset = self.filters['batch'].queryset.filter(
                department__in=departments, pk__in=space.current_students.values('batch_id'))
        self.filters['roll'].label = 'Numéro'
        self.filters['batch'].label = 'Promotion'
        self.filters['ac_session'].label = 'Année scolaire'
