from datetime import date
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from .photo_upload import portrait
from .planning import school_subjects, selected
from .classes_ecole import classes_de, filtrer, libelle, libelle_eleve, lire_classe
from .workspace import workspace
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from django_school_management.academics.models import Semester

from .models import (
    ProfesseurPrincipal,
    SMSMessage,
    StudentConductAbsence,
    TRIMESTRE_CHOICES,
)
from .services import (
    calculate_sms_segments,
    csv_response,
    export_photos_zip_response,
    export_tabular_response,
)


def refused_exports(space):
    """Fichiers retirés de la page et refusés à l'envoi : démarches DESPS ou notes hors des droits du compte."""
    from .excel_students import FORMATS, permitted

    aliases = {'rapport_trimestriel': 'rapport_trim_1', 'transfert_desps': 'desps_moyennes', 'desps_classes': 'classes_desps'}
    slugs = {slug: slug for slug, _, _ in FORMATS} | aliases
    return {name for name, slug in slugs.items() if not permitted(space, slug)}


# =====================================================================
# 10. GENERATION EN EXCEL (21 EXPORTS OFFICIELS ELEVES & PERSONNELS)
# =====================================================================

@login_required
def exports_excel_hub(request):
    if request.method == 'GET' and 'autres' not in request.GET:
        from .excel_students import excel_students
        return excel_students(request)
    space = workspace(request)
    from .bulletins import school_roster
    from django.http import HttpResponseBadRequest

    years, year, roster = school_roster(space, request.POST if request.method == 'POST' else request.GET)
    if request.method == 'POST':
        from django.core.exceptions import PermissionDenied

        export_type = request.POST.get('export_type', 'eleves_classe')
        if export_type in refused_exports(space):
            raise PermissionDenied
        dept_id = request.POST.get('department') or None
        indice = (request.POST.get('classe_indice') or '').strip()
        sem_id = request.POST.get('semester') or None
        subject_id = request.POST.get('subject') or None
        trimestre = request.POST.get('trimestre') or '1'
        if trimestre not in ('1', '2', '3'):
            return HttpResponseBadRequest('Trimestre invalide.')
        try:
            date_start, date_end = (
                date.fromisoformat(request.POST[key]) if request.POST.get(key) else None for key in ('date_start', 'date_end'))
        except ValueError:
            return HttpResponseBadRequest('Date invalide.')
        if any(value and (not value.isdecimal() or len(value) > 18) for value in (sem_id, subject_id)):
            return HttpResponseBadRequest('Sélection invalide.')
        file_format = (request.POST.get('file_format') or 'xlsx').lower()
        ext_suffix = 'csv' if file_format == 'csv' else 'xlsx'

        def _respond(base_name, headers, rows):
            if ext_suffix == 'csv':
                return csv_response(base_name, headers, rows)
            return export_tabular_response(f'{base_name}.xlsx', headers, rows)

        if export_type == 'personnels':
            headers = ['ID', 'Matricule', 'Nom & Prénoms', 'Email', 'Téléphone', 'Fonction', 'Date création']
            rows = [
                [
                    t.pk,
                    getattr(t, 'employee_id', ''),
                    t.name,
                    getattr(t, 'email', ''),
                    getattr(t, 'mobile', ''),
                    str(getattr(t, 'designation', '') or ''),
                    t.created,
                ]
                for t in space.teachers.select_related('designation').all()
            ]
            return _respond('export_personnels_enseignants', headers, rows)

        if dept_id:
            if lire_classe(dept_id)[0] is None:
                return HttpResponseBadRequest('Classe invalide.')
        roster = filtrer(roster, dept_id, indice)
        if not roster.exists():
            return HttpResponseBadRequest('Aucun élève inscrit pour cette sélection.')
        if export_type == 'personnels_pp':
            from django.db.models import Exists, OuterRef

            principals = ProfesseurPrincipal.objects.filter(
                Q(ac_session_id=year) | Q(ac_session=None), teacher__institute=space.school,
                department__in=space.populated_departments(roster),
            ).filter(Q(classe_indice='') | Exists(roster.filter(
                admission_student__choosen_department_id=OuterRef('department_id'),
                section=OuterRef('classe_indice'),
            )))
            headers = ['Classe', 'Professeur Principal', 'Téléphone', 'Email', 'Année scolaire']
            rows = [
                [
                    libelle(pp.department.name, pp.classe_indice),
                    pp.teacher.name,
                    getattr(pp.teacher, 'mobile', ''),
                    getattr(pp.teacher, 'email', ''),
                    str(pp.ac_session or ''),
                ]
                for pp in principals.select_related('department', 'teacher', 'ac_session').all()
            ]
            return _respond('export_professeurs_principaux', headers, rows)

        students = roster.select_related(
            'admission_student__choosen_department', 'semester', 'batch', 'ac_session', 'extended_profile'
        ).order_by('admission_student__name')
        if sem_id:
            students = students.filter(semester_id=sem_id)
        if date_start:
            students = students.filter(created__date__gte=date_start)
        if date_end:
            students = students.filter(created__date__lte=date_end)

        def averages():
            """Mêmes moyennes que les bulletins. Aucune note n'est pas un zéro : l'élève est non classé."""
            from .moyennes import term_averages
            return term_averages(space.school, students)

        if export_type == 'contacts_whatsapp':
            headers = ['Matricule', 'Nom Élève', 'Classe', 'Téléphone Élève', 'WhatsApp / Tuteur']
            rows = []
            for s in students:
                ext = getattr(s, 'extended_profile', None)
                cls = libelle_eleve(s)
                rows.append([
                    s.registration_number or s.temporary_id,
                    s.admission_student.name,
                    cls,
                    s.admission_student.mobile_number,
                    (ext.whatsapp_correspondant if ext and ext.whatsapp_correspondant else None)
                    or s.guardian_mobile
                    or s.admission_student.guardian_mobile_number,
                ])
            return _respond('contacts_whatsapp_eleves', headers, rows)

        if export_type == 'saisie_moyenne':
            subj = school_subjects(space.school).filter(pk=subject_id).first()
            headers = ['matricule', 'nom_prenoms', 'classe', 'matiere', 'bareme', 'moyenne']
            rows = [
                [
                    s.registration_number or s.temporary_id,
                    s.admission_student.name,
                    libelle_eleve(s),
                    subj.name if subj else '',
                    '20',
                    '',
                ]
                for s in students
            ]
            return _respond(f'saisie_moyenne_T{trimestre}', headers, rows)

        if export_type in ('boursiers_classe', 'boursiers_niveau'):
            boursiers = students.filter(
                Q(extended_profile__regime_bourse__icontains='Boursier')
            ).exclude(extended_profile__regime_bourse__iexact='Non Boursier')
            headers = ['Matricule', 'Nom & Prénoms', 'Sexe', 'Classe', 'Régime Bourse', 'Statut', 'Contact Parent']
            rows = []
            for s in boursiers:
                ext = getattr(s, 'extended_profile', None)
                cls = libelle_eleve(s)
                rows.append([
                    s.registration_number or s.temporary_id,
                    s.admission_student.name,
                    s.admission_student.gender or '',
                    cls,
                    ext.regime_bourse if ext else 'Boursier',
                    ext.statut_affecte if ext else '',
                    s.guardian_mobile or s.admission_student.guardian_mobile_number,
                ])
            return _respond(export_type, headers, rows)

        if export_type in ('moyennes_annuelles', 'rapport_annuel_classe', 'cio_fin_annee'):
            headers = ['Matricule', 'Nom & Prénoms', 'Sexe', 'Classe', 'Moy. T1', 'Moy. T2', 'Moy. T3', 'Moy. Annuelle (/20)', 'Décision']
            rows = []
            from .models import AnnualAcademicResult
            from .moyennes import yearly
            from .secondaire import Rules
            means, rules = averages(), Rules(space.school)
            official = {(r.student_id, r.academic_session_id): r for r in AnnualAcademicResult.objects.filter(
                institute=space.school, student__in=students,
                validation_status__in=(AnnualAcademicResult.STATUS_VALIDATED, AnnualAcademicResult.STATUS_CORRECTED))}
            for s in students:
                ext = getattr(s, 'extended_profile', None)
                cls = libelle_eleve(s)
                t1, t2, t3 = (means[s.pk].get(n) for n in (1, 2, 3))
                result = official.get((s.pk, s.ac_session_id))
                if result:
                    ann, decision = result.mga, result.get_council_decision_display()
                else:
                    # Sans résultat validé, l'export ne décide rien à la place du conseil.
                    present = [v for v in (t1, t2, t3) if v is not None]
                    ann = yearly(means[s.pk], rules.weights(s.admission_student.choosen_department))
                    decision = ('Non classé' if not present else 'Année incomplète' if len(present) < 3
                                else 'À décider par le conseil')
                rows.append([
                    s.registration_number or s.temporary_id,
                    s.admission_student.name,
                    s.admission_student.gender or '',
                    cls,
                    *('' if value is None else value for value in (t1, t2, t3, ann)),
                    decision,
                ])
            return _respond(export_type, headers, rows)

        if export_type in (
            'desps_moyennes', 'transfert_desps', 'rapport_trimestriel',
            'rapport_trim_1', 'rapport_trim_2', 'cio', 'dob_moyennes', 'dob_actu_moyenne',
        ):
            headers = ['Matricule', 'Nom & Prénoms', 'Genre', 'Classe', 'Statut', f'Moyenne Pondérée T{trimestre} (/20)', 'Observation']
            rows = []
            means = averages()
            for s in students:
                ext = getattr(s, 'extended_profile', None)
                cls = libelle_eleve(s)
                avg = means[s.pk].get(int(trimestre))
                rows.append([
                    s.registration_number or s.temporary_id,
                    s.admission_student.name,
                    s.admission_student.gender or '',
                    cls,
                    ext.statut_affecte if ext else 'Non Affecté',
                    '' if avg is None else avg,
                    'Non classé' if avg is None else '10 et plus' if avg >= 10 else 'Moins de 10',
                ])
            return _respond(f'{export_type}_T{trimestre}', headers, rows)

        if export_type == 'abs_pointeuse':
            headers = ['Matricule', 'Nom & Prénoms', 'Classe', 'Heures Absence', 'Note Conduite', 'Trimestre']
            rows = [
                [
                    a.student.registration_number or a.student.temporary_id,
                    a.student.admission_student.name,
                    libelle_eleve(a.student),
                    a.absence_hours,
                    a.conduct_score if a.conduct_score is not None else '',
                    a.get_trimestre_display(),
                ]
                for a in StudentConductAbsence.objects.filter(student__in=students).select_related('student__admission_student__choosen_department').all()
            ]
            return _respond('fichier_abs_pointeuse', headers, rows)

        # Export standard élèves (DESPS classes, par classe, par période, DFA-DPES, DOB identité)
        headers = ['Matricule', 'IDEE', 'Nom & Prénoms', 'Genre', 'Date Naissance', 'Lieu Naissance', 'Nationalité', 'Classe', 'Statut', 'LV2', 'Téléphone Tuteur']
        rows = []
        for s in students:
            ext = getattr(s, 'extended_profile', None)
            cls = libelle_eleve(s)
            rows.append([
                s.registration_number or '',
                s.temporary_id or s.roll or '',
                s.admission_student.name,
                s.admission_student.gender or '',
                s.admission_student.date_of_birth or '',
                ext.lieu_naissance if ext else '',
                ext.nationalite if ext else 'IVOIRIENNE',
                cls,
                ext.statut_affecte if ext else 'Non Affecté',
                ext.lv2 if ext else '',
                (ext.whatsapp_correspondant if ext and ext.whatsapp_correspondant else None)
                or s.guardian_mobile
                or s.admission_student.guardian_mobile_number,
            ])
        return _respond(export_type, headers, rows)

    return render(request, 'school_modules/exports_excel_hub.html', {
        'years': years, 'year': year,
        'classes': classes_de(roster),
        'semesters': Semester.objects.all().order_by('number'),
        'subjects': school_subjects(space.school).all().order_by('name'),
        'trimestres': TRIMESTRE_CHOICES,
        'refuses': refused_exports(space),
    })


