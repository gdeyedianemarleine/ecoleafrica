"""
Modules complets MonEcoleNumerique (menu.php) :
13. CONTROLE LISTE ELEVES ET MOYENNES (choix_type_controle.php) — Croisement École vs DESPS/DECO
14. RECHERCHE (menu_recherche.php) — 8 critères Élèves + Recherche Personnels enseignants & administratifs
16. FICHES POUR EXAMENS (menu_fiches_examens.php) — Centres, Import DECO / Sync 3ème & Tle, Bordereaux & Étiquettes BEPC / TESTOR / BAC
"""

import csv
import io
import math
import re
import zipfile
from datetime import datetime
from decimal import Decimal
from itertools import islice

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Avg, Prefetch, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from .desps import year_students
from .planning import school_subjects, selected
from .classes_ecole import choix_retenu, classes_de, filtrer, libelle, libelle_eleve
from .services import csv_response
from .enseignements import kind_of_class
from .workspace import workspace
from .teaching_rules import current_principals
from django_school_management.academics.models import Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result
from django_school_management.students.models import Student
from django_school_management.teachers.models import Designation, Teacher

from .models import (
    EXAM_TYPE_CHOICES,
    SERIE_EXAM_CHOICES,
    DecoExamCandidate,
    DespsCrossCheckRun,
    ExamCenter,
)

User = get_user_model()


def _parse_tabular_upload(uploaded_file):
    """
    Lit un fichier CSV (séparateur ';' ou ',') ou Excel (.xlsx) et retourne une
    liste de dictionnaires aux clés normalisées en minuscules sans accents/espaces superflus.
    """
    filename = (uploaded_file.name or '').lower()
    rows = []

    if filename.endswith('.xlsx'):
        try:
            import openpyxl

            with zipfile.ZipFile(uploaded_file) as archive:
                if sum(part.file_size for part in archive.infolist()) > 60 * 1024 ** 2:
                    raise ValueError('Classeur trop volumineux après décompression')
            uploaded_file.seek(0)
            wb = openpyxl.load_workbook(uploaded_file, data_only=True, read_only=True)
            ws = wb.active
            ws.reset_dimensions()
            all_rows = list(islice(ws.iter_rows(values_only=True), 20002))
            if len(all_rows) > 20001:
                raise ValueError('Plus de 20 000 lignes')
            # En lecture seule, les cellules vides de fin de ligne ne sont pas rendues.
            width = max(map(len, all_rows), default=0)
            all_rows = [tuple(row) + (None,) * (width - len(row)) for row in all_rows]
            if not all_rows:
                return []
            headers = [str(h or '').strip().lower() for h in all_rows[0]]
            for r in all_rows[1:]:
                if not any(r):
                    continue
                row_dict = {}
                for idx, h in enumerate(headers):
                    if h:
                        row_dict[h] = '' if r[idx] is None else str(r[idx]).strip()
                # Conserver aussi l'accès par index de colonne (col_0..col_21) pour format DECO A-V
                for idx, val in enumerate(r):
                    row_dict[f'_col_{idx}'] = '' if val is None else str(val).strip()
                rows.append(row_dict)
            return rows
        except Exception:
            uploaded_file.seek(0)

    raw_bytes = uploaded_file.read()
    if raw_bytes.startswith(b'PK') or b'\0' in raw_bytes:
        raise ValueError('Classeur illisible')
    from .services import decode_text
    decoded = decode_text(raw_bytes)
    first_line = decoded.splitlines()[0] if decoded.splitlines() else ''
    delimiter = ';' if first_line.count(';') >= first_line.count(',') else ','
    reader = csv.reader(io.StringIO(decoded), delimiter=delimiter)
    all_rows = list(reader)
    if not all_rows:
        return []
    headers = [str(h or '').strip().lower() for h in all_rows[0]]
    for r in all_rows[1:]:
        if not any(cell.strip() for cell in r):
            continue
        row_dict = {}
        for idx, h in enumerate(headers):
            if h and idx < len(r):
                row_dict[h] = r[idx].strip()
        for idx, val in enumerate(r):
            row_dict[f'_col_{idx}'] = val.strip()
        rows.append(row_dict)
    return rows


def _upload_rows(request, field):
    """Lignes du fichier envoyé, ou None après avoir affiché le motif du refus."""
    upload = request.FILES.get(field)
    if not upload:
        messages.error(request, 'Choisissez un fichier Excel (.xlsx) ou CSV.')
        return None
    if upload.size > 5 * 1024 * 1024:
        messages.error(request, 'Le fichier dépasse 5 Mo.')
        return None
    try:
        rows = _parse_tabular_upload(upload)
    except Exception:  # classeur illisible, quel qu'en soit le motif
        rows = []
    if not rows:
        messages.error(request, 'Fichier vide ou illisible. Vérifiez la première feuille et ses en-têtes.')
        return None
    return rows


class SchoolAverage(float):
    def __new__(cls, value, partial):
        number = super().__new__(cls, value)
        number.partial = partial
        return number


def _school_averages(space, students):
    """Moyennes générales du bulletin, réunies selon la pondération annuelle de chaque classe.

    En cours d'année, la moyenne porte sur les trimestres notés et l'écart signalé la dit provisoire.
    """
    from .moyennes import term_averages
    from .secondaire import Rules, provisional

    students = list(students)
    averages, rules = term_averages(space.school, students), Rules(space.school)
    labels = {s.pk: getattr(s.admission_student.choosen_department, 'name', '') for s in students}
    return {pk: SchoolAverage(provisional([terms.get(n) for n in (1, 2, 3)], rules.weights(labels[pk])),
                              len(terms) < 3) for pk, terms in averages.items()}


# =====================================================================
# 13. CONTROLE LISTE ELEVES ET MOYENNES (DESPS / DECO)
# =====================================================================

def _management_space(request, module, *, exporting=False):
    space = workspace(request)
    if not space.leads(module):
        raise PermissionDenied
    if exporting and ('exports_excel' in space.denied or (space.permissions and not space.permissions.can_export)):
        raise PermissionDenied
    return space


