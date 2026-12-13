"""
Vues métier des 5 modules complémentaires inspirés de membres.ecolemedia.net :
1. Cahier de texte numérique (`cahier_de_texte_view`)
2. Devoirs & Notifications Devoirs (`devoirs_notifications_view`)
3. Transfert d'élèves entre établissements (`transferts_eleves_view`)
4. Répartition automatique équilibrée des élèves en classes (`repartition_auto_view`)
5. Actualisation élèves & Contrôle qualité DESPS (`actualisation_eleves_view`)
6. Paramètre pédagogique : Inclusion de la note de conduite dans la moyenne (`toggle_conduite_moyenne_view`)
"""

from collections import Counter

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.core.exceptions import PermissionDenied
from .workspace import workspace
from .planning import school_subjects
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from django_school_management.academics.models import Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student

from .models import (
    CLASS_INDICES_ALPHA,
    CLASS_INDICES_NUMERIC,
    CahierDeTexteEntry,
    DevoirMaison,
    SMSMessage,
    SchoolModuleSettings,
    StudentExtendedProfile,
    StudentTransferRequest,
)


@login_required
def cahier_de_texte_view(request):
    """Cahier de texte numérique par classe, matière et séance."""
    space = workspace(request)
    if not space.academic:
        raise PermissionDenied
    records = CahierDeTexteEntry.objects.filter(department__in=space.departments)
    if space.role == 'teacher':
        records = records.filter(created_by=request.user)
    if request.method == 'POST':
        action = request.POST.get('action') or 'add'
        if action == 'delete':
            records.filter(pk=request.POST.get('entry_id')).delete()
            messages.info(request, 'Séance supprimée du cahier de texte.')
            return redirect('school_modules:cahier_de_texte')

        dept_id = request.POST.get('department')
        subj_id = request.POST.get('subject')
        if dept_id and subj_id:
            get_object_or_404(space.departments, pk=dept_id)
            get_object_or_404(school_subjects(space.school), pk=subj_id)
            if space.role == 'teacher' and not space.assignments.filter(
                Q(department_id=dept_id) | Q(batch__department_id=dept_id), subject_id=subj_id
            ).exists():
                raise PermissionDenied
        if request.POST.get('teacher'):
            get_object_or_404(space.teachers, pk=request.POST['teacher'])
        title = (request.POST.get('title') or '').strip()
        content = (request.POST.get('lesson_content') or '').strip()
        if dept_id and subj_id and title and content:
            CahierDeTexteEntry.objects.create(
                department_id=dept_id,
                subject_id=subj_id,
                teacher_id=request.POST.get('teacher') or None,
                session_date=request.POST.get('session_date') or timezone.localdate(),
                duration_hours=request.POST.get('duration_hours') or 1.0,
                title=title,
                lesson_content=content,
                homework_assigned=(request.POST.get('homework_assigned') or '').strip(),
                created_by=request.user,
            )
            messages.success(request, f"Séance « {title} » enregistrée dans le cahier de texte.")
        else:
            messages.error(request, 'Veuillez renseigner la classe, la matière, le titre et le contenu.')
        return redirect('school_modules:cahier_de_texte')

    dept_filter = request.GET.get('department') or ''
    subj_filter = request.GET.get('subject') or ''
    entries = records.select_related('department', 'subject', 'teacher').all()
    if dept_filter:
        entries = entries.filter(department_id=dept_filter)
    if subj_filter:
        entries = entries.filter(subject_id=subj_filter)

    return render(request, 'school_modules/cahier_de_texte.html', {
        'entries': entries[:80],
        'departments': space.departments.order_by('name'),
        'subjects': school_subjects(space.school).order_by('name'),
        'teachers': space.teachers.order_by('name'),
        'dept_filter': dept_filter,
        'subj_filter': subj_filter,
        'today': timezone.localdate(),
    })