# =====================================================================
# 11. GESTION DES MESSAGES (SMS)
# =====================================================================

def _period(params):
    """Bornes facultatives de la période, ignorées si elles sont invalides."""
    from django.utils.dateparse import parse_date

    bounds = []
    for key in ('start', 'end'):
        try:
            bounds.append(parse_date(params.get(key, '')))
        except ValueError:
            bounds.append(None)
    return bounds


SMS_TABS = ('preparer', 'pending', 'sent', 'inbox')


def _tab_url(route, tab):
    return f"{reverse('school_modules:' + route)}?tab={tab}"


def _send_queue(request, history):
    from .sms_delivery import queue, send_queued

    waiting = history.filter(direction='outbound')
    if request.POST.get('scope') != 'continue':
        ids = request.POST.getlist('message')
        if any(not pk.isdecimal() or len(pk) > 18 for pk in ids):
            raise PermissionDenied
        if request.POST.get('scope') == 'all':
            chosen = waiting.filter(status='pending', queued_at=None)
        else:
            chosen = waiting.filter(pk__in=ids)
        if not queue(chosen) and not waiting.filter(status='pending', queued_at__isnull=False).exists():
            messages.warning(request, 'Sélectionnez au moins un message en attente.')
            return
    sent, left = send_queued(waiting)
    if sent:
        messages.success(request, f'{sent} SMS remis au prestataire.')
    if left:
        messages.info(request, f'{left} message(s) restent dans la file. Utilisez « Continuer l’envoi ».')
    if not sent and not left:
        messages.warning(request, 'Aucun SMS remis. Consultez le motif de chaque message.')