@login_required
def controle_desps_view(request):
    """
    Croisement entre la liste des élèves et/ou moyennes de l'établissement
    et le fichier officiel de la DESPS ou DECO (choix_type_controle.php).
    """
    export_id = request.GET.get('export_run')
    space = _management_space(request, 'controle_desps', exporting=bool(export_id))
    runs = DespsCrossCheckRun.objects.filter(institute=space.school)
    if export_id:
        run_obj = selected(runs, export_id)
        headers = ['Categorie', 'Matricule', 'Nom Ecole', 'Nom DESPS/DECO', 'Classe', 'Detail / Ecart']
        rows = []
        filename = f'controle_desps_run_{run_obj.pk}.csv'
        for item in run_obj.missing_in_external:
            rows.append(['Absent fichier DESPS/DECO', item.get('matricule', ''), item.get('name', ''), '', item.get('classe', ''), 'Présent à l’école uniquement'])
        for item in run_obj.missing_in_school:
            rows.append(['Absent base École', item.get('matricule', ''), '', item.get('name', ''), item.get('classe', ''), 'Présent dans DESPS/DECO uniquement'])
        for item in run_obj.discrepancies:
            rows.append(['Écart détecté', item.get('matricule', ''), item.get('school_name', ''), item.get('external_name', ''), item.get('classe', ''), item.get('details', '')])
        return csv_response(filename, headers, rows)

    latest_run = runs.first()

    if request.method == 'POST':
        check_type = request.POST.get('check_type') or 'complet'
        source_label = (request.POST.get('source_label') or 'DESPS / DECO').strip()[:120]
        dept_id = request.POST.get('department') or ''
        if check_type not in dict(DespsCrossCheckRun.CHECK_TYPE_CHOICES):
            raise Http404('Type de contrôle inconnu.')

        school_qs = year_students(space).select_related('admission_student__choosen_department', 'extended_profile')
        if dept_id:
            school_qs = school_qs.filter(admission_student__choosen_department=selected(space.departments, dept_id))
        ext_rows = _upload_rows(request, 'external_file')
        if ext_rows is None:
            return redirect('school_modules:controle_desps')
        averages = _school_averages(space, school_qs) if check_type != 'eleves' else {}

        school_by_mat = {}
        for st in school_qs:
            mat = (st.registration_number or st.temporary_id or '').strip().upper()
            if not mat:
                continue
            ext_prof = getattr(st, 'extended_profile', None)
            dept_name = st.admission_student.choosen_department.name if st.admission_student.choosen_department else ''
            indice = ext_prof.classe_indice if ext_prof else ''
            school_by_mat[mat] = {
                'matricule': mat,
                'name': (st.admission_student.name or '').strip().upper(),
                'classe': libelle(dept_name, indice),
                'statut': (ext_prof.statut_affecte if ext_prof else 'Non Affecté'),
                'moyenne': averages.get(st.pk),
            }

        external_by_mat = {}
        for row in ext_rows:
            mat = (
                row.get('matricule')
                or row.get('mat')
                or row.get('n° matricule')
                or row.get('id')
                or row.get('_col_0')
                or ''
            ).strip().upper()
            if not mat:
                continue
            nom = (
                row.get('nom')
                or row.get('nom et prenoms')
                or row.get('nom_prenoms')
                or row.get('eleve')
                or row.get('_col_1')
                or ''
            ).strip().upper()
            prenoms = (row.get('prenoms') or row.get('prenom') or '').strip().upper()
            full_name = f"{nom} {prenoms}".strip()
            moy_raw = (row.get('moyenne') or row.get('moy') or row.get('note') or '').replace(',', '.').strip()
            try:
                moy_val = round(float(moy_raw), 2) if moy_raw != '' else None
            except ValueError:
                moy_val = None
            if moy_val is not None and not math.isfinite(moy_val):
                moy_val = None
            external_by_mat[mat] = {
                'matricule': mat,
                'name': full_name,
                'classe': (row.get('classe') or row.get('niveau') or '').strip(),
                'statut': (row.get('statut') or '').strip(),
                'moyenne': moy_val,
            }

        missing_in_external = []
        missing_in_school = []
        discrepancies = []
        matched = 0

        for mat, s_info in school_by_mat.items():
            if mat not in external_by_mat:
                missing_in_external.append(s_info)
                continue
            e_info = external_by_mat[mat]
            diffs = []
            if check_type in ('eleves', 'complet'):
                if e_info['name'] and s_info['name'] and e_info['name'] != s_info['name']:
                    diffs.append(f"Nom: École « {s_info['name']} » vs Fichier « {e_info['name']} »")
                if e_info['statut'] and e_info['statut'].lower() != s_info['statut'].lower():
                    diffs.append(f"Statut: École « {s_info['statut']} » vs Fichier « {e_info['statut']} »")
            if check_type in ('moyennes', 'complet'):
                if e_info['moyenne'] is not None:
                    if s_info['moyenne'] is None:
                        diffs.append(f"Moyenne absente à l'école (Fichier: {e_info['moyenne']}/20)")
                    elif abs(s_info['moyenne'] - e_info['moyenne']) > 0.05:
                        note = ' (provisoire, trimestre manquant)' if s_info['moyenne'].partial else ''
                        diffs.append(f"Moyenne: École {s_info['moyenne']}/20{note} vs Fichier {e_info['moyenne']}/20")
            if diffs:
                discrepancies.append({
                    'matricule': mat,
                    'school_name': s_info['name'],
                    'external_name': e_info['name'] or s_info['name'],
                    'classe': s_info['classe'] or e_info['classe'],
                    'school_avg': s_info['moyenne'],
                    'external_avg': e_info['moyenne'],
                    'details': ' | '.join(diffs),
                })
            else:
                matched += 1

        for mat, e_info in external_by_mat.items():
            if mat not in school_by_mat:
                missing_in_school.append(e_info)

        latest_run = DespsCrossCheckRun.objects.create(
            institute=space.school,
            check_type=check_type,
            source_label=source_label,
            total_school=len(school_by_mat),
            total_external=len(external_by_mat),
            matched_count=matched,
            missing_in_external=missing_in_external,
            missing_in_school=missing_in_school,
            discrepancies=discrepancies,
            created_by=request.user,
        )
        messages.success(
            request,
            f"Contrôle {latest_run.get_check_type_display()} terminé : {matched} conforme(s), "
            f"{len(discrepancies)} écart(s), {len(missing_in_external)} absent(s) DESPS/DECO, "
            f"{len(missing_in_school)} absent(s) École.",
        )
        return redirect('school_modules:controle_desps')

    run_id = request.GET.get('run')
    if run_id:
        latest_run = selected(runs, run_id)

    return render(request, 'school_modules/controle_desps.html', {
        'latest_run': latest_run,
        'recent_runs': runs[:10],
        'departments': space.populated_departments(year_students(space)),
        'check_types': DespsCrossCheckRun.CHECK_TYPE_CHOICES,
    })


