import re
import unicodedata
from datetime import date

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.contrib.auth.password_validation import validate_password
from django.db import transaction

from django_school_management.accounts.models import User

FONCTIONS = [
    ('caissiere', 'CAISSIERE'),
    ('comptable', 'COMPTABLE'),
    ('directeur_etudes', 'DIRECTEUR DES ETUDES'),
    ('directeur_general', 'DIRECTEUR GENERAL'),
    ('econome', 'ECONOME'),
    ('educateur', 'EDUCATEUR'),
    ('fondateur', 'FONDATEUR'),
    ('informaticien', 'INFORMATICIEN'),
    ('professeur', 'PROFESSEUR'),
    ('secretaire', 'SECRETAIRE'),
]

FONCTION_TO_ROLE = {
    'caissiere': 'caissiere',
    'comptable': 'comptable',
    'directeur_etudes': 'directeur_etudes',
    'directeur_general': 'directeur_general',
    'econome': 'econome',
    'educateur': 'educateur',
    'fondateur': 'fondateur',
    'informaticien': 'informaticien',
    'professeur': 'teacher',
    'secretaire': 'secretaire',
}

FONCTIONS_PRIVILEGIEES = {'directeur_general', 'fondateur'}

MATIERES = [
    'Allemand', 'Anglais', 'Arts Plastiques', 'Composition Française',
    'Conduite', 'EDHC', 'Education Musicale', 'Entrepreneuriat', 'EPS',
    'Espagnol', 'Expression Orale', 'Français', 'Histoire Géographie',
    'Informatique', 'Mathématiques', 'NEANT', 'Orthographe/Grammaire',
    'Philosophie', 'Physique Chimie', 'SVT',
]

NATIONALITES = [
    'IVOIRIENNE', 'AUTRE', 'BENINOISE', 'BURKINABE', 'FRANCAISE',
    'GHANEENNE', 'GUINEENNE', 'LIBANAISE', 'LIBERIENNE', 'MALIENNE',
    'MAURITANIENNE', 'NIGERIANE', 'NIGERIENNE', 'SENEGALAISE', 'TOGOLAISE',
]

QUARTIERS = [
    'ABOBO BELLEVILLE', 'ABOBO BIABOU', 'AHOUE', 'ATTIEKOI',
    'AUTRE LOCALITE DE ANYAMA', "AUTRE QUARTIER D'ABOBO", 'BROFODOUME',
]

SEXE_MAP = {
    'm': 'M', 'masculin': 'M', '1': 'M',
    'f': 'F', 'feminin': 'F', '2': 'F',
}

CIVILITE_MAP = {
    'monsieur': 'monsieur', 'm': 'monsieur', 'mr': 'monsieur',
    'madame': 'madame', 'mme': 'madame',
    'mademoiselle': 'mademoiselle', 'mlle': 'mademoiselle',
}


def _sans_accents(valeur):
    texte = unicodedata.normalize('NFKD', str(valeur or ''))
    return ''.join(c for c in texte if not unicodedata.combining(c))


def _slug(valeur):
    texte = _sans_accents(valeur).strip().lower()
    texte = re.sub(r'[^a-z0-9]+', '_', texte).strip('_')
    return texte


def _get(data, *cles):
    for cle in cles:
        valeur = data.get(cle)
        if valeur is not None and str(valeur).strip() != '':
            return str(valeur).strip()
    return ''


def _digits(valeur):
    return re.sub(r'\D', '', str(valeur or ''))


def _actor_is_admin(actor):
    return bool(
        actor and actor.is_authenticated and (
            actor.is_superuser
            or (actor.approval_status == 'a' and actor.requested_role == 'admin')
        )
    )


def _actor_is_officer(actor):
    return bool(
        actor and actor.is_authenticated
        and actor.approval_status == 'a'
        and actor.requested_role == 'academic_officer'
    )


