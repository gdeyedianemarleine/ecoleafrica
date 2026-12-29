from datetime import date, timedelta
from hashlib import sha256
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST


from .models import StudentSanction
from .printing import papers
from .student_space import study_sections
from .suivi_eleves import can_summon
from .vie_models import AnnouncementReceipt, DailyAttendance, SchoolAnnouncement
from .workspace import workspace


def staff(request, allow_enrollment=False, module='notes'):
    space = workspace(request)
    if not space.school or not (space.academic or (allow_enrollment and space.enrollment) or space.added(module)):
        raise PermissionDenied
    return space


def classes(space):
    return space.populated_departments()


def page(request, objects):
    return Paginator(objects, 25).get_page(request.GET.get('page'))


@login_required
def student_directory(request):
    from .views_stats_inscription import _division, student_matches

    space = staff(request, allow_enrollment=True)
    students = space.current_students.order_by('admission_student__name', 'pk')
    query = request.GET.get('q', '').strip()[:100]
    selected = request.GET.get('department')
    departments = list(classes(space))
    if selected:
        department = next((d for d in departments if str(d.pk) == selected), None)
        students = students.filter(admission_student__choosen_department=department)
    students = students.select_related(None).select_related(
        'admission_student__choosen_department', 'extended_profile',
    ).only('registration_number', 'temporary_id', 'roll', 'admission_student__name',
           'admission_student__choosen_department__name', 'extended_profile__niveau_label',
           'extended_profile__classe_indice')
    if query:
        matches_query = student_matches(query)
        students = [s for s in students.iterator(chunk_size=500) if matches_query(s)]
    results = page(request, students)
    for student in results:
        department = student.admission_student.choosen_department
        student.division = _division(department.name, getattr(student, 'extended_profile', None))[1]
        student.identifier = student.registration_number or student.temporary_id or student.roll
    return render(request, 'school_modules/vie/directory.html', {
        'space': space, 'page': results, 'classes': departments, 'query': query,
    })


class SanctionForm(forms.ModelForm):
    class Meta:
        model = StudentSanction
        fields = ('day', 'kind', 'reason')
        widgets = {
            'day': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
            'reason': forms.Textarea(attrs={'rows': 3}),
        }

    def clean_day(self):
        day = self.cleaned_data['day']
        if day > timezone.localdate():
            raise forms.ValidationError('La date de décision ne peut pas être future.')
        return day


@login_required
@transaction.atomic
def student_dossier(request, pk):
    space = staff(request, allow_enrollment=True)
    student = get_object_or_404(space.students.select_related('ac_session'), pk=pk)
    from django_school_management.students.views.students_views import can_remove
    context = {
        'space': space, 'student': student, 'info': student.admission_student,
        # Mêmes conditions que les pages d'édition et de retrait.
        'can_edit_file': space.can('inscription', 'edit'),
        'can_remove': can_remove(space),
        'papers': papers(space), 'can_summon': can_summon(space),
    }
    can_record = (space.management or space.role in ('educateur', 'educator', 'academic_officer', 'directeur_etudes')) and (
        'notes' not in space.denied and (not space.permissions or space.permissions.can_create))
    if request.method == 'POST' and (not can_record or request.POST.get('action') != 'sanction'):
        raise PermissionDenied
    if space.academic and 'notes' not in space.denied:
        if can_record:
            form = SanctionForm(request.POST if request.method == 'POST' else None,
                                initial={'day': timezone.localdate()})
            if request.method == 'POST' and form.is_valid():
                StudentSanction.objects.create(institute=space.school, student=student, author=request.user,
                                               **form.cleaned_data)
                messages.success(request, 'Sanction enregistrée et publiée dans le dossier familial.')
                return redirect('school_modules:student_dossier', pk=pk)
            context['sanction_form'] = form
        context['sanctions'] = StudentSanction.objects.filter(institute=space.school, student=student)
        records = DailyAttendance.objects.filter(institute=space.school, student=student)
        context.update(
            page=page(request, records),
            absent=records.filter(status__in=['absent', 'excused']).count(),
            late=records.filter(status='late').count(),
            conduct=student.conduct_absences.order_by('-month_label')[:6],
        )
    from .formulaires_officiels import dossier_context
    context.update(dossier_context(space, student))
    context.update(study_sections(space, student))
    if space.finance:
        context['invoices'] = space.invoices.filter(student=student).order_by('-issue_date')[:6]
    return render(request, 'school_modules/vie/dossier.html', context)


