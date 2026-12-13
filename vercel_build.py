"""Build a clean SQLite demo only when no external database is configured."""
import os
from pathlib import Path


def main():
    if os.environ.get("DATABASE_URL") or os.environ.get("DB_HOST"):
        return

    os.environ.update(VERCEL="1", BUILD_DEMO="1", DJANGO_SETTINGS_MODULE="config.settings")
    import django
    from django.core.management import call_command

    django.setup()
    demo = Path(__file__).resolve().parent / "config" / "demo.sqlite3"
    if demo.exists():
        raise RuntimeError("La base de démonstration doit être générée dans un dossier propre.")
    call_command("migrate", interactive=False, verbosity=0)
    password = os.environ.get("ECOLE_DEMO_PASSWORD")
    if not password:
        return

    from django.contrib.auth import get_user_model
    from django.db import transaction
    from rolepermissions.roles import assign_role
    from django_school_management.institute.models import InstituteProfile
    from django_school_management.school_modules.models import SchoolAccessCode, UserSchoolMembership

    with transaction.atomic():
        school = InstituteProfile.objects.create(
            name="École Horizon · Démonstration", school_code="4726", country="CI",
            active=True, onboarding_completed=True,
        )
        SchoolAccessCode.objects.create(
            institute=school, access_code=school.school_code, status=SchoolAccessCode.STATUS_ACTIVE,
        )
        user = get_user_model().objects.create_user(
            username="direction", email="direction@example.com", password=password,
            first_name="Direction", last_name="École Horizon", institute=school,
            requested_role="admin", approval_status="a", is_active=True,
        )
        assign_role(user, "admin")
        UserSchoolMembership.objects.create(user=user, institute=school, role="admin", is_active=True)


if __name__ == "__main__":
    main()