# =====================================================================
# 14. RECHERCHE MULTICRITÈRES (ÉLÈVES — 8 CRITÈRES & PERSONNELS)
# =====================================================================

@login_required
def recherche_globale_view(request):
    """
    Zone centrale de recherche (menu_recherche.php) :
    - Onglet Élèves (recherche_sur_eleve.php) : 8 critères officiels
    - Onglet Personnels (recherche_sur_perso.php) : Enseignants & Administratifs
    """
    space = workspace(request)
    visible_classes = space.populated_departments()
    target = request.GET.get('target') or 'eleves'
    criterion = request.GET.get('criterion') or 'nom'

    student_results = []
    staff_results = []
    searched = bool(request.GET.get('searched'))

    if target == 'eleves':
        qs = space.current_students.select_related(
            'admission_student__choosen_department', 'extended_profile', 'ac_session', 'semester'
        ).order_by('admission_student__name')

        if searched:
            if criterion == 'nom':
                q_nom = (request.GET.get('q_nom') or '').strip()
                if q_nom:
                    qs = qs.filter(admission_student__name__icontains=q_nom)

            elif criterion == 'nationalite':
                nat = request.GET.get('nat_choice') or 'LES DEUX'
                statut = request.GET.get('statut') or 'TOUS'
                dept_id = request.GET.get('department') or ''
                if nat == 'IVOIRIENNE':
                    qs = qs.filter(extended_profile__nationalite__iexact='IVOIRIENNE')
                elif nat == 'NON IVOIRIENNE':
                    qs = qs.exclude(extended_profile__nationalite__iexact='IVOIRIENNE')
                if statut in ('Affecté', 'Non Affecté'):
                    qs = qs.filter(extended_profile__statut_affecte=statut)
                qs = filtrer(qs, dept_id)

            elif criterion == 'idee':
                q_idee = (request.GET.get('q_idee') or '').strip()
                if q_idee:
                    qs = qs.filter(
                        Q(temporary_id__icontains=q_idee)
                        | Q(roll__icontains=q_idee)
                        | Q(registration_number__icontains=q_idee)
                    )

            elif criterion == 'matricule':
                q_mat = (request.GET.get('q_matricule') or '').strip()
                if q_mat:
                    qs = qs.filter(registration_number__icontains=q_mat)

            elif criterion == 'contact_parent':
                q_contact = (request.GET.get('q_contact') or '').strip()
                if q_contact:
                    qs = qs.filter(
                        Q(guardian_mobile__icontains=q_contact)
                        | Q(admission_student__guardian_mobile_number__icontains=q_contact)
                        | Q(admission_student__mobile_number__icontains=q_contact)
                        | Q(extended_profile__contact_pere__icontains=q_contact)
                        | Q(extended_profile__contact_mere__icontains=q_contact)
                        | Q(extended_profile__contact_tuteur__icontains=q_contact)
                        | Q(extended_profile__whatsapp_correspondant__icontains=q_contact)
                    )

            elif criterion == 'ordre':
                ordre = request.GET.get('ordre_enseignement') or 'TOUS'
                niveau = (request.GET.get('niveau_label') or '').strip()
                statut = request.GET.get('statut') or 'TOUS'
                # Les classes portent leur indice (« CM2 A ») : le type vient du niveau, pas du nom exact.
                names = dict(space.departments.values_list('pk', 'name'))
                if ordre != 'TOUS':
                    kind = {'PRIMAIRE': ('prescolaire', 'primaire'), 'SECONDAIRE GENERAL': ('secondaire', '')}.get(
                        ordre, (ordre,))
                    qs = qs.filter(admission_student__choosen_department__in=[
                        pk for pk, name in names.items() if kind_of_class(name) in kind])
                if niveau:
                    qs = qs.filter(admission_student__choosen_department__in=[
                        pk for pk, name in names.items() if niveau.casefold() in name.casefold()])
                if statut in ('Affecté', 'Non Affecté'):
                    qs = qs.filter(extended_profile__statut_affecte=statut)

            elif criterion == 'classe':
                dept_id = request.GET.get('department') or ''
                indice = (request.GET.get('classe_indice') or '').strip()
                statut = request.GET.get('statut') or 'TOUS'
                qs = filtrer(qs, dept_id, indice)
                if statut in ('Affecté', 'Non Affecté'):
                    qs = qs.filter(extended_profile__statut_affecte=statut)

            elif criterion == 'periode':
                date_du = request.GET.get('date_du') or ''
                date_au = request.GET.get('date_au') or ''
                if date_du:
                    qs = qs.filter(created__date__gte=date_du)
                if date_au:
                    qs = qs.filter(created__date__lte=date_au)

            student_results = list(qs[:200])

            if request.GET.get('export') == 'csv':
                headers = ['Matricule', 'IDEE', 'Nom et Prénoms', 'Sexe', 'Classe', 'Nationalité', 'Statut', 'Contact Parent']
                rows = []
                filename = 'recherche_eleves.csv'
                for st in student_results:
                    ext = getattr(st, 'extended_profile', None)
                    rows.append([
                        st.registration_number or '',
                        st.temporary_id or '',
                        st.admission_student.name,
                        st.admission_student.gender,
                        libelle_eleve(st),
                        ext.nationalite if ext else 'IVOIRIENNE',
                        ext.statut_affecte if ext else '',
                        (ext.whatsapp_correspondant if ext and ext.whatsapp_correspondant else st.guardian_mobile) or '',
                    ])
                return csv_response(filename, headers, rows)

    else:
        # Recherches sur les Personnels (Enseignants + Personnel Administratif)
        q_staff = (request.GET.get('q_staff') or '').strip()
        staff_type = request.GET.get('staff_type') or 'tous'  # tous, enseignants, administratifs, pp
        subject_id = request.GET.get('subject') or ''
        dept_id = request.GET.get('department') or ''
        designation_id = request.GET.get('designation') or ''

        pp_by_teacher = {}
        class_ids = set(visible_classes.values_list('pk', flat=True))
        active_pp = current_principals(space.school).filter(department_id__in=class_ids)
        for pp in active_pp.select_related('department'):
            pp_by_teacher.setdefault(pp.teacher_id, []).append(pp.class_label)

        if staff_type in ('tous', 'enseignants', 'pp'):
            t_qs = workspace(request).teachers.select_related('designation').prefetch_related(
                'class_assignments__subject', 'class_assignments__department'
            )
            if q_staff:
                t_qs = t_qs.filter(
                    Q(name__icontains=q_staff)
                    | Q(mobile__icontains=q_staff)
                    | Q(email__icontains=q_staff)
                    | Q(employee_id__icontains=q_staff)
                )
            if designation_id:
                t_qs = t_qs.filter(designation_id=designation_id)
            if subject_id:
                t_qs = t_qs.filter(class_assignments__subject_id=subject_id).distinct()
            if dept_id:
                t_qs = t_qs.filter(
                    Q(class_assignments__department_id=dept_id)
                    | Q(pk__in=active_pp.filter(department_id=dept_id).values('teacher_id'))
                ).distinct()
            if staff_type == 'pp':
                t_qs = t_qs.filter(pk__in=pp_by_teacher.keys())

            for t in t_qs[:150]:
                matieres = sorted({a.subject.name for a in t.class_assignments.all() if a.subject_id})
                classes = sorted({a.department.name for a in t.class_assignments.all() if a.department_id in class_ids})
                pp_classes = pp_by_teacher.get(t.pk, [])
                staff_results.append({
                    'category': 'Enseignant',
                    'matricule': getattr(t, 'employee_id', '') or f"ENS-{t.pk}",
                    'name': t.name,
                    'fonction': str(t.designation) if t.designation else 'Professeur',
                    'matieres': ', '.join(matieres) or '—',
                    'classes': ', '.join(classes) or '—',
                    'pp_label': ', '.join(pp_classes) if pp_classes else '',
                    'contact': getattr(t, 'mobile', '') or '',
                    'email': getattr(t, 'email', '') or '',
                })

        if staff_type in ('tous', 'administratifs') and not subject_id:
            u_qs = User.objects.filter(is_active=True, institute=workspace(request).school, is_superuser=False).exclude(requested_role__in=('student', 'subscriber'))
            if q_staff:
                u_qs = u_qs.filter(
                    Q(username__icontains=q_staff)
                    | Q(email__icontains=q_staff)
                    | Q(first_name__icontains=q_staff)
                    | Q(last_name__icontains=q_staff)
                )
            for u in u_qs[:100]:
                full = f"{u.first_name} {u.last_name}".strip() or u.username
                staff_results.append({
                    'category': 'Administratif / Compte',
                    'matricule': f"ADM-{u.pk}",
                    'name': full,
                    'fonction': u.get_requested_role_display() if hasattr(u, 'get_requested_role_display') else (u.requested_role or 'Personnel'),
                    'matieres': '—',
                    'classes': '—',
                    'pp_label': '',
                    'contact': '',
                    'email': u.email or '',
                })

        if request.GET.get('export') == 'csv':
            headers = ['Catégorie', 'Matricule', 'Nom & Prénoms', 'Fonction', 'Matières', 'Classes', 'Prof. Principal', 'Contact', 'Email']
            rows = []
            filename = 'recherche_personnels.csv'
            for row in staff_results:
                rows.append([
                    row['category'], row['matricule'], row['name'], row['fonction'],
                    row['matieres'], row['classes'], row['pp_label'], row['contact'], row['email'],
                ])
            return csv_response(filename, headers, rows)

    classes = classes_de(space.current_students) if target == 'eleves' else []
    for st in student_results:
        st.classe = libelle_eleve(st)
    return render(request, 'school_modules/recherche_hub.html', {
        'target': target,
        'criterion': criterion,
        'searched': searched,
        'student_results': student_results,
        'staff_results': staff_results,
        'departments': visible_classes,
        'classes': classes,
        'selected_dept': choix_retenu(classes, request.GET.get('department'), request.GET.get('classe_indice')),
        'subjects': Subject.objects.all().order_by('name'),
        'designations': Designation.objects.all().order_by('title'),
        'params': request.GET,
    })


