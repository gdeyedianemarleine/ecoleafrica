"""
Commande de gestion Django idempotente pour initialiser les référentiels officiels
ÉCOLE PRO AFRICA (Côte d'Ivoire / MENETFP) SANS créer de données fictives d'élèves ou de comptes :
- 19 disciplines officielles (`Subject`)
- 10 fonctions officielles (`Designation`)
- 10 niveaux officiels (`Department`) : 6ème à Tle D
- Rôles / Groupes Django officiels
- Coefficients officiels par niveau (`SubjectCoefficient`)
- Synchronisation d'un `SchoolAccessCode` (code 4 chiffres + UUID) pour chaque `InstituteProfile` existant.
"""

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand

from django_school_management.academics.models import Department, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.school_modules.models import SchoolAccessCode, SubjectCoefficient
from django_school_management.teachers.models import Designation

OFFICIAL_DISCIPLINES = [
    (101, "Français"),
    (102, "Composition Française"),
    (103, "Orthographe/Grammaire"),
    (104, "Expression Orale"),
    (105, "Mathématiques"),
    (106, "Physique-Chimie"),
    (107, "SVT"),
    (108, "Histoire-Géographie"),
    (109, "Anglais"),
    (110, "Allemand"),
    (111, "Espagnol"),
    (112, "Philosophie"),
    (113, "EDHC"),
    (114, "EPS"),
    (115, "Arts Plastiques"),
    (116, "Éducation Musicale"),
    (117, "Informatique"),
    (118, "Entrepreneuriat"),
    (119, "Conduite"),
]

OFFICIAL_DESIGNATIONS = [
    "Chef d'Établissement",
    "Directeur des Études",
    "Censeur",
    "Économe",
    "Éducateur",
    "Informaticien",
    "Professeur",
    "Secrétaire",
    "Comptable",
    "Surveillant Général",
]

OFFICIAL_ROLES = [
    "Super-Administrateur",
    "Chef d'Établissement",
    "Directeur des Études",
    "Censeur",
    "Économe / Comptable",
    "Éducateur",
    "Enseignant / Professeur",
    "Secrétaire",
    "Parent",
    "Élève",
]

OFFICIAL_LEVELS = [
    ("6ème", "6E", 601),
    ("5ème", "5E", 501),
    ("4ème", "4E", 401),
    ("3ème", "3E", 301),
    ("2nde A", "2A", 201),
    ("2nde C", "2C", 202),
    ("1ère A", "1A", 101),
    ("1ère C", "1C", 103),
    ("1ère D", "1D", 102),
    ("Tle A", "TA", 901),
    ("Tle C", "TC", 903),
    ("Tle D", "TD", 902),
]

# Coefficients officiels MENETFP (Côte d'Ivoire) par niveau et discipline
COEFFICIENTS_BY_LEVEL = {
    "6ème": {
        "Français": 3, "Composition Française": 2, "Orthographe/Grammaire": 2,
        "Mathématiques": 3, "Physique-Chimie": 2, "SVT": 2,
        "Histoire-Géographie": 2, "Anglais": 2, "EDHC": 1, "EPS": 1,
        "Arts Plastiques": 1, "Éducation Musicale": 1, "Informatique": 1, "Conduite": 1,
    },
    "5ème": {
        "Français": 3, "Composition Française": 2, "Orthographe/Grammaire": 2,
        "Mathématiques": 3, "Physique-Chimie": 2, "SVT": 2,
        "Histoire-Géographie": 2, "Anglais": 2, "EDHC": 1, "EPS": 1,
        "Arts Plastiques": 1, "Éducation Musicale": 1, "Informatique": 1, "Conduite": 1,
    },
    "4ème": {
        "Français": 3, "Composition Française": 2, "Orthographe/Grammaire": 2,
        "Mathématiques": 3, "Physique-Chimie": 2, "SVT": 2,
        "Histoire-Géographie": 2, "Anglais": 2, "Allemand": 2, "Espagnol": 2,
        "EDHC": 1, "EPS": 1, "Arts Plastiques": 1, "Éducation Musicale": 1,
        "Informatique": 1, "Entrepreneuriat": 1, "Conduite": 1,
    },
    "3ème": {
        "Français": 3, "Composition Française": 2, "Orthographe/Grammaire": 2,
        "Mathématiques": 3, "Physique-Chimie": 2, "SVT": 2,
        "Histoire-Géographie": 2, "Anglais": 2, "Allemand": 2, "Espagnol": 2,
        "EDHC": 1, "EPS": 1, "Arts Plastiques": 1, "Éducation Musicale": 1,
        "Informatique": 1, "Entrepreneuriat": 1, "Conduite": 1,
    },
    "2nde A": {
        "Français": 4, "Histoire-Géographie": 3, "Anglais": 3, "Allemand": 3, "Espagnol": 3,
        "Philosophie": 2, "Mathématiques": 2, "SVT": 1, "Physique-Chimie": 1,
        "EPS": 1, "Informatique": 1, "Conduite": 1,
    },
    "2nde C": {
        "Mathématiques": 5, "Physique-Chimie": 4, "SVT": 2, "Français": 3,
        "Histoire-Géographie": 2, "Anglais": 2, "Allemand": 2, "Espagnol": 2,
        "Philosophie": 2, "EPS": 1, "Informatique": 2, "Conduite": 1,
    },
    "1ère A": {
        "Français": 4, "Philosophie": 4, "Histoire-Géographie": 3,
        "Anglais": 4, "Allemand": 3, "Espagnol": 3, "Mathématiques": 2,
        "SVT": 1, "EPS": 1, "Informatique": 1, "Conduite": 1,
    },
    "1ère C": {
        "Mathématiques": 5, "Physique-Chimie": 5, "SVT": 2, "Français": 3,
        "Histoire-Géographie": 2, "Anglais": 2, "Philosophie": 2,
        "EPS": 1, "Informatique": 2, "Conduite": 1,
    },
    "1ère D": {
        "Mathématiques": 4, "Physique-Chimie": 4, "SVT": 4, "Français": 3,
        "Histoire-Géographie": 2, "Anglais": 2, "Philosophie": 2,
        "EPS": 1, "Informatique": 1, "Conduite": 1,
    },
    "Tle A": {
        "Français": 4, "Philosophie": 5, "Histoire-Géographie": 3,
        "Anglais": 4, "Allemand": 3, "Espagnol": 3, "Mathématiques": 2,
        "EPS": 1, "Informatique": 1, "Conduite": 1,
    },
    "Tle C": {
        "Mathématiques": 5, "Physique-Chimie": 5, "SVT": 2, "Français": 3,
        "Histoire-Géographie": 2, "Anglais": 2, "Philosophie": 2,
        "EPS": 1, "Informatique": 2, "Conduite": 1,
    },
    "Tle D": {
        "Mathématiques": 4, "Physique-Chimie": 4, "SVT": 4, "Français": 3,
        "Histoire-Géographie": 2, "Anglais": 2, "Philosophie": 2,
        "EPS": 1, "Informatique": 1, "Conduite": 1,
    },
}