class RegisterForm(forms.Form):
    day = forms.DateField(label='Date', input_formats=['%Y-%m-%d'], widget=forms.DateInput(
        format='%Y-%m-%d', attrs={'type': 'date', 'class': 'form-control'}
    ))
    department = forms.ModelChoiceField(label='Classe', queryset=None, empty_label='Choisir une classe',
                                        widget=forms.Select(attrs={'class': 'form-control'}))

    def clean_day(self):
        if self.cleaned_data['day'] > timezone.localdate():
            raise forms.ValidationError('Choisissez une date passée ou celle du jour.')
        return self.cleaned_data['day']


def year_start(space):
    """Premier jour de l'année suivie : rentrée réglée par l'école, sinon le 1er août."""
    config = getattr(space.school, 'configuration_ecole', None)
    year = space.session.year if space.session else None
    return getattr(config, 'rentree', None) or (date(year, 8, 1) if year else None)


def register_version(records):
    """Empreinte de l'appel affiché, pour ne pas écraser celui d'un collègue sans prévenir."""
    rows = sorted((r.student_id, r.status, r.note) for r in records)
    return sha256(repr(rows).encode()).hexdigest()


@login_required
def daily_attendance(request):
    space = staff(request)
    today = timezone.localdate()
    saving = request.method == 'POST'
    form = RegisterForm(request.POST if saving else request.GET or None, initial={'day': today})
    form.fields['department'].queryset = classes(space)
    form.fields['day'].widget.attrs['max'] = today.isoformat()
    context = {'space': space, 'form': form, 'choices': DailyAttendance.Status.choices}
    first = year_start(space)
    valid = form.is_valid()
    if valid and first and form.cleaned_data['day'] < first:
        form.add_error('day', f'Choisissez une date de l’année scolaire, à partir du {first:%d/%m/%Y}.')
        valid = False
    if valid:
        department, day = form.cleaned_data['department'], form.cleaned_data['day']
        roster = list(space.current_students.filter(
            admission_student__choosen_department=department
        ).order_by('admission_student__name', 'pk'))
        records = {r.student_id: r for r in DailyAttendance.objects.filter(
            institute=space.school, day=day, student__in=roster
        ).select_related('recorded_by')}
        rows, revision = [], register_version(records.values())
        latest = max(records.values(), key=lambda r: r.updated_at, default=None)
        for student in roster:
            record = records.get(student.pk)
            status = record.status if record else ''
            note = record.note if record else ''
            if saving:
                status = request.POST.get(f'status_{student.pk}', '')
                note = request.POST.get(f'note_{student.pk}', '').strip()
            rows.append((student, status, note, record if saving and record and record.status != status else None))
        context.update(rows=rows, revision=revision, latest=latest, department=department, day=day, recorded=len(records))
        if saving:
            expected = {f'status_{s.pk}' for s in roster}
            received = {key for key in request.POST if key.startswith('status_')}
            if not rows or received != expected or any(
                status not in DailyAttendance.Status.values or len(note) > 200 for _, status, note, _ in rows
            ):
                messages.error(request, 'Appel non enregistré. Vérifiez les statuts et la liste des élèves.')
            elif request.POST.get('revision', revision) != revision:
                messages.error(request, 'Cet appel a été modifié depuis l’ouverture de la page. Vos choix sont conservés : '
                                        'vérifiez les statuts signalés, puis enregistrez.')
            else:
                with transaction.atomic():
                    for student, status, note, _ in rows:
                        DailyAttendance.objects.update_or_create(
                            institute=space.school, student=student, day=day,
                            defaults=dict(department=department, recorded_by=request.user, status=status, note=note),
                        )
                messages.success(request, f'Appel enregistré pour {len(rows)} élève(s).')
                params = urlencode({'department': department.pk, 'day': day.isoformat()})
                return redirect(reverse('school_modules:daily_attendance') + '?' + params)
    return render(request, 'school_modules/vie/register.html', context)