# =====================================================================
# 16. FICHES POUR EXAMENS (BEPC / TESTOR / BAC — BORDEREAUX & ÉTIQUETTES)
# =====================================================================

def _exam_records(space):
    # Never expose a historical candidate linked to another school's center or student.
    centers = ExamCenter.objects.filter(institute=space.school)
    # Keep nullable joins out of the SELECT FOR UPDATE used by update_or_create.
    students = Student._base_manager.filter(admission_student__choosen_department__institute=space.school)
    candidates = DecoExamCandidate.objects.filter(
        Q(center=None) | Q(center__in=centers),
        Q(student=None) | Q(student__in=students),
        institute=space.school,
    )
    return centers, candidates


def _this_year(space, candidates):
    """Candidats de l'année en cours. Ceux d'une session passée ne doivent pas être réimprimés."""
    years = [year.pk for year in (space.session, space.school.current_session) if year]
    if not years:
        return candidates
    return candidates.filter(Q(ac_session__in=years) | Q(ac_session=None))


def _sits_exam(student, exam_type):
    """La classe fait foi : « 6ème 3 » n'est pas une classe de 3ème."""
    third = r'^\s*3(?!\d)|(?<!\d)3(?:\s?i?[eè]me|[eè])(?!\w)|troisi'
    final = r'\bt(?:a?le|erm)'
    profile = getattr(student, 'extended_profile', None)
    for label in (student.admission_student.choosen_department.name, profile.niveau_label if profile else ''):
        if re.search(final, label or '', re.I):
            return exam_type == 'BAC'
        if re.search(third, label or '', re.I):
            return exam_type != 'BAC'
        if re.match(r'\s*[12456](?!\d)', label or ''):
            return False
    return False


def _exam_serie(name):
    match = re.search(r'\b(A1|A2|F2|G1|G2|B|C|D)\b', name.upper())
    return match.group(1) if match else ''


def _save_candidate(space, candidates, exam_type, matricule, values, keep=()):
    """Créer ou corriger un candidat. `keep` : champs déjà remplis cette année à ne pas écraser."""
    current = candidates.filter(exam_type=exam_type, matricule=matricule).first()
    for name, value in dict(values, matricule=matricule).items():
        limit = getattr(DecoExamCandidate._meta.get_field(name), 'max_length', None)
        if limit and len(value or '') > limit:
            return None
    if not current:
        return DecoExamCandidate.objects.create(
            institute=space.school, exam_type=exam_type, matricule=matricule, **values)
    same_year = _this_year(space, candidates).filter(pk=current.pk).exists()
    for name, value in values.items():
        if not (same_year and name in keep and getattr(current, name)):
            setattr(current, name, value)
    current.save()
    return current


