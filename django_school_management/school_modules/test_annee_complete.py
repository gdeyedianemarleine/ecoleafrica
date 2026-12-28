"""Une année scolaire complète d'un collège-lycée privé, jouée par les écrans, du tarif à la réinscription."""
import os
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from django_school_management.academics.models import Batch, Department, Semester, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher
from .models import (
    AnnualAcademicResult, CashRegisterSession, FeeInstallment, FeeInvoice, FeeSchedule, PaymentAllocation, SMSMessage,
    SMSTransactionNotification, SchoolInvitation,
)
from .school_setup import LEVELS
from .services_reinscription import class_headcount
from .workspace import Workspace

User = get_user_model()
PASSWORD = 'Zk8!pomme-verte'
SMS = ('TWILIO_ACCOUNT_SID', 'TWILIO_AUTH_TOKEN', 'TWILIO_FROM_NUMBER', 'TWILIO_MESSAGING_SERVICE_SID')


def url(name, *args):
    return reverse('school_modules:' + name, args=args)


@patch.dict(os.environ, dict.fromkeys(SMS, ''))
class AnneeCompleteTests(TestCase):
    def page(self, name, *args, code=200, **query):
        response = self.client.get(name if name.startswith('/') else url(name, *args), query)
        self.assertEqual(response.status_code, code, (name, getattr(response, 'url', '')))
        return response

    def post(self, name, *args, says='', **data):
        """Envoyer un formulaire et vérifier le message lu par l'utilisateur."""
        response = self.client.post(name if name.startswith('/') else url(name, *args), data)
        self.assertEqual(response.status_code, 302, (name, data))
        text = ' | '.join(str(m) for m in get_messages(response.wsgi_request))
        self.assertIn(says, text)
        # La page suivante affiche le message : l'action n'est jamais muette.
        landing = self.client.get(response.url)
        self.assertEqual(landing.status_code, 200, response.url)
        self.assertTrue(text, (name, data))
        return landing

    def enroll(self, name, level, status, index='A', born='2013-05-04', sex='M', says='inscrit', **extra):
        last, first = name.split(' ', 1)
        return self.post('inscription_complete', says=says, nom=last, prenoms=first, niveau_label=level,
                         classe_indice=index, statut_affecte=status, idsexe=sex, date_naissance=born,
                         telephonewh='07 01 02 03 04', nom_pere='PERE', nom_mere='MERE', **extra)

    def pupil(self, name):
        return Student.objects.get(admission_student__name=name)

    def test_annee(self):
        self.ouvrir_ecole()
        self.inscrire()
        self.facturer()
        self.encaisser()
        self.affecter()
        self.appeler()
        for term in (1, 2, 3):
            self.evaluer(term)
        self.bulletins()
        self.famille()
        self.examens()
        self.sms()
        self.paie()
        self.passage()

    # ------------------------------------------------------------------
    def ouvrir_ecole(self):
        root = User.objects.create_superuser('racine', 'racine@test.ci', PASSWORD)
        self.client.force_login(root)
        console = reverse('platform_admin:console')
        self.client.post(console, dict(action='create_tenant', name='Collège Les Palmiers'))
        self.school = InstituteProfile.objects.get(name='Collège Les Palmiers')
        for name, role in (('directrice', 'admin'), ('fondateur', 'directeur_general'), ('comptable', 'comptable'),
                           ('caisse', 'caissiere')):
            self.client.post(console, dict(action='create_school_admin', institute_id=self.school.pk, username=name,
                                           email=name + '@palmiers.ci', password=PASSWORD, role=role))
        self.user = User.objects.get(username='directrice')
        self.client.force_login(self.user)
        page = self.client.get(url('inscription_hub'), follow=True)
        self.assertEqual(page.status_code, 200)
        form = dict(nom='Collège Les Palmiers', secteur='prive', type_etablissement='school', enseignement='general',
                    pays='CI', annee=2025, nommage='lettres', exercice='open', ecole=self.school.pk,
                    **{f'classe_{LEVELS.index(level)}': 2 for level in ('6ème', '5ème', '3ème', 'Tle D')})
        self.post('configuration', says='enregistrée', **form)
        self.school.refresh_from_db()
        self.session = self.school.current_session

    def inscrire(self):
        self.enroll('KONE AWA', '6ème', 'Affecté', sex='F', matricule='24000001A')
        self.enroll('YAO MARC', '6ème', 'Non Affecté', matricule='24000002B')
        self.enroll('BAMBA ISSA', '6ème', 'Non Affecté')
        self.enroll('TRAORE LINA', '3ème', 'Affecté', sex='F', born='2010-02-01', matricule='21000003C')
        self.enroll('DIALLO SEKOU', 'Tle D', 'Non Affecté', born='2007-03-09', matricule='18000004D')
        self.enroll('YAO MARC', '6ème', 'Non Affecté', says='déjà inscrit')
        self.awa, self.marc, self.issa, self.lina, self.sekou = map(self.pupil, (
            'KONE AWA', 'YAO MARC', 'BAMBA ISSA', 'TRAORE LINA', 'DIALLO SEKOU'))
        self.sixth = self.awa.admission_student.choosen_department
        self.effectifs(5, 3)

    def effectifs(self, total, sixth):
        """Le même effectif partout."""
        self.assertEqual(self.page('inscription_hub').context['total_enrolled'], total)
        self.assertEqual(self.page('statistiques_hub').context['total_students'], total)
        stats = self.page('statistiques_hub', tab='classe_statut').context
        self.assertEqual((stats['total_students'], stats['classe_totals']['t_all']), (total, total))
        self.assertEqual({row['label']: row['t_all'] for row in stats['classe_rows']}['6ème A'], sixth)
        self.assertEqual(self.page('student_directory').context['page'].paginator.count, total)
        self.assertEqual(class_headcount(self.sixth, self.session), sixth)
        self.assertEqual(self.client.get(reverse('index_view'), follow=True).context['total_students'], total)

    # ------------------------------------------------------------------
    def facturer(self):
        rates = {
            ('6eme', 'unassigned'): dict(registration_fee=40000, tuition_fee=120000),
            ('6eme', 'assigned'): dict(registration_fee=10000),
            ('3eme', 'assigned'): dict(registration_fee=10000, bepc_fee=9000),
            ('TleD', 'unassigned'): dict(registration_fee=40000, tuition_fee=150000, bac_fee=15000),
        }
        for (level, status), fees in rates.items():
            data = dict(academic_session=self.session.pk, level=level, assignment_status=status, status='active',
                        valid_from='2025-09-01', **fees)
            self.post('fee_schedule_create', says='créé avec succès', **data)
            # Une seconde grille sur la même période est refusée avec une explication.
            self.assertContains(self.client.post(url('fee_schedule_create'), data), 'couvre déjà cette période')
        refused = self.client.post(url('fee_schedule_create'), dict(
            academic_session=self.session.pk, level='5eme', assignment_status='assigned', status='active',
            valid_from='2025-09-01', tuition_fee=1000))
        self.assertContains(refused, 'réservée aux élèves non affectés')
        due = timezone.localdate() + timedelta(days=10)
        for rate in FeeSchedule.objects.filter(institute=self.school):
            preview = self.page('fee_schedule_issue', rate.pk).context['preview']
            self.post('fee_schedule_issue', rate.pk, says='émise', preview=preview, due_date=due)
        # 2 non affectés en 6ème, 1 affectée en 6ème, 1 affectée en 3ème, 1 non affecté en Tle D.
        self.billed = 2 * 160000 + 10000 + 19000 + 205000
        self.soldes(0)

    def soldes(self, paid):
        """Le même facturé, le même encaissé et le même reste partout."""
        report = self.page('finance_reports', session=self.session.pk).context
        self.assertEqual((report['billed'], report['received'], report['outstanding']), (self.billed, paid, self.billed - paid))
        for mode in ('by_student', 'by_class', 'by_status', 'by_level', 'by_invoice_type'):
            context = self.page('finance_reports', report_type=mode).context
            self.assertEqual(sum(row[4] for row in context['details']), self.billed - paid, mode)
        self.assertEqual(sum(row[2] for row in report['methods']), paid)
        rest = sum(self.page('student_statement', pk).context['balance']
                   for pk in Student.objects.filter(
                       admission_student__choosen_department__institute=self.school).values_list('pk', flat=True))
        self.assertEqual(rest, self.billed - paid)
        self.assertEqual(self.page('comptabilite_hub').context['paid_invoices'], paid)

    def bill(self, student, kind):
        return FeeInvoice.objects.get(student=student, invoice_type=kind, status__in=('issued', 'partially_paid', 'paid'))

    def pay(self, invoice, amount, reference, method='especes'):
        address = url('record_payment') + f'?student={invoice.student_id}'
        return self.client.post(address, {
            'pupil': invoice.student_id, 'method': method, 'reference': reference, 'form-TOTAL_FORMS': 1,
            'form-INITIAL_FORMS': 0, 'form-0-invoice': invoice.pk, 'form-0-amount': amount}, follow=True)

    def encaisser(self):
        tuition = self.bill(self.marc, 'tuition')
        self.assertContains(self.pay(tuition, 130000, 'B-1'), 'Le solde disponible est de 120000 FCFA')
        self.assertContains(self.pay(tuition, 50000, 'B-2'), 'Versement enregistré')
        self.assertContains(self.pay(tuition, 50000, 'B-2'), 'déjà été utilisée')
        self.assertContains(self.pay(self.bill(self.marc, 'registration'), 40000, 'B-3', 'mobile_money'), 'Versement enregistré')
        self.assertContains(self.pay(self.bill(self.awa, 'registration'), 10000, 'B-4'), 'Versement enregistré')
        self.soldes(100000)
        statement = self.page('student_statement', self.marc.pk).context
        self.assertEqual((statement['billed'], statement['paid'], statement['balance']), (160000, 90000, 70000))
        account = self.page('record_payment', student=self.marc.pk).context
        self.assertEqual((account['paid'], account['to_pay']), (90000, 70000))

        self.payment = PaymentAllocation.objects.get(transaction_reference='B-2')
        receipt = self.page('payment_receipt_pdf', self.payment.pk)
        text = ' '.join(PdfReader(BytesIO(receipt.content)).pages[0].extract_text().split())
        for value in ('YAO MARC', '50 000', '70 000', 'Collège Les Palmiers'):
            self.assertIn(value, text)
        self.assertNotIn('SPÉCIMEN', text)

        # Un versement remboursé redevient dû partout.
        extra = self.pay(tuition, 5000, 'B-5')
        self.assertContains(extra, 'Versement enregistré')
        wrong = PaymentAllocation.objects.get(transaction_reference='B-5')
        self.post('payment_refund_create', wrong.pk, says='enregistré', reason='administrative', amount=5000)
        self.soldes(100000)

        # Caisse : une ouverture, l'entrée du versement, une sortie trop forte refusée, la clôture.
        self.post('cash_register_open', says='ouverte', session_date=timezone.localdate(), starting_balance=10000)
        till = CashRegisterSession.objects.get()
        entry = dict(movement_type='inflow', amount=50000, description='Scolarité', related_payment=self.payment.pk)
        self.post('cash_movement_create', till.pk, says='enregistré', **entry)
        self.assertContains(self.client.post(url('cash_movement_create', till.pk), entry), 'Déjà 50000 FCFA en caisse')
        out = dict(movement_type='outflow', amount=70000, description='Craie')
        self.assertContains(self.client.post(url('cash_movement_create', till.pk), out), 'La caisse contient 60000 FCFA')
        self.post('cash_movement_create', till.pk, says='enregistré', **dict(out, amount=2000))
        self.assertEqual(self.page('cash_register_close', till.pk).context['expected'], 58000)
        self.assertContains(self.client.post(url('cash_register_close', till.pk), {'ending_balance': 57000}), 'Justifiez')
        self.post('cash_register_close', till.pk, says='clôturée', ending_balance=58000)

    # ------------------------------------------------------------------
    def affecter(self):
        for name in ('Mathématiques', 'Français'):
            self.post('matieres', says='enregistrée', ecole=self.school.pk, action='create_subject', nom=name, theorie=20,
                      pratique=0)
        self.math, self.french = (Subject.objects.get(name=n, created_by=self.user) for n in ('Mathématiques', 'Français'))
        self.classes = Department.objects.filter(
            pk__in=Student.objects.values('admission_student__choosen_department'))
        self.assertEqual(self.classes.count(), 3)
        for subject, coefficient in ((self.math, 3), (self.french, 2)):
            for room in self.classes:
                level = room.name.rsplit(' ', 1)[0]
                self.post('subject_coefficients', says='mis à jour', action='save_one', level=level, subject=subject.pk,
                          coefficient=coefficient)
        self.post('create_teacher_account', says='', ecole=self.school.pk, nom='KOFFI', prenoms='JEAN', telephone='0701020304',
                  idmatiere=self.math.pk, department=self.sixth.pk, login='koffi', mp=PASSWORD, mp2=PASSWORD,
                  libelletypeenseignant='SECONDAIRE GENERAL')
        self.teacher = Teacher.objects.get(institute=self.school)
        self.post('profs_hub', says='affectation', ecole=self.school.pk, action='assign_bulk', teacher=self.teacher.pk,
                  department=[d.pk for d in self.classes], subjects=[self.math.pk])
        self.post('profs_hub', says='principal', ecole=self.school.pk, action='assign_pp', teacher=self.teacher.pk,
                  department=self.sixth.pk)
        slot = dict(action='add_slot', day_of_week=1, start_time='08:00', end_time='09:00', department=self.sixth.pk,
                    teacher=self.teacher.pk, subject=self.math.pk, room='A1')
        self.post('timetable_hub', says='', **slot)
        third = self.lina.admission_student.choosen_department
        clash = self.client.post(url('timetable_hub'), dict(slot, department=third.pk, room='A2'), follow=True)
        self.assertContains(clash, 'déjà un cours')

    def appeler(self):
        data = {f'status_{s.pk}': 'absent' if s == self.marc else 'present' for s in (self.awa, self.marc, self.issa)}
        self.post('daily_attendance', says='3 élève', department=self.sixth.pk, day='2025-10-06', **data)
        self.post('daily_attendance', says='3 élève', department=self.sixth.pk, day='2025-10-07',
                  **dict(data, **{f'status_{self.marc.pk}': 'late'}))
        totals = self.page('attendance_report', start='2025-10-01', end='2025-10-31').context['totals']
        self.assertEqual((totals['total'], totals['present'], totals['absent'], totals['late']), (6, 4, 1, 1))
        self.assertEqual(self.page('student_dossier', self.marc.pk).context['absent'], 1)

    # ------------------------------------------------------------------
    MARKS = {
        'KONE AWA': (15, 12), 'YAO MARC': (8, 9), 'BAMBA ISSA': (15, 12), 'TRAORE LINA': (13, 11), 'DIALLO SEKOU': (12, 10),
    }
    DAYS = {1: '2025-11-10', 2: '2026-02-09', 3: '2026-05-11'}

    def evaluer(self, term):
        semester = Semester.objects.get(number=term)
        if term == 1:
            self.post('grade_deadlines', says='trois trimestres', action='split', rentree='2025-09-08',
                      arret_1='2025-12-05', arret_2='2026-03-13', arret_3='2026-06-05', delai=60)
            self.post('toggle_conduite_moyenne', includes='', include_conduite='on')
        for room in self.classes:
            pupils = Student.objects.filter(admission_student__choosen_department=room)
            for position, subject in enumerate((self.math, self.french)):
                query = dict(tab='evaluations', department=room.pk, semester=semester.pk, subject=subject.pk,
                             date=self.DAYS[term], scale=20)
                sheet = self.page('notes_hub', **query).context['sheet']
                marks = {f'mark_{s.pk}': self.MARKS[s.admission_student.name][position] for s in pupils}
                data = dict(query, action='save_evaluation', revision=sheet['revision'], **marks)
                self.assertContains(self.client.post(url('notes_hub'), dict(data, **{next(iter(marks)): 21})),
                                    'Saisissez une note de 0 à 20')
                self.post('notes_hub', says=f'{len(marks)} note(s) enregistrée(s)', **data)
        month = self.DAYS[term][:7]
        for student, score in ((self.awa, 18), (self.marc, 14)):
            self.post('conduite_absences', says='enregistrée', action='single', student=student.pk, trimestre=term,
                      month_label=month, absence_hours=2, conduct_score=score, appreciation='Suivi')
        self.post('notes_hub', says='verrouillée', action='toggle_lock_trimestre', trimestre=term)
        refused = self.client.post(url('conduite_absences'), dict(
            action='single', student=self.awa.pk, trimestre=term, month_label=month, absence_hours=3))
        self.assertContains(refused, 'verrouillée')

    # (15×3 + 12×2 + 18) / 6 = 14,5 · (8×3 + 9×2 + 14) / 6 = 9,33 · (15×3 + 12×2) / 5 = 13,8
    AVERAGES = {'KONE AWA': '14.50', 'YAO MARC': '9.33', 'BAMBA ISSA': '13.80', 'TRAORE LINA': '12.20', 'DIALLO SEKOU': '11.20'}

    def bulletins(self):
        """Une même moyenne sur le bulletin, l'écran des notes, le SMS, les résultats annuels."""
        room = f'{self.sixth.pk}:A'
        expected = {k: Decimal(v) for k, v in self.AVERAGES.items()}
        for term in ('1', '2', '3', 'annuel'):
            cards = self.page('print_document', 'bulletin', classe=room, trimestre=term).context['student_cards']
            self.assertEqual({c['student'].admission_student.name: c['average'] for c in cards},
                             {k: expected[k] for k in ('KONE AWA', 'YAO MARC', 'BAMBA ISSA')}, term)
            self.assertEqual([c['rank'] for c in cards], [1, 2, 3])
            pdf = self.page('print_document', 'bulletin', classe=room, trimestre=term, format='pdf')
            text = ' '.join(p.extract_text() for p in PdfReader(BytesIO(pdf.content)).pages)
            self.assertIn('14,50', text.replace('.', ','))
        rows = self.page('notes_hub').context['annual_rows']
        self.assertEqual({r['student'].admission_student.name: r['annual_avg'] for r in rows}, expected)
        self.post('reinscription_admin', says='5 résultat(s)', action='sync_results', session_id=self.session.pk,
                  auto_publish='on')
        for item in AnnualAcademicResult.objects.filter(institute=self.school):
            name = item.student.admission_student.name
            self.assertEqual((item.avg_t1, item.mga), (expected[name], expected[name]), name)
        preview = self.page('sms_from_data', type='moyenne', classe=room, trimestre=1)
        for value in ('14.50/20', '9.33/20', '13.80/20'):
            self.assertContains(preview, value)

    # ------------------------------------------------------------------
    def famille(self):
        self.post('family_links', says='Invitation créée', action='attach', student=self.marc.pk,
                  email='pere@test.ci', verified='on')
        invite = reverse('parents:invite', args=[SchoolInvitation.objects.get().token])
        self.client.logout()
        self.client.post(invite, dict(username='pere', password=PASSWORD, password_confirm=PASSWORD), follow=True)
        home = reverse('parents:home')
        finance = self.page(home, onglet='paiements').context['finance']
        self.assertEqual((finance['billed'], finance['paid'], finance['balance']), (160000, 90000, 70000))
        notes = self.page(home, onglet='notes').context
        self.assertEqual([t['average'] for t in notes['study_terms']], [Decimal('9.33')] * 3)
        self.assertEqual(notes['study_average'], Decimal('9.33'))
        absences = self.page(home, onglet='absences').context
        self.assertEqual((absences['study_absent_days'], absences['study_late_days'], absences['study_absence_hours']), (1, 1, 6))
        self.page(home, onglet='planning')
        self.page(home, code=404, enfant=self.awa.pk)
        self.client.logout()
        self.client.force_login(self.user)

    def examens(self):
        for kind, name in (('BEPC', 'TRAORE LINA'), ('BAC', 'DIALLO SEKOU')):
            self.post('fiches_examens', says='1 candidat(s)', action='sync_from_enrolled', exam_type=kind)
            self.assertContains(self.page('print_examen_doc', 'bordereau', kind), name)

    def sms(self):
        relaunch = dict(action='send_bulk_arrears_sms')
        self.post('comptabilite_hub', says='aucun solde échu', **relaunch)
        # L'échéance passe : seuls les soldes échus sont relancés, une seule fois.
        yesterday = timezone.localdate() - timedelta(days=1)
        FeeInvoice.objects.filter(institute=self.school).update(due_date=yesterday)
        FeeInstallment.objects.filter(invoice__institute=self.school).update(due_date=yesterday)
        self.post('comptabilite_hub', says='4 SMS de relance préparé(s)', **relaunch)
        self.post('comptabilite_hub', says='SMS déjà en attente', **relaunch)
        reminder = SMSMessage.objects.get(student=self.marc, category='relance')
        self.assertIn('70000 FCFA', reminder.body)
        self.assertFalse(SMSMessage.objects.filter(student=self.awa, category='relance').exists())
        self.post('sms_hub', says='rien n’a été envoyé', action='send_queue', scope='all')
        self.post('sms_bulk_send', says='Aucun prestataire SMS configuré', message='Bonjour {student_name}',
                  recipients=[self.awa.pk])
        self.assertEqual(SMSMessage.objects.get(category='info').body, 'Bonjour KONE AWA')
        self.assertFalse(SMSMessage.objects.exclude(status='pending').exists())
        self.assertFalse(SMSTransactionNotification.objects.exclude(status='pending').exists())

    def paie(self):
        """Double contrôle : la comptabilité calcule, la direction générale approuve, la caisse paie."""
        from django_school_management.payroll.models import PaymentBatch, PayrollRun, SalaryProfile, StaffFile
        from django_school_management.payroll.services import setup
        from django_school_management.payroll.tests.base import PayrollFixture

        boss, clerk, till = (User.objects.get(username=n) for n in ('fondateur', 'comptable', 'caisse'))
        setup.initialize(self.school, clerk)
        # Aucun barème n'est présumé valide : ceux du test sont approuvés ici.
        type('Baremes', (PayrollFixture,), dict(school=self.school, accountant=clerk)).validate_scales()

        def act(user, name, *args, **data):
            self.client.force_login(user)
            response = self.client.post(reverse('payroll:' + name, args=args), data)
            self.assertIn(response.status_code, (200, 302), name)
            return response

        spent = Decimal(self.page('comptabilite_hub').context['total_depenses'])
        act(boss, 'staff_new', matricule='N1', last_name='KOFFI', function='secretaire', status='active', children=0,
            tax_parts=1, cmu_covered=1, cnps_number='77', category='A', marital_status='single', hire_date='2025-09-01')
        staff = StaffFile.objects.get(institute=self.school, matricule='N1')
        act(boss, 'contract_add', staff.pk, kind='cdi', start='2025-09-01', weekly_hours=40, monthly_hours=173)
        act(clerk, 'salary_add', staff.pk, effective_from='2025-09-01', mode='fixed', base_salary=180000,
            frequency='monthly', currency='XOF', payment_method='especes', reason='Embauche', **dict.fromkeys(
                ('hourly_rate', 'daily_rate', 'course_rate', 'vacation_rate', 'replacement_rate', 'supervision_rate',
                 'contractual_hours', 'contractual_days'), 0))
        profile = SalaryProfile.objects.get(staff=staff)
        act(boss, 'approvals', item=[f'salaire:{profile.pk}'], decision='approve')
        act(clerk, 'run_start', mois='2026-05')
        run = PayrollRun.objects.get(institute=self.school)
        self.assertTrue(act(clerk, 'run_step', run.pk).json()['finished'])
        act(clerk, 'run_action', run.pk, 'controler')
        self.assertEqual(self.client.post(reverse('payroll:run_action', args=[run.pk, 'approuver'])).status_code, 403)
        act(boss, 'run_action', run.pk, 'approuver')
        act(boss, 'run_action', run.pk, 'emettre')
        self.assertTrue(act(boss, 'run_step', run.pk).json()['finished'])
        line = run.lines.get()
        self.assertTrue(0 < line.net < line.gross)
        slip = self.client.get(reverse('payroll:line_pdf', args=[line.pk]))
        text = PdfReader(BytesIO(slip.content)).pages[0].extract_text().replace('\xa0', ' ').replace('\u202f', ' ')
        self.assertIn(f'{int(line.net):,}'.replace(',', ' '), text)
        self.assertIn('KOFFI', text)
        act(till, 'payment_prepare', run.pk, method='especes')
        batch = PaymentBatch.objects.get()
        act(boss, 'payment_authorize', batch.pk)
        act(till, 'payment_confirm', batch.pk, payment=[batch.payments.get().pk], action='confirm', reference='D1',
            date='2026-05-29')
        # Le salaire payé pèse une seule fois dans les dépenses de l'école.
        self.client.force_login(self.user)
        self.assertEqual(Decimal(self.page('comptabilite_hub').context['total_depenses']) - spent, line.net)

    # ------------------------------------------------------------------
    def passage(self):
        rival = InstituteProfile.objects.create(name='Autre école', school_code='AUT001', active=True)
        room = Department.objects.create(name='6ème Z', short_name='6Z', code=9901, institute=rival, created_by=self.user)
        stranger = self.pupil('KONE AWA')
        adm = stranger.admission_student
        adm.pk, adm.name, adm.choosen_department, adm.department_choice = None, 'ETRANGER ALI', room, room
        adm._state.adding = True
        adm.save()
        foreign = Student.objects.create(admission_student=adm, ac_session=self.session,
                               batch=Batch.objects.create(year=self.session, department=room, number=1), semester=self.awa.semester,
                               guardian_mobile='0700000000', registration_number='99999999Z', roll='Z1')
        for name in ('student_statement', 'student_dossier', 'reinscription_ancien_detail'):
            self.page(name, foreign.pk, code=404)

        form = dict(nom='Collège Les Palmiers', secteur='prive', type_etablissement='school', enseignement='general',
                    pays='CI', annee=2026, nommage='lettres', exercice='open', ecole=self.school.pk,
                    **{f'classe_{LEVELS.index(level)}': 2 for level in ('6ème', '5ème', '3ème', 'Tle D')})
        self.post('configuration', says='enregistrée', **form)
        self.school.refresh_from_db()
        current = self.school.current_session
        self.assertEqual(current.year, 2026)

        page = self.page('reinscription_collective').context
        names = {key: {ev.student.admission_student.name for ev in rows} for key, rows in page['buckets'].items()}
        self.assertEqual(names, {
            'admis': {'KONE AWA', 'BAMBA ISSA'}, 'redoublants': {'YAO MARC'},
            'bloques': {'TRAORE LINA', 'DIALLO SEKOU'}, 'deja_reinscrits': set()})
        self.assertEqual(page['total_candidates'], 5)
        ev = next(e for e in page['buckets']['admis'] if e.student.pk == self.awa.pk)
        self.assertEqual((ev.mga, ev.authorized_level), (Decimal('14.50'), '5ème'))
        # La 5ème n'existe pas encore : elle s'ouvre à la réinscription, par le choix du niveau et de l'indice.
        self.assertFalse(self.school.departments.filter(name__startswith='5ème').exists())
        sixth = self.sixth.pk
        # Marc (9,33) ne peut pas passer : refus expliqué, puis redoublement accepté.
        report = self.client.post(url('reinscription_collective'), {
            'action': 'execute_collective', 'student_ids': [self.awa.pk, self.marc.pk],
            f'classe_{self.awa.pk}': '5ème|A', f'classe_{self.marc.pk}': '5ème|A'})
        self.assertContains(report, 'qu&#x27;en niveau « 6ème »')
        self.assertEqual(self.school.departments.filter(name__startswith='5ème').count(), 1)
        self.assertEqual([r['student'].pk for r in report.context['execution_report']['succeeded']], [self.awa.pk])
        self.client.post(url('reinscription_collective'), {
            'action': 'execute_collective', 'student_ids': [self.marc.pk], f'target_dept_{self.marc.pk}': sixth})
        self.marc.refresh_from_db()
        self.assertEqual(self.marc.ac_session, current)
        self.assertTrue(self.marc.extended_profile.est_redoublant)

        # Le reliquat suit l'élève. Les notes et les factures de l'année passée restent consultables.
        dues = self.page('finance_list', 'reliquats-passes').context
        self.assertEqual(dues['total'], self.billed - 100000)
        self.soldes(100000)
        statement = self.page('student_statement', self.marc.pk).context
        self.assertEqual((statement['billed'], statement['paid'], statement['balance']), (160000, 90000, 70000))
        result = AnnualAcademicResult.objects.get(student=self.marc, academic_session=self.session)
        self.assertEqual(result.mga, Decimal('9.33'))
        totals = self.page('student_directory').context['page'].paginator.count
        self.assertEqual(totals, self.page('statistiques_hub').context['total_students'])
        self.assertEqual(totals, 2)