def _parse_date_naissance(data, erreurs):
    valeur = data.get('date_naissance')
    if valeur is not None and str(valeur).strip() != '':
        if isinstance(valeur, date):
            naissance = valeur
        else:
            try:
                naissance = date.fromisoformat(str(valeur).strip())
            except ValueError:
                erreurs.setdefault('date_naissance', []).append(
                    'Date de naissance invalide.'
                )
                return None
    else:
        jour = _get(data, 'jour')
        mois = _get(data, 'mois')
        annee = _get(data, 'annee')
        if not (jour and mois and annee):
            erreurs.setdefault('date_naissance', []).append(
                'La date de naissance est obligatoire.'
            )
            return None
        try:
            naissance = date(int(annee), int(mois), int(jour))
        except (ValueError, TypeError):
            erreurs.setdefault('date_naissance', []).append(
                'Date de naissance invalide.'
            )
            return None
    if naissance > date.today():
        erreurs.setdefault('date_naissance', []).append(
            'La date de naissance ne peut pas être dans le futur.'
        )
        return None
    return naissance


def create_staff_account(actor, data, institute=None):
    # actor=None : inscription publique depuis l'espace école (page
    # d'inscription). Aucun privilège : le compte reste en attente
    # d'approbation et les fonctions privilégiées sont refusées.
    est_admin = _actor_is_admin(actor)
    if actor is not None:
        if not getattr(actor, 'is_authenticated', False):
            raise PermissionError('Connexion requise pour créer un compte.')
        if not est_admin and not _actor_is_officer(actor):
            raise PermissionError(
                'Seul un administrateur ou un responsable académique '
                'peut créer un compte personnel.'
            )

    erreurs = {}

    def erreur(champ, message):
        erreurs.setdefault(champ, []).append(message)

    fonction_label = _get(data, 'fonction')
    fonction = _slug(fonction_label)
    if fonction not in FONCTION_TO_ROLE:
        erreur('fonction', 'La fonction est obligatoire et invalide.')
        fonction = ''
    elif fonction in FONCTIONS_PRIVILEGIEES and not est_admin:
        erreur(
            'fonction',
            'Seul un administrateur peut créer un compte '
            'Directeur général ou Fondateur.'
        )

    nom = _get(data, 'nom', 'last_name').upper()
    if not nom:
        erreur('nom', 'Le nom est obligatoire.')
    elif len(nom) > 50:
        erreur('nom', 'Le nom ne peut pas dépasser 50 caractères.')

    prenoms = _get(data, 'prenoms', 'first_name').upper()
    if not prenoms:
        erreur('prenoms', 'Les prénoms sont obligatoires.')
    elif len(prenoms) > 150:
        erreur('prenoms', 'Les prénoms ne peuvent pas dépasser 150 caractères.')

    date_naissance = _parse_date_naissance(data, erreurs)

    lieu_naissance = _get(data, 'lieu_naissance')
    if not lieu_naissance:
        erreur('lieu_naissance', 'Le lieu de naissance est obligatoire.')
    elif len(lieu_naissance) > 50:
        erreur('lieu_naissance', 'Le lieu de naissance est trop long.')

    sexe = SEXE_MAP.get(_slug(_get(data, 'sexe')))
    if not sexe:
        erreur('sexe', 'Le sexe est obligatoire (Masculin ou Féminin).')

    civilite = CIVILITE_MAP.get(_slug(_get(data, 'civilite')))
    if not civilite:
        erreur('civilite', 'La civilité est obligatoire.')

    nationalite = _get(data, 'nationalite').upper()

    matiere_brute = _get(data, 'matiere')
    matiere = ''
    if not matiere_brute:
        erreur('matiere', 'La matière est obligatoire.')
    else:
        correspondance = {
            _sans_accents(m).upper(): m for m in MATIERES
        }
        matiere = correspondance.get(_sans_accents(matiere_brute).upper(), '')
        if not matiere:
            erreur('matiere', 'Matière invalide.')
        elif matiere == 'NEANT':
            if fonction == 'professeur':
                erreur(
                    'matiere',
                    'La matière est obligatoire pour un professeur.'
                )
            matiere = ''

    fonctionnaire = _get(data, 'fonctionnaire').upper()
    if fonctionnaire and fonctionnaire not in (
        'FONCTIONNAIRE', 'NON FONCTIONNAIRE',
    ):
        erreur('fonctionnaire', 'Valeur invalide.')
        fonctionnaire = ''

    type_personnel = _get(data, 'type_personnel').upper()
    if type_personnel and type_personnel not in ('PERMANENT', 'VACATAIRE'):
        erreur('type_personnel', 'Valeur invalide.')
        type_personnel = ''

    telephone = _digits(_get(data, 'telephone', 'telephone_whatsapp'))
    telephone_confirmation = _digits(
        _get(data, 'telephone_confirmation', 'telephone1a')
    )
    if not telephone:
        erreur('telephone', 'Le numéro WhatsApp est obligatoire.')
    elif not (8 <= len(telephone) <= 15):
        erreur('telephone', 'Le numéro WhatsApp est invalide.')
    if telephone and telephone_confirmation != telephone:
        erreur(
            'telephone_confirmation',
            'La confirmation du numéro WhatsApp ne correspond pas.'
        )

    email = _get(data, 'email').lower()
    email_confirmation = _get(
        data, 'email_confirmation', 'email1a'
    ).lower()
    if not email:
        erreur('email', "L'e-mail personnel est obligatoire.")
    else:
        try:
            validate_email(email)
        except ValidationError:
            erreur('email', "Adresse e-mail invalide.")
    if email and email_confirmation != email:
        erreur(
            'email_confirmation',
            "La confirmation de l'e-mail ne correspond pas."
        )

    login = _get(data, 'login', 'username')
    if not login:
        erreur('login', 'Le login est obligatoire.')
    elif not re.fullmatch(r'[A-Za-z0-9@.+\-_]{1,50}', login):
        erreur('login', 'Login invalide (50 caractères max).')

    mot_de_passe = _get(data, 'password', 'mp')
    mot_de_passe_confirmation = _get(
        data, 'password_confirmation', 'mp2'
    )
    if not mot_de_passe:
        erreur('password', 'Le mot de passe est obligatoire.')
    elif mot_de_passe_confirmation != mot_de_passe:
        erreur(
            'password_confirmation',
            'La confirmation du mot de passe ne correspond pas.'
        )

    matricule = _get(data, 'matricule', 'employee_or_student_id')
    if len(matricule) > 50:
        erreur('matricule', 'Le matricule est trop long.')

    quartier = _get(data, 'quartier')
    if not quartier:
        erreur('quartier', 'Le quartier est obligatoire.')

    if login and User.objects.filter(username__iexact=login).exists():
        erreur('login', 'Ce login est déjà utilisé.')
    if email and User.objects.filter(email__iexact=email).exists():
        erreur('email', 'Cet e-mail est déjà utilisé.')
    if matricule and User.objects.filter(
        employee_or_student_id__iexact=matricule
    ).exclude(employee_or_student_id__isnull=True).exclude(
        employee_or_student_id=''
    ).exists():
        erreur('matricule', 'Ce matricule est déjà utilisé.')

    candidat = User(username=login, email=email)
    if mot_de_passe:
        try:
            validate_password(mot_de_passe, user=candidat)
        except ValidationError as exc:
            for message in exc.messages:
                erreur('password', message)

    if erreurs:
        raise ValidationError(erreurs)

    with transaction.atomic():
        utilisateur = User.objects.create_user(
            username=login,
            email=email,
            password=mot_de_passe,
        )
        utilisateur.first_name = prenoms
        utilisateur.last_name = nom
        utilisateur.requested_role = FONCTION_TO_ROLE[fonction]
        utilisateur.approval_status = 'a' if est_admin else 'p'
        utilisateur.employee_or_student_id = matricule or None
        utilisateur.date_naissance = date_naissance
        utilisateur.lieu_naissance = lieu_naissance
        utilisateur.sexe = sexe
        utilisateur.civilite = civilite
        utilisateur.nationalite = nationalite
        utilisateur.matiere = matiere
        utilisateur.fonctionnaire = fonctionnaire
        utilisateur.type_personnel = type_personnel
        utilisateur.telephone_whatsapp = telephone
        utilisateur.quartier = quartier
        utilisateur.institute = institute or getattr(actor, 'institute', None)
        utilisateur.is_superuser = False
        utilisateur.is_staff = False
        utilisateur.save()
    return utilisateur