@login_required
def fiches_examens_view(request):
    """
    Gestion complète des fiches d'examens (menu_fiches_examens.php) :
    - Centres de composition (BEPC, TESTOR, BAC)
    - Importation du fichier officiel DECO (20 colonnes A-V) ou synchronisation 1-clic 3ème / Terminale
    - Génération & impression des Bordereaux et Étiquettes de table BEPC / TESTOR / BAC
    """
    space = _management_space(request, 'fiches_examens')
    centers, candidates = _exam_records(space)
    if request.method == 'POST':
        action = request.POST.get('action')
        center_id = request.POST.get('center')
        center_obj = selected(centers, center_id) if center_id else None
        exam_type = request.POST.get('exam_type') or 'BEPC'
        if exam_type not in dict(EXAM_TYPE_CHOICES):
            raise Http404('Examen inconnu.')

        def back(anchor):
            return redirect(reverse('school_modules:fiches_examens') + '#' + anchor)

        if action == 'add_center':
            name = (request.POST.get('name') or '').strip().upper()
            code = (request.POST.get('code') or '').strip().upper()
            city = (request.POST.get('city') or '').strip().upper()
            if len(name) > 200 or len(code) > 50 or len(city) > 120:
                messages.error(request, 'Centre non enregistré. Raccourcissez le nom, le code ou la ville.')
            elif name:
                ExamCenter.objects.get_or_create(
                    institute=space.school,
                    name=name,
                    exam_type=exam_type,
                    defaults={'code': code, 'city': city},
                )
                messages.success(request, f"Centre de composition « {name} » ({exam_type}) enregistré.")
            return back('centres')

        if action == 'delete_center':
            selected(centers, request.POST.get('center_id')).delete()
            messages.info(request, 'Centre de composition supprimé.')
            return back('centres')

        if action == 'add_candidate':
            matricule = (request.POST.get('matricule') or '').strip().upper()
            full_name = (request.POST.get('full_name') or '').strip().upper()
            if matricule and full_name:
                serie = request.POST.get('serie_exam') or ''
                if serie not in dict(SERIE_EXAM_CHOICES):
                    raise Http404('Série inconnue.')
                saved = _save_candidate(
                    space, candidates, exam_type, matricule, {
                        'full_name': full_name,
                        'center': center_obj,
                        'center_name': center_obj.name if center_obj else (request.POST.get('center_name') or '').strip().upper(),
                        'serie_exam': serie,
                        'table_number': (request.POST.get('table_number') or '').strip().upper(),
                        'birth_date': (request.POST.get('birth_date') or '').strip(),
                        'birth_place': (request.POST.get('birth_place') or '').strip().upper(),
                        'gender': (request.POST.get('gender') or 'M').strip().upper(),
                        'nationality': (request.POST.get('nationality') or 'IVOIRIENNE').strip().upper(),
                        'lv2': (request.POST.get('lv2') or '').strip(),
                        'eps_apte': request.POST.get('eps_apte', 'on') == 'on',
                        'ac_session': space.school.current_session,
                    },
                )
                if saved:
                    messages.success(request, f"Candidat {full_name} ({matricule}) enregistré pour le {exam_type}.")
                else:
                    messages.error(request, 'Candidat non enregistré. Une valeur est trop longue.')
            return back('candidats')

        if action == 'delete_candidate':
            selected(candidates, request.POST.get('candidate_id')).delete()
            messages.info(request, 'Candidat retiré de la liste d’examen.')
            return back('candidats')

        if action == 'sync_from_enrolled':
            students_qs = space.current_students.select_related(
                'admission_student__choosen_department', 'extended_profile'
            )
            pupils = [st for st in students_qs.order_by('admission_student__name', 'pk') if _sits_exam(st, exam_type)]
            known = _this_year(space, candidates).filter(exam_type=exam_type)
            numbered = dict(known.exclude(table_number='').values_list('matricule', 'table_number'))
            taken, counter = set(numbered.values()), 0

            synced = 0
            for st in pupils:
                adm = st.admission_student
                ext = getattr(st, 'extended_profile', None)
                mat = (st.registration_number or st.temporary_id or f"CAND-{st.pk}").strip().upper()
                dept_name = (adm.choosen_department.name if adm.choosen_department else '').upper()
                serie = ''
                if exam_type == 'BAC':
                    # Une série non lisible dans le nom de la classe reste à préciser.
                    serie = _exam_serie(dept_name)
                    if not serie and request.POST.get('default_serie') in dict(SERIE_EXAM_CHOICES):
                        serie = request.POST['default_serie']
                dob_str = adm.date_of_birth.strftime('%d/%m/%Y') if getattr(adm, 'date_of_birth', None) else ''
                gender_str = 'F' if str(adm.gender).lower().startswith('f') else 'M'
                table_num = numbered.get(mat)
                while not table_num:
                    counter += 1
                    number = f"{exam_type[:3]}-{counter:04d}"
                    if number not in taken:
                        table_num = number
                        taken.add(number)
                # Les données officielles déjà importées de la DECO priment sur la synchronisation.
                keep = ['table_number', 'serie_exam'] + ([] if center_obj else ['center', 'center_name'])
                saved = _save_candidate(
                    space, candidates, exam_type, mat, keep=keep, values={
                        'student': st,
                        'full_name': (adm.name or '').upper(),
                        'center': center_obj,
                        'center_name': center_obj.name if center_obj else '',
                        'serie_exam': serie,
                        'table_number': table_num,
                        'birth_date': dob_str,
                        'birth_place': ext.lieu_naissance if ext else '',
                        'gender': gender_str,
                        'nationality': ext.nationalite if ext else 'IVOIRIENNE',
                        'lv2': ext.lv2 if ext else '',
                        'eps_apte': (ext.handicap != 'OUI') if ext else True,
                        'ac_session': st.ac_session or space.school.current_session,
                    },
                )
                synced += bool(saved)
            message = f"{synced} candidat(s) {exam_type} synchronisé(s) depuis les élèves inscrits."
            (messages.success if synced else messages.warning)(request, message)
            return back('candidats')

        if action == 'import_deco_file':
            sess = space.school.current_session
            rows = _upload_rows(request, 'deco_file')
            if rows is None:
                return back('import-deco')
            # La position des colonnes ne sert que si les en-têtes ne sont pas reconnus.
            named = 'matricule' in rows[0] or 'mat' in rows[0]
            imported = 0
            for idx, row in enumerate(rows, start=1):
                mat = (
                    row.get('matricule')
                    or row.get('mat')
                    or row.get('_col_0')
                    or ''
                ).strip().upper()
                nom = (
                    row.get('nom et prenoms')
                    or row.get('nom_prenoms')
                    or row.get('nom')
                    or row.get('_col_1')
                    or ''
                ).strip().upper()
                prenoms = (row.get('prenoms') or row.get('prenom') or '').strip().upper()
                full_name = f"{nom} {prenoms}".strip()
                if not mat or not full_name:
                    continue
                table_num = (
                    row.get('numero_table')
                    or row.get('n° table')
                    or row.get('table')
                    or (not named and row.get('_col_2'))
                    or f"{exam_type[:3]}-{idx:04d}"
                ).strip().upper()
                serie = (row.get('serie') or row.get('serie_exam') or (request.POST.get('serie_exam') or '')).strip().upper()
                center_txt = (
                    row.get('centre')
                    or row.get('libellecentre')
                    or (center_obj.name if center_obj else '')
                ).strip().upper()
                official = row.get('numero_table') or row.get('n° table') or row.get('table')
                saved = _save_candidate(
                    space, candidates, exam_type, mat, keep=() if official or not named else ('table_number',), values={
                        'full_name': full_name,
                        'center': center_obj,
                        'center_name': center_txt,
                        'serie_exam': serie,
                        'table_number': table_num,
                        'birth_date': (row.get('date_naissance') or row.get('ne_le') or (not named and row.get('_col_3')) or '').strip(),
                        'birth_place': (row.get('lieu_naissance') or row.get('lieu') or (not named and row.get('_col_4')) or '').strip().upper(),
                        'gender': (row.get('sexe') or row.get('genre') or (not named and row.get('_col_5')) or 'M').strip().upper()[:5],
                        'nationality': (row.get('nationalite') or 'IVOIRIENNE').strip().upper(),
                        'lv2': (row.get('lv2') or '').strip(),
                        'eps_apte': (row.get('eps') or 'APTE').strip().upper() != 'INAPTE',
                        'ac_session': sess,
                    },
                )
                imported += bool(saved)
            message = f"{imported} candidat(s) {exam_type} importé(s) depuis le fichier DECO."
            if imported < len(rows):
                message += f" {len(rows) - imported} ligne(s) ignorée(s) : matricule ou nom absent, ou valeur trop longue."
            (messages.success if imported else messages.error)(request, message)
            return back('candidats')

        raise Http404('Action inconnue.')

    show_all = request.GET.get('annee') == 'toutes'
    yearly = _this_year(space, candidates)
    older_count = candidates.count() - yearly.count()
    if not show_all:
        candidates = yearly
    bepc_candidates = candidates.filter(exam_type__in=('BEPC', 'TESTOR')).select_related('center')
    bac_candidates = candidates.filter(exam_type='BAC').select_related('center')

    return render(request, 'school_modules/fiches_examens_hub.html', {
        'centers': centers,
        'bepc_centers': [c for c in centers if c.exam_type in ('BEPC', 'TESTOR')],
        'bac_centers': [c for c in centers if c.exam_type == 'BAC'],
        'bepc_candidates': bepc_candidates[:150],
        'bac_candidates': bac_candidates[:150],
        'bepc_count': bepc_candidates.count(),
        'bac_count': bac_candidates.count(),
        'exam_types': [row for row in EXAM_TYPE_CHOICES if ('BEPC' if row[0] == 'TESTOR' else row[0])
                       in space.offre.fiches] or EXAM_TYPE_CHOICES,
        'series_choices': SERIE_EXAM_CHOICES,
        'show_all': show_all,
        'older_count': older_count,
    })