class AnnouncementForm(forms.Form):
    departments = forms.ModelMultipleChoiceField(
        label='Classes destinataires', queryset=None, widget=forms.CheckboxSelectMultiple
    )
    title = forms.CharField(label='Objet', max_length=150, widget=forms.TextInput(attrs={'class': 'form-control'}))
    body = forms.CharField(label='Message', max_length=4000,
                           widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 5}))


def sent(space):
    items = SchoolAnnouncement.objects.filter(institute=space.school)
    if not space.management:
        items = items.filter(author=space.user)
    return items.select_related('author').order_by('-pk')


@login_required
def announcements(request):
    space = staff(request, module='communication')
    form = AnnouncementForm(request.POST if request.method == 'POST' else None)
    form.fields['departments'].queryset = classes(space)
    if form.is_valid():
        departments = form.cleaned_data['departments']
        recipients = list(space.current_students.filter(
            admission_student__choosen_department__in=departments
        ).values_list('pk', flat=True))
        if recipients:
            with transaction.atomic():
                item = SchoolAnnouncement.objects.create(
                    author=request.user, institute=space.school, title=form.cleaned_data['title'],
                    body=form.cleaned_data['body'], audience=', '.join(d.name for d in departments),
                )
                AnnouncementReceipt.objects.bulk_create([
                    AnnouncementReceipt(announcement=item, student_id=pk) for pk in recipients
                ])
            messages.success(request, 'Annonce publiée dans les boîtes de réception des élèves.')
            return redirect('school_modules:announcement_detail', item.pk)
        form.add_error('departments', 'Aucun élève dans cette sélection.')
    items = sent(space).annotate(total=Count('receipts'), reads=Count('receipts__read_at'))
    return render(request, 'school_modules/vie/announcements.html', {
        'space': space, 'form': form, 'page': page(request, items),
    })


@login_required
def announcement_detail(request, pk):
    space = staff(request, module='communication')
    item = get_object_or_404(sent(space), pk=pk)
    receipts = item.receipts.filter(student__in=space.students).select_related(
        'student__admission_student'
    ).order_by('student__admission_student__name', 'pk')
    return render(request, 'school_modules/vie/detail.html', {
        'space': space, 'item': item, 'page': page(request, receipts),
        'reads': receipts.filter(read_at__isnull=False).count(),
    })


def inbox(space):
    if not space.school or space.role != 'student':
        raise PermissionDenied
    return AnnouncementReceipt.objects.filter(
        student__in=space.students, announcement__institute=space.school
    ).select_related('announcement__author').order_by('-announcement__sent_at', '-pk')


@login_required
def student_inbox(request):
    space = workspace(request)
    receipts = inbox(space)
    return render(request, 'school_modules/vie/inbox.html', {
        'space': space, 'page': page(request, receipts), 'unread': receipts.filter(read_at__isnull=True).count(),
    })


@login_required
@require_POST
def mark_read(request, pk):
    receipts = inbox(workspace(request))
    receipt = get_object_or_404(receipts, pk=pk)
    receipts.filter(pk=receipt.pk, read_at__isnull=True).update(read_at=timezone.now())
    return redirect('school_modules:student_inbox')


class StudentChoice(forms.ModelChoiceField):
    def label_from_instance(self, student):
        return f"{student.admission_student.name} · {student.registration_number or 'Sans matricule'}"