@login_required
@transaction.atomic
def devoirs_notifications_view(request):
    """Gestion des devoirs programmés et notifications parents/élèves."""
    space = workspace(request)
    if not space.academic:
        raise PermissionDenied
    records = DevoirMaison.objects.filter(department__in=space.departments)
    if space.role == 'teacher':
        records = records.filter(created_by=request.user)
    if request.method == 'POST':
        action = request.POST.get('action') or 'add'
        if action == 'delete':
            records.filter(pk=request.POST.get('devoir_id')).delete()
            messages.info(request, 'Devoir supprimé.')
            return redirect('school_modules:devoirs_notifications')

        if action == 'notify':
            if 'sms' in space.denied:
                raise PermissionDenied
            devoir = get_object_or_404(records.select_for_update(of=('self',)), pk=request.POST.get('devoir_id'))
            if devoir.is_notified:
                messages.warning(request, 'Notification déjà préparée.')
                return redirect('school_modules:devoirs_notifications')
            students = space.students.filter(
                admission_student__choosen_department=devoir.department
            ).select_related('admission_student', 'extended_profile')
            sent_count = 0
            for st in students:
                phone = getattr(getattr(st, 'extended_profile', None), 'whatsapp_correspondant', '') or st.guardian_mobile
                if phone:
                    SMSMessage.objects.create(
                        direction='outbound',
                        category='devoir', student=st, institute=space.school,
                        recipient_phone=phone[:30],
                        recipient_name=st.admission_student.name[:120],
                        body=f"[DEVOIR {devoir.department.name}] {devoir.subject.name}: {devoir.title} (pour le {devoir.due_date.strftime('%d/%m/%Y')}).",
                        status='pending',
                        sent_by=request.user,
                    )
                    sent_count += 1
            devoir.is_notified = sent_count > 0
            devoir.save(update_fields=['is_notified'])
            messages.success(
                request,
                f"Notification du devoir « {devoir.title} » mise en attente ({sent_count} parent(s)/élève(s)).",
            )
            return redirect('school_modules:devoirs_notifications')

        dept_id = request.POST.get('department')
        subj_id = request.POST.get('subject')
        if dept_id and subj_id:
            get_object_or_404(space.departments, pk=dept_id)
            get_object_or_404(school_subjects(space.school), pk=subj_id)
            if space.role == 'teacher' and not space.assignments.filter(
                Q(department_id=dept_id) | Q(batch__department_id=dept_id), subject_id=subj_id
            ).exists():
                raise PermissionDenied
        if request.POST.get('teacher'):
            get_object_or_404(space.teachers, pk=request.POST['teacher'])
        title = (request.POST.get('title') or '').strip()
        due_date = request.POST.get('due_date')
        if dept_id and subj_id and title and due_date:
            DevoirMaison.objects.create(
                department_id=dept_id,
                subject_id=subj_id,
                teacher_id=request.POST.get('teacher') or None,
                devoir_type=request.POST.get('devoir_type') or 'devoir_maison',
                title=title,
                instructions=(request.POST.get('instructions') or '').strip(),
                due_date=due_date,
                notify_parents=request.POST.get('notify_parents') == 'on',
                created_by=request.user,
            )
            messages.success(request, f"Devoir « {title} » programmé avec succès.")
        else:
            messages.error(request, 'Veuillez renseigner tous les champs obligatoires du devoir.')
        return redirect('school_modules:devoirs_notifications')

    devoirs = records.select_related('department', 'subject', 'teacher').all()
    return render(request, 'school_modules/devoirs_notifications.html', {
        'devoirs': devoirs[:80],
        'departments': space.departments.order_by('name'),
        'subjects': school_subjects(space.school).order_by('name'),
        'teachers': space.teachers.order_by('name'),
        'type_choices': DevoirMaison.TYPE_CHOICES,
    })