@login_required
def print_examen_etiquettes_view(request, exam_type):
    """
    Vue dédiée pour l'impression des étiquettes (raccourci sans doc_kind).
    Redirige vers print_examen_doc_view avec doc_kind='etiquettes'.
    """
    return print_examen_doc_view(request, 'etiquettes', exam_type)


@login_required
def print_examen_doc_view(request, doc_kind, exam_type):
    """
    Impression officielle A4 des Bordereaux d'examen ('bordereau') et
    des Étiquettes de table ('etiquettes') pour BEPC, TESTOR et BAC.
    """
    exam_upper = exam_type.upper()
    space = _management_space(request, 'fiches_examens')
    institute = space.school
    centers, exam_records = _exam_records(space)
    center_id = request.GET.get('center') or ''
    serie = (request.GET.get('serie') or '').strip().upper()

    if exam_upper not in dict(EXAM_TYPE_CHOICES):
        raise Http404('Examen inconnu.')
    qs = _this_year(space, exam_records).filter(exam_type=exam_upper).select_related('center')
    selected_center = None
    if center_id:
        selected_center = selected(centers, center_id)
        qs = qs.filter(Q(center=selected_center) | Q(center=None, center_name__iexact=selected_center.name))
    if serie:
        qs = qs.filter(serie_exam__iexact=serie)

    candidates = list(qs.order_by('table_number', 'full_name'))
    template_name = (
        'school_modules/print_examen_etiquettes.html'
        if doc_kind == 'etiquettes'
        else 'school_modules/print_examen_bordereau.html'
    )
    return render(request, template_name, {
        'doc_kind': doc_kind,
        'exam_type': exam_upper,
        'institute': institute,
        'selected_center': selected_center,
        'serie': serie,
        'candidates': candidates,
        'session_year': institute.current_session,
    })


# =====================================================================
# OUTILS MÉTIER SPÉCIFIQUES (AUTRES ACTIONS & COMPTABILITÉ)
# - Préparation locale des moyennes pour dépôt manuel auprès de la DESPS
# - Corriger une erreur image liée à une impression PDF (recherche_eleve_image_erreur.php)
# - Modifier en masse Matricules, Indices (1..20 / A..M) et LV2 (modif_recherche_lv2.php / matricule)
# - Fiche de renseignements digitalisée pré-paramétrage (aaa_resume_preparametrage.php)
# =====================================================================