class Command(BaseCommand):
    help = "Initialise les référentiels officiels (19 disciplines, fonctions, rôles, niveaux, coefficients et codes d'accès)."

    def handle(self, *args, **options):
        # 1. Disciplines
        subjects_map = {}
        subj_created = 0
        for code, name in OFFICIAL_DISCIPLINES:
            obj = Subject.objects.filter(name__iexact=name).first()
            if obj is None:
                # Éviter collision de subject_code si déjà utilisé
                while Subject.objects.filter(subject_code=code).exists():
                    code += 100
                obj = Subject.objects.create(
                    name=name,
                    subject_code=code,
                    theory_marks=20,
                    practical_marks=0,
                )
                subj_created += 1
            subjects_map[name] = obj

        # 2. Fonctions (Designation)
        desig_created = 0
        for title in OFFICIAL_DESIGNATIONS:
            _, created = Designation.objects.get_or_create(title=title)
            if created:
                desig_created += 1

        # 3. Rôles / Groupes
        groups_created = 0
        for role_name in OFFICIAL_ROLES:
            _, created = Group.objects.get_or_create(name=role_name)
            if created:
                groups_created += 1

        # 4. Niveaux (Department)
        levels_map = {}
        dept_created = 0
        for name, short_name, code in OFFICIAL_LEVELS:
            obj = Department.objects.filter(name__iexact=name).first()
            if obj is None:
                obj = Department.objects.create(
                    name=name,
                    short_name=short_name,
                    code=code,
                )
                dept_created += 1
            levels_map[name] = obj

        # 5. Coefficients par niveau
        coeff_created = 0
        for level_name, mapping in COEFFICIENTS_BY_LEVEL.items():
            dept = levels_map.get(level_name)
            if not dept:
                continue
            for subj_name, coeff in mapping.items():
                subj = subjects_map.get(subj_name)
                if not subj:
                    continue
                _, created = SubjectCoefficient.objects.get_or_create(
                    department=dept,
                    subject=subj,
                    defaults={"coefficient": coeff},
                )
                if created:
                    coeff_created += 1

        # 6. Synchroniser un SchoolAccessCode pour chaque établissement existant
        codes_created = 0
        for inst in InstituteProfile.objects.all():
            if not SchoolAccessCode.objects.filter(institute=inst).exists():
                code = (inst.school_code or "").strip() or SchoolAccessCode.generate_unique_code()
                if SchoolAccessCode.objects.filter(access_code__iexact=code).exists():
                    code = SchoolAccessCode.generate_unique_code()
                SchoolAccessCode.objects.create(
                    institute=inst,
                    access_code=code,
                    status=SchoolAccessCode.STATUS_ACTIVE if inst.active else SchoolAccessCode.STATUS_SUSPENDED,
                )
                if not inst.school_code:
                    inst.school_code = code
                    inst.save(update_fields=["school_code"])
                codes_created += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Référentiel ÉCOLE PRO AFRICA synchronisé : "
                f"+{subj_created} disciplines, +{desig_created} fonctions, "
                f"+{groups_created} rôles, +{dept_created} niveaux, "
                f"+{coeff_created} coefficients, +{codes_created} codes d'accès."
            )
        )