@login_required
@transaction.atomic
def transferts_eleves_view(request):
    """Demandes de transfert d'élèves entre établissements (envoi / réception / validation)."""
    space = workspace(request)
    destinations = InstituteProfile.objects.filter(active=True).exclude(pk=space.school.pk)
    transfers = StudentTransferRequest.objects.filter(Q(from_institute=space.school) | Q(to_institute=space.school))
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_transfer':
            student_id = request.POST.get('student_id')
            from_id = request.POST.get('from_institute')
            to_id = request.POST.get('to_institute')
            reason = (request.POST.get('reason') or '').strip()
            if from_id and from_id != str(space.school.pk):
                raise PermissionDenied
            if student_id and to_id:
                student = get_object_or_404(space.students.select_for_update(of=('self',)), pk=student_id)
                get_object_or_404(destinations, pk=to_id)
                if transfers.filter(student=student, status='pending').exists():
                    messages.warning(request, 'Une demande est déjà en attente pour cet élève.')
                    return redirect('school_modules:transferts_eleves')
                StudentTransferRequest.objects.create(
                    student_id=student_id,
                    from_institute=space.school,
                    to_institute_id=to_id,
                    reason=reason,
                    requested_by=request.user,
                )
                messages.success(request, "Demande de transfert d'élève enregistrée et transmise.")
            else:
                messages.error(request, "Veuillez choisir un élève et deux établissements distincts.")
            return redirect('school_modules:transferts_eleves')

        if action in ('approve', 'reject'):
            tr = get_object_or_404(
                transfers.select_for_update(), pk=request.POST.get('transfer_id'),
                to_institute=space.school, status=StudentTransferRequest.STATUS_PENDING,
            )
            tr.status = (
                StudentTransferRequest.STATUS_APPROVED
                if action == 'approve'
                else StudentTransferRequest.STATUS_REJECTED
            )
            tr.processed_by = request.user
            tr.processed_at = timezone.now()
            tr.save(update_fields=['status', 'processed_by', 'processed_at'])
            if action == 'approve':
                ext, _ = StudentExtendedProfile.objects.get_or_create(student=tr.student)
                ext.etablissement_anterieur = tr.from_institute.name
                ext.save(update_fields=['etablissement_anterieur'])
                messages.success(request, f"Transfert de {tr.student.admission_student.name} accepté.")
            else:
                messages.warning(request, f"Transfert de {tr.student.admission_student.name} refusé.")
            return redirect('school_modules:transferts_eleves')

    return render(request, 'school_modules/transferts_eleves.html', {
        'school': space.school,
        'transfers': transfers.select_related(
            'student__admission_student', 'from_institute', 'to_institute'
        ).all()[:60],
        'students': workspace(request).students.select_related('admission_student').order_by('-id')[:100],
        'institutes': destinations.order_by('name'),
    })


@login_required
@transaction.atomic
def repartition_auto_view(request):
    """Répartition automatique et équilibrée des élèves en classes (indices 1..N ou A..Z)."""
    departments = workspace(request).departments.order_by('name')
    selected_dept_id = request.POST.get('department') or request.GET.get('department') or ''
    summary = []

    if request.method == 'POST' and selected_dept_id:
        dept = get_object_or_404(departments, pk=selected_dept_id)
        naming_style = request.POST.get('naming_style') or 'numeric'  # numeric (1..20) or alpha (A..M)
        pool = CLASS_INDICES_NUMERIC if naming_style == 'numeric' else CLASS_INDICES_ALPHA
        num_classes = max(1, min(len(pool), int(request.POST.get('num_classes') or 2)))
        indices = pool[:num_classes]

        # Tri par genre puis nom pour équilibrer garçons/filles en serpentin (round-robin)
        students = list(
            Student.objects.filter(admission_student__choosen_department=dept)
            .select_related('admission_student')
            .order_by('admission_student__gender', 'admission_student__name')
        )
        counts = {idx: 0 for idx in indices}
        for i, st in enumerate(students):
            chosen_idx = indices[i % num_classes]
            ext, _ = StudentExtendedProfile.objects.get_or_create(student=st)
            ext.niveau_label = dept.name
            ext.classe_indice = chosen_idx
            ext.save(update_fields=['niveau_label', 'classe_indice'])
            counts[chosen_idx] += 1

        messages.success(
            request,
            f"{len(students)} élève(s) de {dept.name} réparti(s) équitablement dans {num_classes} classe(s) ({', '.join(indices)}).",
        )
        return redirect(f"{request.path}?department={dept.pk}")

    # Aperçu actuel par niveau / indice
    if selected_dept_id:
        dept = departments.filter(pk=selected_dept_id).first()
        if dept:
            profiles = StudentExtendedProfile.objects.filter(
                student__admission_student__choosen_department=dept
            ).select_related('student__admission_student')
            grouped = {}
            for p in profiles:
                idx = p.classe_indice or 'Non attribué'
                grouped.setdefault(idx, {'total': 0, 'boys': 0, 'girls': 0})
                grouped[idx]['total'] += 1
                g = (p.student.admission_student.gender or '').lower()
                if g in ('male', 'm'):
                    grouped[idx]['boys'] += 1
                else:
                    grouped[idx]['girls'] += 1
            summary = sorted(grouped.items())

    return render(request, 'school_modules/repartition_auto.html', {
        'departments': departments,
        'selected_dept_id': str(selected_dept_id),
        'summary': summary,
    })