def _compute_weighted_student_avg(student, coeff_map, conduct=None):
    """Moyenne du trimestre au centième, avec les règles et l'arrondi du bulletin."""
    from .family_study import _average

    dept_id = getattr(student.admission_student, 'choosen_department_id', None)
    marks = []
    count = 0
    for r in student.period_results:
        scale = getattr(r, 'scale_record', None)
        mark = scale.normalized_20 if scale else r.total_marks
        if mark is None:
            continue
        count += 1
        weight = coeff_map.get((dept_id, r.subject_id), Decimal(1))
        if weight > 0:
            marks.append((Decimal(mark), weight))
    if not marks:
        return None, 0
    if conduct is not None:
        marks.append((conduct, Decimal(1)))
    return float(_average(marks)), count


@login_required
def remontee_moyennes_desps_view(request):
    """Prépare toutes les moyennes de la sélection sans envoi à la DESPS."""
    from django_school_management.academics.models import Semester
    from .services import export_tabular_response

    exporting = request.POST.get('action') == 'export_desps'
    space = _management_space(request, 'controle_desps', exporting=exporting)
    dept_id = request.POST.get('department', request.GET.get('department', ''))
    sem_id = request.POST.get('semester', request.GET.get('semester', ''))
    departments = list(space.populated_departments(year_students(space)))
    semesters = list(Semester.objects.order_by('number'))
    if dept_id and dept_id not in {str(d.pk) for d in space.departments}:
        raise Http404("Classe indisponible dans cet établissement.")
    if sem_id and sem_id not in {str(s.pk) for s in semesters}:
        raise Http404("Période indisponible.")
    if not sem_id and semesters:
        sem_id = str(semesters[0].pk)

    from .coefficients import weights_for
    from .bulletins import conduct_scores
    coeff_map = weights_for(space.school)
    term = next((s.number for s in semesters if str(s.pk) == sem_id), None)
    conduct = conduct_scores(space, year_students(space), (term,))
    period_results = Result.objects.filter(
        semester_id=sem_id or None, subject__in=school_subjects(space.school)).select_related('scale_record')
    qs = year_students(space).select_related('extended_profile').prefetch_related(
        Prefetch('results', queryset=period_results, to_attr='period_results')
    ).order_by('admission_student__name', 'pk')
    if dept_id:
        qs = qs.filter(admission_student__choosen_department_id=dept_id)

    ready_rows = []
    blocked_rows = []
    # La taille du bloc limite la mémoire des objets Django, jamais le nombre de dossiers.
    for st in qs.iterator(chunk_size=500):
        ext = getattr(st, 'extended_profile', None)
        mat = (st.registration_number or '').strip().upper()
        avg_val, nb_notes = _compute_weighted_student_avg(st, coeff_map, conduct.get((st.pk, term)))
        dept_name = st.admission_student.choosen_department.name if st.admission_student.choosen_department else ''
        indice = ext.classe_indice if ext else ''
        row_info = {
            'matricule': mat,
            'idee': st.temporary_id or '',
            'name': st.admission_student.name,
            'classe': libelle(dept_name, indice),
            'statut': ext.statut_affecte if ext else 'Non Affecté',
            'average': avg_val,
            'nb_notes': nb_notes,
        }
        reasons = []
        if not mat:
            reasons.append('Matricule national manquant')
        if avg_val is None:
            reasons.append('Aucune note saisie sur la période')
        if reasons:
            row_info['reason'] = ' • '.join(reasons)
            blocked_rows.append(row_info)
        else:
            ready_rows.append(row_info)

    if exporting:
        headers = ['CODE_ETAB', 'MATRICULE', 'NOM_PRENOMS', 'CLASSE', 'STATUT', 'NB_DISCIPLINES', 'MOYENNE_SUR_20']
        code_etab = space.policy.official_code
        rows = [
            [code_etab, r['matricule'], r['name'], r['classe'], r['statut'], r['nb_notes'], r['average']]
            for r in ready_rows
        ]
        return export_tabular_response('moyennes_desps.xlsx', headers, rows)
    if request.POST.get('action') == 'transmit_desps':
        messages.info(
            request,
            f"Contrôle local terminé. {len(ready_rows)} dossier(s) exportable(s), "
            f"{len(blocked_rows)} à compléter. Aucun envoi à la DESPS.",
        )

    return render(request, 'school_modules/remontee_desps.html', {
        'can_export': 'exports_excel' not in space.denied and (
            not space.permissions or (space.permissions.can_export and space.permissions.can_edit)
        ),
        'departments': departments,
        'semesters': semesters,
        'selected_dept': str(dept_id),
        'selected_sem': str(sem_id),
        'ready_rows': ready_rows,
        'blocked_rows': blocked_rows,
    })


@login_required
def diagnostic_images_pdf_view(request):
    """
    Détecte et répare les photos élèves / logos corrompus, absents du disque,
    en mode CMYK ou surdimensionnés qui bloquent l'impression PDF (recherche_eleve_image_erreur.php).
    """
    from django.core.files.base import ContentFile

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'clear_photo':
            st = get_object_or_404(workspace(request).students.select_related('admission_student'), pk=request.POST.get('student_id'))
            st.admission_student.photo = None
            st.admission_student.save(update_fields=['photo'])
            messages.info(request, f"Photo erronée réinitialisée pour {st.admission_student.name}.")
            return redirect('school_modules:diagnostic_images_pdf')

        if action == 'repair_photo':
            st = get_object_or_404(workspace(request).students.select_related('admission_student'), pk=request.POST.get('student_id'))
            photo_field = st.admission_student.photo
            if photo_field:
                try:
                    from PIL import Image

                    photo_field.open('rb')
                    img = Image.open(photo_field)
                    img = img.convert('RGB')
                    img.thumbnail((400, 400))
                    buf = io.BytesIO()
                    img.save(buf, format='JPEG', quality=88)
                    clean_name = f"repaired_student_{st.pk}.jpg"
                    st.admission_student.photo.save(clean_name, ContentFile(buf.getvalue()), save=True)
                    messages.success(request, f"Photo convertie en RGB JPEG standard (compatible PDF) pour {st.admission_student.name}.")
                except Exception:
                    st.admission_student.photo = None
                    st.admission_student.save(update_fields=['photo'])
                    messages.warning(request, f"Fichier irrécupérable réinitialisé pour {st.admission_student.name}. Veuillez importer une nouvelle photo.")
            return redirect('school_modules:diagnostic_images_pdf')

    anomalies = []
    valid_photos = 0
    no_photo_count = 0

    for st in workspace(request).students.select_related('admission_student__choosen_department').all()[:300]:
        photo = st.admission_student.photo
        if not photo or not photo.name:
            no_photo_count += 1
            continue
        try:
            from PIL import Image

            if not photo.storage.exists(photo.name):
                anomalies.append({
                    'student': st,
                    'issue': 'Fichier introuvable sur le disque',
                    'can_repair': False,
                })
                continue
            with photo.storage.open(photo.name, 'rb') as f:
                raw = f.read()
            img = Image.open(io.BytesIO(raw))
            img.verify()
            img2 = Image.open(io.BytesIO(raw))
            issues = []
            if img2.mode not in ('RGB', 'L'):
                issues.append(f"Mode couleur {img2.mode} incompatible PDF (convertir en RGB)")
            if img2.width > 1600 or img2.height > 1600 or len(raw) > 2 * 1024 * 1024:
                issues.append(f"Image trop lourde ({img2.width}x{img2.height}px)")
            if issues:
                anomalies.append({
                    'student': st,
                    'issue': ' • '.join(issues),
                    'can_repair': True,
                })
            else:
                valid_photos += 1
        except Exception as exc:
            anomalies.append({
                'student': st,
                'issue': f"Image corrompue / illisible ({type(exc).__name__})",
                'can_repair': False,
            })

    return render(request, 'school_modules/diagnostic_images_pdf.html', {
        'anomalies': anomalies,
        'valid_photos': valid_photos,
        'no_photo_count': no_photo_count,
    })


