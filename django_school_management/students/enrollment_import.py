import openpyxl
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect

from .models import Enrollment
from django_school_management.academics.models import AcademicSession, Department
from .enrollment_views import _get_user_institute

LEVEL_TO_CODE = {
    'Petite Section': 'PS',
    'Moyenne Section': 'MS',
    'Grande Section': 'GS',
    'CP': 'CP',
    'CE1': 'CE1',
    'CE2': 'CE2',
    'CM1': 'CM1',
    'CM2': 'CM2',
    '6ème': '6eme',
    '5ème': '5eme',
    '4ème': '4eme',
    '3ème': '3eme',
    '2nde': '2nde',
    '1ère': '1ere',
    'Terminale': 'Tle',
}
STATUS_TO_CODE = {
    'Brouillon': 'draft',
    'Soumis': 'submitted',
    'En cours de validation': 'under_review',
    'Approuvé': 'approved',
    'Rejeté': 'rejected',
    'Terminé': 'completed',
}


@login_required
def import_enrollment_excel(request):
    """Importe des dossiers d'inscription depuis un fichier .xlsx (format d'export)."""
    if request.method != 'POST' or not request.FILES.get('file'):
        return redirect('students:enrollment_list')

    uploaded = request.FILES['file']
    if uploaded.size > 10 * 1024 * 1024:
        messages.error(request, 'Fichier trop volumineux (max 10 Mo).')
        return redirect('students:enrollment_list')

    institute = _get_user_institute(request.user)
    if not institute:
        messages.error(request, "Aucun établissement configuré.")
        return redirect('students:enrollment_list')

    try:
        workbook = openpyxl.load_workbook(uploaded, read_only=True, data_only=True)
        sheet = workbook.worksheets[0]
        rows = list(sheet.iter_rows(values_only=True))
    except Exception:
        messages.error(request, 'Fichier Excel invalide ou non lisible.')
        return redirect('students:enrollment_list')

    if not rows:
        messages.error(request, 'Fichier vide (aucune ligne de données).')
        return redirect('students:enrollment_list')

    header = [str(h).strip() if h is not None else '' for h in rows[0]]
    required_cols = ['Matricule', 'Nom', 'Type', 'Statut', 'Niveau',
                     'Département', 'Année académique']
    missing = [c for c in required_cols if c not in header]
    if missing:
        messages.error(
            request,
            f'Colonnes requises manquantes : {", ".join(missing)}')
        return redirect('students:enrollment_list')

    idx = {name: i for i, name in enumerate(header)}

    errors = []
    created = 0
    for row in rows[1:]:
        if row is None or all(v is None for v in row):
            continue

        def col(name):
            i = idx.get(name)
            return row[i] if i is not None and i < len(row) else None

        matricule = col('Matricule')
        nom = col('Nom')
        statut_display = col('Statut')
        niveau_display = col('Niveau')
        departement_name = col('Département')
        annee_str = col('Année académique')

        if not (matricule and nom and niveau_display and departement_name and annee_str):
            errors.append(f'Colonnes manquantes pour la ligne (Matricule={matricule}).')
            continue

        # Résoudre le niveau
        level_code = LEVEL_TO_CODE.get(niveau_display)
        if level_code is None:
            errors.append(f'Niveau inconnu "{niveau_display}" pour la ligne {matricule}.')
            continue
        # Résoudre le statut
        status_code = STATUS_TO_CODE.get(statut_display, 'draft')
        # Résoudre l'année académique
        try:
            annee = int(annee_str)
        except (TypeError, ValueError):
            errors.append(f'Année académique invalide "{annee_str}" pour {matricule}.')
            continue
        # Résoudre la session et le département
        session = AcademicSession.objects.filter(year=annee).first()
        if session is None:
            errors.append(f'Année académique {annee} introuvable pour {matricule}.')
            continue
        dept = Department.objects.filter(name=departement_name).first()
        if dept is None:
            errors.append(f'Département "{departement_name}" introuvable pour {matricule}.')
            continue
        # Créer le dossier
        try:
            Enrollment.objects.create(
                institute=institute,
                academic_session=session,
                department=dept,
                level=level_code,
                status=status_code,
                matricule=matricule,
                full_name=nom,
            )
            created += 1
            messages.success(
                request,
                f'Dossier importé : {matricule} ({nom} - {level_code}).'
            )
        except Exception as exc:
            errors.append(f'{matricule} : {exc}')

    if errors:
        messages.warning(
            request,
            f'{len(errors)} ligne(s) ignorée(s) : ' + '; '.join(errors[:5]))

    return redirect('students:enrollment_list')