@login_required
def actualisation_eleves_view(request):
    """
    Module « Actualisation élèves » (DESPS) :
    Analyse automatique de la qualité des dossiers élèves et détection d'anomalies
    (matricule manquant/doublon, photo manquante, date de naissance manquante,
    LV2 manquante à partir de la 4ème, WhatsApp correspondant manquant).
    """
    students = list(
        workspace(request).students.select_related('admission_student', 'admission_student__choosen_department', 'extended_profile')
        .order_by('admission_student__name')
    )

    reg_counts = Counter(
        (st.registration_number or '').strip().upper()
        for st in students
        if (st.registration_number or '').strip()
    )
    lv2_required_levels = {'4ème', '3ème', '2nde A', '2nde C', '1ère A', 'Tle A'}

    anomalies = []
    stats = {
        'total': len(students),
        'missing_matricule': 0,
        'duplicate_matricule': 0,
        'missing_photo': 0,
        'missing_dob': 0,
        'missing_lv2': 0,
        'missing_whatsapp': 0,
    }

    for st in students:
        adm = st.admission_student
        ext = getattr(st, 'extended_profile', None)
        issues = []
        reg = (st.registration_number or '').strip().upper()

        if not reg:
            stats['missing_matricule'] += 1
            issues.append('Matricule manquant')
        elif reg_counts[reg] > 1:
            stats['duplicate_matricule'] += 1
            issues.append(f'Matricule en doublon ({reg})')

        if not adm.photo:
            stats['missing_photo'] += 1
            issues.append('Photo absente')

        if not getattr(adm, 'date_of_birth', None):
            stats['missing_dob'] += 1
            issues.append('Date de naissance manquante')

        niveau = (ext.niveau_label if ext and ext.niveau_label else (adm.choosen_department.name if adm.choosen_department else ''))
        if niveau in lv2_required_levels and not (ext and ext.lv2):
            stats['missing_lv2'] += 1
            issues.append('LV2 non renseignée')

        if not (ext and ext.whatsapp_correspondant) and not st.guardian_mobile:
            stats['missing_whatsapp'] += 1
            issues.append('Contact WhatsApp / parent manquant')

        if issues:
            anomalies.append({
                'student': st,
                'niveau': niveau or '—',
                'issues': issues,
            })

    conformes = stats['total'] - len(anomalies)
    taux_conformite = round((conformes / stats['total']) * 100, 1) if stats['total'] else 100.0

    return render(request, 'school_modules/actualisation_eleves.html', {
        'stats': stats,
        'anomalies': anomalies[:100],
        'conformes': conformes,
        'taux_conformite': taux_conformite,
    })


@login_required
def toggle_conduite_moyenne_view(request):
    """Active / désactive l'inclusion de la note de conduite dans la moyenne générale."""
    settings_obj, _ = SchoolModuleSettings.objects.get_or_create(pk=1)
    if request.method == 'POST':
        settings_obj.include_conduite_in_average = request.POST.get('include_conduite') == 'on'
        settings_obj.updated_by = request.user
        settings_obj.save(update_fields=['include_conduite_in_average', 'updated_by'])
        state = 'incluse dans' if settings_obj.include_conduite_in_average else 'exclue de'
        messages.success(request, f"La note de conduite est désormais {state} la moyenne générale.")
    return redirect(request.POST.get('next') or 'school_modules:parametrage_hub')


@login_required
def teacher_dashboard_ecolemedia_view(request):
    space = workspace(request)
    if not space.school and request.user.requested_role == 'teacher' and request.user.approval_status == 'a':
        return render(request, 'school_modules/teacher_dashboard_ecolemedia.html')
    if not space.academic:
        raise PermissionDenied
    entries = CahierDeTexteEntry.objects.filter(department__in=space.departments, created_by=request.user)
    homework = DevoirMaison.objects.filter(department__in=space.departments, created_by=request.user)
    return render(request, 'school_modules/teacher_dashboard_ecolemedia.html', {
        'my_entries_count': entries.count(), 'my_devoirs_count': homework.count(),
        'classes': space.departments, 'entries': entries.select_related('subject', 'department')[:6],
        'upcoming': homework.filter(due_date__gte=timezone.localdate()).order_by('due_date')[:6],
    })
