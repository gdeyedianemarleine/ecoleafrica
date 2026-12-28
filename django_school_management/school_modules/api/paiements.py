"""Consultations de l'API : frais dus, droits d'examen, paiements en ligne et tableau comptable."""
from datetime import timedelta

from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from ..cashier import account
from ..examens_frais import NAMES, candidates
from ..fee_rules import billing_students
from ..models import OnlinePayment
from ..tableau_comptable import income, recovery
from .reading import Finance, person


class StudentDuesAPIView(Finance, APIView):
    """Ce que doit un élève, par nature. L'encaissement passe par le guichet."""

    def get(self, request, student_id):
        if student_id >= 2 ** 63:
            raise ValidationError('Identifiant non valide.')
        student = get_object_or_404(billing_students(self.space.students).select_related('ac_session'), pk=student_id)
        found = account(self.space, student, '')
        return Response({
            'student': person(student), 'to_pay': found['to_pay'], 'paid': found['paid'] - found['advance'],
            'old_exam_note': found['old_exam'], 'to_reconcile': found['reconcile'],
            'natures': [{'name': group['name'], 'remaining': group['rest'], 'lines': [{
                'type': row['kind'], 'label': row['label'], 'total': row['total'], 'paid': row['paid'],
                'remaining': row['rest'], 'due_date': row.get('due'), 'invoiced': not row.get('new'),
                'optional': bool(row.get('optional'))} for row in group['rows']]} for group in found['dues']]})


class ExamFeesAPIView(Finance, APIView):
    """Droits d'un examen (cepe, bepc, bac, cap, bep, bt, bp) : candidats de l'année et état du paiement."""

    def get(self, request, exam):
        if exam not in NAMES:
            raise ValidationError('Examen inconnu.')
        rows = candidates(self.space, exam)
        return Response({'exam': NAMES[exam], 'count': len(rows), 'results': [{
            'student': person(row['student']), 'due': row['total'], 'paid': row['paid'], 'remaining': row['rest'],
            'old_note': row['before'], 'status': row['state'], 'status_label': row['label']} for row in rows]})


class AccountingAPIView(Finance, APIView):
    """Recettes des trente derniers jours par nature et recouvrement de l'année par classe."""

    def get(self, request):
        today = timezone.localdate()
        natures, _, totals, total = income(self.space.school, today - timedelta(days=29), today, False)
        classes, overall, forecast = recovery(self.space)
        return Response({
            'income': {'from': today - timedelta(days=29), 'to': today, 'total': total, 'by_nature': dict(zip(natures, totals))},
            'recovery': dict(zip(('expected', 'collected', 'remaining', 'rate'), overall)), 'classes': classes,
            'forecast': [{'month': month, 'amount': amount} for month, amount in forecast]})


class OnlinePaymentSerializer(serializers.ModelSerializer):
    student = serializers.SerializerMethodField()
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    receipt_number = serializers.CharField(source='allocation.receipt_number', default='', read_only=True)

    class Meta:
        model = OnlinePayment
        fields = ('id', 'reference', 'created', 'student', 'amount', 'status', 'status_label', 'operator', 'detail',
                  'receipt_number', 'fee')

    def get_student(self, row) -> dict:
        return person(row.student)


class OnlinePaymentViewSet(Finance, viewsets.ReadOnlyModelViewSet):
    """Paiements en ligne et leur état confirmé par CinetPay."""
    queryset = OnlinePayment.objects.all()
    serializer_class = OnlinePaymentSerializer
    filterset_fields = ['student', 'status']
    search_fields = ['reference', 'student__admission_student__name']

    def rows(self):
        return OnlinePayment.objects.filter(institute=self.space.school).select_related(
            'allocation', 'student__admission_student__choosen_department')
