"""Lecture des cartes d'accès. Le jeton du QR, le code de pointeuse et la puce ne sortent jamais par l'API."""
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers, viewsets

from .api.reading import Reading
from .cartes import manages_staff, manages_students, person_of, pupil, refusal, sees_pay_files, staff_people
from .presence_models import AccessCard


class AccessCardSerializer(serializers.ModelSerializer):
    holder = serializers.SerializerMethodField(help_text='Titulaire : nom, catégorie, classe ou fonction.')
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    accepted = serializers.SerializerMethodField(help_text='Vrai si la carte serait acceptée aujourd’hui.')
    reason = serializers.SerializerMethodField(help_text='Motif du refus, vide si la carte est acceptée.')

    class Meta:
        model = AccessCard
        fields = ('id', 'number', 'holder', 'status', 'status_label', 'accepted', 'reason', 'valid_from',
                  'valid_until', 'printed_at', 'closed_at')

    def _person(self, card):
        if card.student_id:
            return pupil(card.student) if card.student.admission_student.choosen_department_id and (
                card.student.admission_student.choosen_department.institute_id == card.institute_id) else person_of(card)
        if 'staff' not in self.context:
            self.context['staff'] = {(kind, pk): p for p in staff_people(card.institute)
                                     for kind, keys in p.ids.items() for pk in keys}
        return next((self.context['staff'].get((kind, getattr(card, kind + '_id')))
                     for kind in ('user', 'teacher', 'staff_file') if getattr(card, kind + '_id')), None)

    def get_holder(self, card) -> dict:
        person = self._person(card)
        if not person:
            return {'name': '', 'category': '', 'label': ''}
        return {'student': card.student_id, 'name': person.name, 'category': person.category, 'label': person.label}

    def get_reason(self, card) -> str:
        return refusal(card, self._person(card), timezone.localdate())

    def get_accepted(self, card) -> bool:
        return not self.get_reason(card)


class AccessCardViewSet(Reading, viewsets.ReadOnlyModelViewSet):
    """Cartes d'accès de l'école. `?status=active|lost|revoked` et `?student=<id>` filtrent la liste."""
    queryset = AccessCard.objects.all()
    serializer_class = AccessCardSerializer
    filterset_fields = ['status', 'student']
    search_fields = ['number', 'student__admission_student__name']

    def allowed(self, space):
        return manages_students(space) or manages_staff(space)

    def rows(self):
        rule = Q(pk__in=[])
        if manages_students(self.space):
            rule |= ~Q(student=None)
        if manages_staff(self.space):
            rule |= Q(student=None) if sees_pay_files(self.request) else Q(student=None, staff_file=None)
        return AccessCard.objects.filter(rule, institute=self.space.school).select_related(
            'institute', 'student__admission_student__choosen_department', 'student__extended_profile')