class AttendanceFilters(forms.Form):
    start = forms.DateField(label='Du', input_formats=['%Y-%m-%d'])
    end = forms.DateField(label='Au', input_formats=['%Y-%m-%d'])
    department = forms.ModelChoiceField(
        label='Classe lors de l’appel', queryset=None, required=False, empty_label='Toutes les classes',
    )
    student = StudentChoice(label='Élève', queryset=None, required=False, empty_label='Tous les élèves')

    def __init__(self, space, query):
        today = timezone.localdate()
        params = query.copy()
        params.setdefault('start', (today - timedelta(days=29)).isoformat())
        params.setdefault('end', today.isoformat())
        super().__init__(params)
        self.fields['department'].queryset = space.populated_departments(space.students)
        self.fields['student'].queryset = space.students.order_by('admission_student__name', 'pk')
        for name in ('start', 'end'):
            self.fields[name].widget = forms.DateInput(
                format='%Y-%m-%d', attrs={'type': 'date', 'max': today.isoformat()}
            )
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'

    def clean(self):
        data = super().clean()
        if data.get('end') and data['end'] > timezone.localdate():
            self.add_error('end', 'La période doit se terminer au plus tard aujourd’hui.')
        if data.get('start') and data.get('end') and data['start'] > data['end']:
            self.add_error('end', 'La fin doit suivre ou égaler la date de début.')
        return data


def accessible_calls(space):
    return DailyAttendance.objects.filter(
        institute=space.school, student__in=space.students, department__in=space.departments,
    )


@login_required
def attendance_report(request):
    space = staff(request)
    form = AttendanceFilters(space, request.GET)
    context = {'space': space, 'form': form}
    if form.is_valid():
        data = form.cleaned_data
        student, department = data['student'], data['department']
        calls = accessible_calls(space).filter(day__range=(data['start'], data['end']))
        filters = {'start': data['start'], 'end': data['end']}
        if department:
            calls = calls.filter(department=department)
            filters['department'] = department.pk
        context['period'] = urlencode(filters)
        if student:
            calls = calls.filter(student=student)
            filters['student'] = student.pk
        counts = {
            'total': Count('pk'),
            'present': Count('pk', filter=Q(status='present')),
            'late': Count('pk', filter=Q(status='late')),
            'absent': Count('pk', filter=Q(status='absent')),
            'excused': Count('pk', filter=Q(status='excused')),
        }
        totals = calls.aggregate(**counts)
        if totals['total']:
            totals['rate'] = 100 * (totals['present'] + totals['late']) / totals['total']
        if student:
            rows = calls.select_related('department').order_by('-day')
        else:
            rows = calls.values(
                'student_id', 'student__admission_student__name', 'student__registration_number', 'department__name'
            ).annotate(**counts).order_by('department__name', 'student__admission_student__name', 'student_id')
        context.update(
            student=student, totals=totals, page=page(request, rows), report_filters=urlencode(filters),
        )
    return render(request, 'school_modules/vie/report.html', context)


@login_required
@require_POST
def excuse_absence(request, pk):
    space = staff(request)
    with transaction.atomic():
        call = get_object_or_404(accessible_calls(space).select_for_update(), pk=pk)
        note = request.POST.get('note', '').strip()
        if call.status != 'absent':
            messages.error(request, 'Ce statut a changé. Vérifiez le registre.')
        elif not note or len(note) > 200:
            messages.error(request, 'Indiquez la référence du justificatif, dans la limite de 200 caractères.')
        else:
            call.status = 'excused'
            call.note = note
            call.recorded_by = request.user
            call.save(update_fields=['status', 'note', 'recorded_by', 'updated_at'])
            messages.success(request, 'Absence justifiée dans le registre.')
    params = {k: request.GET[k] for k in ('start', 'end', 'department', 'page') if k in request.GET}
    params['student'] = call.student_id
    return redirect(reverse('school_modules:attendance_report') + '?' + urlencode(params))