@login_required
def sms_hub(request):
    from .family_alerts import ready
    from .sms_delivery import phone_of

    space = workspace(request)
    history = SMSMessage.objects.filter(institute=space.school)
    if not space.management:
        # La caisse suit ses relances, pas les notes ni les absences.
        history = history.filter(category__in=('info', 'relance', 'reception'))
    categories = {key: label for key, label in SMSMessage.CATEGORY_CHOICES
                  if key != 'reception' and (space.management or key in ('info', 'relance'))}
    calc_result = None
    if request.method == 'POST':
        action = request.POST.get('action')
        category = request.POST.get('category', 'info')
        if category not in categories:
            category = 'info'
        if action == 'calculate_size':
            calc_result = calculate_sms_segments(request.POST.get('sample_text', ''))
        elif action == 'send_sms':
            phone = (request.POST.get('recipient_phone') or '').strip()[:30]
            name = (request.POST.get('recipient_name') or '').strip()[:150]
            body = (request.POST.get('body') or '').strip()[:1530]
            student_id = request.POST.get('student') or None
            if student_id:
                if not student_id.isdecimal() or len(student_id) > 18:
                    raise PermissionDenied
                st = get_object_or_404(space.students, pk=student_id)
                if not phone:
                    phone = phone_of(st) or st.guardian_mobile or st.admission_student.guardian_mobile_number or ''
                    name = st.admission_student.name
            if phone and body:
                seg = calculate_sms_segments(body)
                SMSMessage.objects.create(
                    direction='outbound', category=category, institute=space.school, status='pending',
                    recipient_phone=phone, recipient_name=name, student_id=student_id, body=body,
                    sms_count=max(1, seg['segments']), sent_by=request.user,
                )
                messages.success(request, f"SMS préparé pour {phone} ({seg['segments']} segment(s)). "
                                          'Vérifiez-le puis lancez l’envoi.')
            else:
                messages.error(request, 'Veuillez renseigner un numéro de téléphone et un message.')
                return redirect(_tab_url('sms_hub', 'preparer'))
            return redirect(_tab_url('sms_hub', 'pending'))
        elif action == 'send_bulk_csv' and request.FILES.get('csv_file'):
            from .views_monecole import _parse_tabular_upload

            upload = request.FILES['csv_file']
            if upload.size > 2 * 1024 * 1024:
                messages.error(request, 'Le fichier dépasse 2 Mo.')
                return redirect(_tab_url('sms_hub', 'preparer'))
            try:
                lines = _parse_tabular_upload(upload)
            except Exception:  # classeur illisible, quel qu'en soit le motif
                messages.error(request, 'Fichier illisible. Utilisez les colonnes nom, telephone et message.')
                return redirect(_tab_url('sms_hub', 'preparer'))
            prepared = []
            for row in lines[:3000]:
                row = {str(key or '').strip().lower().replace('é', 'e'): str(value or '').strip()
                       for key, value in row.items() if not isinstance(value, list)}
                phone = row.get('telephone') or row.get('phone') or ''
                body = row.get('message') or ''
                if phone and body:
                    prepared.append(SMSMessage(
                        direction='outbound', category=category, institute=space.school, status='pending',
                        recipient_phone=phone[:30], recipient_name=row.get('nom', '')[:150], body=body[:1530],
                        sms_count=max(1, calculate_sms_segments(body[:1530])['segments']), sent_by=request.user,
                    ))
            if not prepared:
                messages.error(request, 'Aucune ligne utilisable : renseignez les colonnes nom, telephone et message.')
                return redirect(_tab_url('sms_hub', 'preparer'))
            SMSMessage.objects.bulk_create(prepared)
            messages.success(request, f"{len(prepared)} SMS mis en attente. Vérifiez-les puis lancez l’envoi.")
            return redirect(_tab_url('sms_hub', 'pending'))
        elif action == 'send_queue':
            if not ready():
                messages.error(request, 'Aucun prestataire SMS n’est configuré : rien n’a été envoyé.')
            else:
                _send_queue(request, history)
            return redirect(_tab_url('sms_hub', 'pending'))
        elif action == 'cancel_sms':
            ids = request.POST.getlist('message')
            if any(not pk.isdecimal() or len(pk) > 18 for pk in ids):
                raise PermissionDenied
            count = history.filter(direction='outbound', pk__in=ids, status__in=('pending', 'failed')).update(
                status='cancelled', queued_at=None)
            messages.info(request, f'{count} message(s) annulé(s).')
            return redirect(_tab_url('sms_hub', 'pending'))

    start, end = _period(request.GET)
    active_tab = request.GET.get('tab')
    if active_tab not in SMS_TABS:
        # Les anciens liens filtrés par période visaient l'historique des envois.
        active_tab = 'sent' if start or end else 'preparer'
    sent_qs = history.filter(direction='outbound', status='sent')
    if start:
        sent_qs = sent_qs.filter(created__date__gte=start)
    if end:
        sent_qs = sent_qs.filter(created__date__lte=end)
    waiting = history.filter(direction='outbound', status__in=['pending', 'sending', 'failed', 'unknown'])

    return render(request, 'school_modules/sms_hub.html', {
        'students': space.current_students.select_related('admission_student', 'extended_profile').order_by(
            'admission_student__name', 'pk'),
        'active_tab': active_tab,
        'categories': categories.items(),
        'sent_messages': sent_qs[:100],
        'pending_messages': waiting[:100],
        'pending_total': waiting.count(),
        'to_send': waiting.filter(status='pending', queued_at=None).count(),
        'in_queue': waiting.filter(status='pending', queued_at__isnull=False).count(),
        'inbox_messages': history.filter(direction='inbound')[:50],
        'provider': ready(),
        'total_sent_count': sent_qs.count(),
        'total_sent_segments': sent_qs.aggregate(s=Sum('sms_count'))['s'] or 0,
        'calc_result': calc_result,
        'period_start': start.isoformat() if start else '',
        'period_end': end.isoformat() if end else '',
    })


