"""Consultation des pointages : passages, journées et pointeuses, dans vos droits."""
from django.db.models import Q
from django_filters import rest_framework as filters
from rest_framework import serializers, viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from django_school_management.api.support import SchoolFilterSet
from ..planning import selected
from ..pointeuses_jour import GROUPS, day_rows, group_of, may_see, pupils
from ..presence import bounds, local
from ..presence_models import ClockDevice, Passage
from .reading import Reading, person


class PassageFilter(SchoolFilterSet):
    start = filters.DateFilter(method='since')
    end = filters.DateFilter(method='until')

    class Meta:
        model = Passage
        fields = ['student', 'device', 'method']

    def since(self, rows, name, value):
        return rows.filter(at__gte=bounds(value)[0])

    def until(self, rows, name, value):
        return rows.filter(at__lt=bounds(value)[1])


class PassageSerializer(serializers.ModelSerializer):
    at = serializers.SerializerMethodField()
    student = serializers.SerializerMethodField()
    staff = serializers.SerializerMethodField(help_text='Nom du salarié, vide pour un élève.')
    refused = serializers.CharField(read_only=True, help_text='Motif du refus. Un passage refusé ne compte pas comme présence.')
    device = serializers.CharField(source='device.name', default='', read_only=True)

    class Meta:
        model = Passage
        fields = ('id', 'at', 'pin', 'student', 'staff', 'direction', 'method', 'device', 'refused')

    def get_at(self, row) -> str:
        return local(row.at).isoformat()

    def get_student(self, row) -> dict:
        return person(row.student) if row.student_id else None

    def get_staff(self, row) -> str:
        if row.user_id:
            return row.user.get_full_name() or row.user.username
        if row.teacher_id:
            return row.teacher.name
        return row.staff_file.name if row.staff_file_id else ''


class PassageViewSet(Reading, viewsets.ReadOnlyModelViewSet):
    """Passages reçus. `?start=` et `?end=` limitent la période."""
    queryset = Passage.objects.all()
    serializer_class = PassageSerializer
    filterset_class = PassageFilter

    def allowed(self, space):
        return space.academic or space.staff_time

    def rows(self):
        scope = pupils(self.space)
        if self.space.staff_time:
            scope |= Q(student=None)
        return Passage.objects.filter(scope, institute=self.space.school).select_related(
            'student__admission_student__choosen_department', 'user', 'teacher', 'staff_file', 'device',
        ).order_by('-at', '-pk')


class ClockDeviceSerializer(serializers.ModelSerializer):
    class Meta:
        model = ClockDevice
        fields = ('id', 'name', 'serial', 'mode', 'direction', 'location', 'enabled', 'last_seen')


class ClockDeviceViewSet(Reading, viewsets.ReadOnlyModelViewSet):
    """Pointeuses de l'école. La clé n'est jamais renvoyée."""
    queryset = ClockDevice.objects.all()
    serializer_class = ClockDeviceSerializer

    def allowed(self, space):
        return space.staff_time

    def rows(self):
        return ClockDevice.objects.filter(institute=self.space.school)


class DayPresenceViewSet(Reading, viewsets.ViewSet):
    """Arrivées et départs d'un jour. `?group=eleves|enseignants|administratifs`, `?day=`, `?class=`."""

    def allowed(self, space):
        return space.academic or space.staff_time

    def list(self, request):
        query, space = request.query_params, self.space
        if query.get('group') and query['group'] not in GROUPS:
            raise serializers.ValidationError({'group': 'Indiquez eleves, enseignants ou administratifs.'})
        if query.get('group') and not may_see(space, query['group']):
            raise PermissionDenied()
        group = group_of(space, query.get('group'))
        day = serializers.DateField().run_validation(query['day']) if query.get('day') else None
        department = selected(space.populated_departments(), query['class']) if query.get('class') else None
        rows = [{key: row[key] for key in ('name', 'detail', 'arrival', 'departure', 'late', 'inside', 'count')}
                for row in day_rows(space, group, day, department)]
        return Response({'group': group, 'count': len(rows), 'results': rows})