def _save_profile_row(space, student, data):
    """Une ligne de la grille. Un champ absent garde sa valeur ; le dossier annuel suit le statut."""
    from .models import StudentExtendedProfile
    from .views_stats_inscription import _update_enrollment

    key = student.pk
    matricule = data.get(f'mat_{key}', student.registration_number or '').strip().upper()
    if not matricule and student.registration_number:
        student.registration_number = None
        student.save(update_fields=['registration_number'])
    profile, _ = StudentExtendedProfile.objects.get_or_create(student=student)
    language, status = data.get(f'lv2_{key}', profile.lv2).strip(), data.get(f'stat_{key}', '').strip()
    changes = {
        'matricule': matricule if matricule != (student.registration_number or '') else '',
        'lv2': (language or 'aucune') if language != profile.lv2 else '',
        'statut_affecte': status if status != profile.statut_affecte else ''}
    if any(changes.values()):
        _update_enrollment(changes, student, space)
    return 1


@login_required
def edition_rapide_lv2_matricules_view(request):
    """
    Édition groupée rapide des matricules, LV2 et statuts Affecté/Non Affecté. La classe se change par
    « Modifier une inscription », qui contrôle les places et ouvre la classe si besoin.
    (modif_recherche_matricule.php + modif_recherche_lv2.php).
    """
    space = workspace(request)
    if request.method == 'POST' and request.POST.get('action') == 'save_bulk_profiles':
        updated = 0
        ids = [key for key in request.POST.getlist('student_ids') if key.isdecimal() and len(key) < 19]
        for student in space.current_students.filter(pk__in=ids).order_by('admission_student__name', 'pk'):
            try:
                with transaction.atomic():
                    updated += _save_profile_row(space, student, request.POST)
            except ValidationError as error:
                messages.error(request, f'{student.admission_student.name} : {error.messages[0]}')
            except IntegrityError:
                messages.error(request, f'{student.admission_student.name} : ce matricule est déjà attribué.')
        if updated:
            messages.success(request, f"{updated} fiche(s) élève(s) mise(s) à jour (matricules, LV2 et statuts).")
        return redirect(request.get_full_path())

    dept_id = request.GET.get('department') or ''
    indice = request.GET.get('indice') or ''
    filter_mode = request.GET.get('mode') or 'tous'  # tous, sans_matricule, sans_lv2
    q = (request.GET.get('q') or '').strip()

    qs = workspace(request).current_students.select_related(
        'admission_student__choosen_department', 'extended_profile'
    ).order_by('admission_student__name')
    classes = classes_de(qs)
    qs = filtrer(qs, dept_id, indice)
    if filter_mode == 'sans_matricule':
        qs = qs.filter(Q(registration_number__isnull=True) | Q(registration_number=''))
    elif filter_mode == 'sans_lv2':
        qs = qs.filter(Q(extended_profile__isnull=True) | Q(extended_profile__lv2=''))
    if q:
        qs = qs.filter(
            Q(admission_student__name__icontains=q)
            | Q(registration_number__icontains=q)
            | Q(temporary_id__icontains=q)
        )

    students = list(qs[:100])
    for st in students:
        st.classe = libelle_eleve(st)
    return render(request, 'school_modules/edition_rapide_lv2_matricules.html', {
        'students': students,
        'classes': classes,
        'lv2_choices': ['', 'Espagnol', 'Allemand', 'Anglais', 'Latin'],
        'selected_dept': choix_retenu(classes, dept_id, indice),
        'filter_mode': filter_mode,
        'query': q,
    })


@login_required
def fiche_preparametrage_view(request):
    """
    Fiche de renseignements digitalisée & Synthèse de pré-paramétrage établissement / caisse
    (aaa_resume_preparametrage.php).
    """
    from .models import (
        ClassCapacity,
        FeeConfig,
        GradeDeadline,
        SchoolAccessCode,
        SchoolModuleSettings,
    )

    from .coefficients import count_levels
    from .views_finance import school_reminders
    institute = workspace(request).school
    access_code = SchoolAccessCode.objects.filter(institute=institute).first() if institute else None
    return render(request, 'school_modules/fiche_preparametrage.html', {
        'institute': institute,
        'access_code': access_code,
        'module_settings': SchoolModuleSettings.for_school(institute),
        'fee_configs': FeeConfig.objects.filter(department__institute=institute).select_related('department'),
        'capacities': ClassCapacity.objects.filter(department__institute=institute).select_related('department', 'ac_session'),
        'deadlines': sorted(GradeDeadline.calendar(institute).values(), key=lambda row: row.trimestre),
        'professeurs_principaux': current_principals(institute).select_related('department', 'teacher'),
        'reminders': school_reminders(institute),
        'total_students': workspace(request).current_students.count(),
        'total_teachers': workspace(request).teachers.count(),
        'total_coeffs': count_levels(institute),
    })