# =====================================================================
# 12. PRISE DE VUE (PHOTOS)
# =====================================================================

@login_required
def photos_hub(request):
    space = workspace(request)
    if request.method == 'POST':
        action = request.POST.get('action')
        # Revenir à la liste d'où vient l'action, sans perdre la recherche.
        back = {key: request.POST[key] for key in ('tab', 'q') if request.POST.get(key)}
        back = reverse('school_modules:photos_hub') + ('?' + urlencode(back) if back else '')
        if action == 'upload_photo':
            student = selected(space.students, request.POST.get('student_id'))
            try:
                image = portrait(request.FILES.get('photo'), request.POST.get('webcam_data', ''))
            except ValidationError as error:
                messages.error(request, error.messages[0])
            else:
                student.admission_student.photo.save(f'student_{student.pk}.jpg', image, save=True)
                messages.success(request, f"Photo enregistrée pour {student.admission_student.name}.")
            return redirect(back)

        if action == 'delete_photo':
            student = selected(space.students, request.POST.get('student_id'))
            if student.admission_student.photo:
                student.admission_student.photo.delete(save=True)
                messages.warning(request, f"Photo supprimée pour {student.admission_student.name}.")
            return redirect(back)

    if request.GET.get('export') == 'zip':
        return export_photos_zip_response(space.current_students.select_related('admission_student').all())

    q = (request.GET.get('q') or '').strip()
    all_students = space.current_students.select_related('admission_student__choosen_department')
    if q:
        all_students = all_students.filter(
            Q(admission_student__name__icontains=q) | Q(registration_number__icontains=q)
        )

    with_photo = [s for s in all_students if s.admission_student.photo and s.admission_student.photo.name]
    without_photo = [s for s in all_students if not (s.admission_student.photo and s.admission_student.photo.name)]

    return render(request, 'school_modules/photos_hub.html', {
        'active_tab': request.GET['tab'] if request.GET.get('tab') in ('without-photo', 'with-photo') else 'without-photo',
        'students': all_students[:100],
        'with_photo': with_photo[:60],
        'without_photo': without_photo[:60],
        'total_count': len(with_photo) + len(without_photo),
        'with_photo_count': len(with_photo),
        'without_photo_count': len(without_photo),
        'query': q,
    })
