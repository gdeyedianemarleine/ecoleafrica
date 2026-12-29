"""
Vues, services et API pour l'authentification des écoles en 2 étapes par code unique
(ECOLE PRO AFRICA — Multi-Établissements).

- Étape 1 : Validation du code unique d'établissement (4 chiffres conservant les zéros
  initiaux ou code alternatif long) avec limitation de débit anti brute-force.
- Endpoint JSON `/account/api/verify-school-code/` (GET/POST).
- Étape 2 : Authentification personnalisée, contrôle d'appartenance (UserSchoolMembership
  ou User.institute), changement d'établissement sécurisé, activation sur invitation,
  révocation des sessions lors de la suspension/révocation d'un établissement.
"""

import json
import re

from django.conf import settings
from django.contrib import messages
from urllib.parse import urlencode
from django.contrib.auth import authenticate, get_user_model, login
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from django_school_management.institute.models import InstituteProfile

SESSION_SCHOOL_CODE_KEY = "selected_school_code"
SESSION_SCHOOL_ID_KEY = "selected_school_id"
SESSION_SCHOOL_UUID_KEY = "selected_school_uuid"
SESSION_SCHOOL_NAME_KEY = "selected_school_name"
SESSION_SCHOOL_MOTTO_KEY = "selected_school_motto"
SESSION_SCHOOL_LOGO_KEY = "selected_school_logo_url"
SESSION_SCHOOL_YEAR_KEY = "selected_school_year"

# Rôles interdits à l'auto-inscription / invitation publique non-privilégiée
FORBIDDEN_SELF_ROLES = {"admin", "superadmin", "superuser", "director", "directeur_general", "fondateur", "chef_etablissement"}

# Paramètres anti brute-force
CODE_VERIFY_MAX_ATTEMPTS = 10
CODE_VERIFY_WINDOW_SECONDS = 300
LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_SECONDS = 300


def get_client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def check_rate_limit(scope, identifier, max_attempts=10, window_seconds=300, increment=True):
    """
    Limitation de débit basée sur django.core.cache.
    Retourne `(allowed: bool, remaining: int)`.
    """
    cache_key = f"epa_rl:{scope}:{identifier}"
    count = cache.get(cache_key, 0)
    if count >= max_attempts:
        return False, 0
    if increment:
        if count == 0:
            cache.set(cache_key, 1, timeout=window_seconds)
        else:
            try:
                cache.incr(cache_key)
            except ValueError:
                cache.set(cache_key, count + 1, timeout=window_seconds)
        count += 1
    return True, max(0, max_attempts - count)


def reset_rate_limit(scope, identifier):
    cache.delete(f"epa_rl:{scope}:{identifier}")


def _log_audit(request, user, page_label):
    try:
        from django_school_management.school_modules.models import LoginAuditLog

        LoginAuditLog.objects.create(
            user=user if (user and getattr(user, "is_authenticated", False)) else None,
            ip_address=get_client_ip(request)[:45] if get_client_ip(request) != "unknown" else None,
            user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:255],
            page_visited=page_label[:255],
        )
    except Exception:
        pass


def _get_institute_logo_url(institute):
    if institute and institute.logo:
        try:
            return institute.logo.url
        except Exception:
            return ""
    return ""


def _get_academic_year_label(institute):
    from django_school_management.school_modules.school_setup import school_session
    session = school_session(institute) if institute else None
    return str(session) if session else 'Année non définie'


def normalize_school_code(raw):
    """
    Normalise un code d'établissement tout en préservant les zéros en tête
    (ex. '0042' reste '0042', 'ecd001' devient 'ECD001').
    """
    if raw is None:
        return ""
    cleaned = re.sub(r"\s+", "", str(raw)).strip()
    if cleaned.isdigit():
        return cleaned  # Préserve strictement les zéros initiaux ('0042')
    return cleaned.upper()


def resolve_school_by_code(raw_code):
    """
    Résout un code d'établissement (4 chiffres ou code alternatif) en vérifiant :
    1. Existence dans SchoolAccessCode ou InstituteProfile.school_code
    2. Statut du code (active / suspended / revoked)
    3. Expiration éventuelle (expires_at)
    4. Statut actif de l'établissement (institute.active)

    Retourne `(institute, access_code_obj, error_message, error_code)`.
    """
    from django_school_management.school_modules.models import SchoolAccessCode

    code = normalize_school_code(raw_code)
    if not code:
        return None, None, "Veuillez saisir un code d'établissement.", "empty"

    access_code_obj = (
        SchoolAccessCode.objects.select_related("institute")
        .filter(access_code__iexact=code)
        .first()
    )
    institute = access_code_obj.institute if access_code_obj else None

    if institute is None:
        institute = InstituteProfile.objects.filter(school_code__iexact=code).first()
        if institute is not None:
            access_code_obj = SchoolAccessCode.objects.filter(institute=institute).first()

    if institute is None:
        return None, None, "Ce code d'établissement n'existe pas ou est invalide.", "not_found"

    if access_code_obj is not None:
        if access_code_obj.status == SchoolAccessCode.STATUS_REVOKED:
            return institute, access_code_obj, "Ce code d'accès a été révoqué par l'administration.", "revoked"
        if access_code_obj.is_expired:
            return institute, access_code_obj, "Ce code d'accès a expiré. Contactez votre administration.", "expired"
        if access_code_obj.status == SchoolAccessCode.STATUS_SUSPENDED:
            return institute, access_code_obj, "Cet établissement est actuellement suspendu.", "suspended"

    if not institute.active:
        return institute, access_code_obj, "Cet établissement est actuellement suspendu ou inactif.", "suspended"

    return institute, access_code_obj, "", "ok"


def is_parent_at(user, school):
    from django_school_management.school_modules.models import UserSchoolMembership
    if not school:
        return user.requested_role == 'parent'
    membership = UserSchoolMembership.objects.filter(user=user, institute=school).first()
    if membership:
        return membership.role == 'parent'
    return user.institute_id == school.pk and user.requested_role == 'parent'


def user_belongs_to_school(user, institute):
    """
    Vérifie si l'utilisateur appartient à l'établissement donné :
    - Super-administrateur : toujours autorisé
    - Ancien lien direct `user.institute_id == institute.pk` (rétrocompatibilité)
    - Rattachement multi-établissements actif `UserSchoolMembership`
    """
    if not user or not institute:
        return False
    if getattr(user, "is_superuser", False):
        return True
    if getattr(user, "institute_id", None) == institute.pk:
        return True
    try:
        from django_school_management.school_modules.models import UserSchoolMembership

        return UserSchoolMembership.objects.filter(
            user=user, institute=institute, is_active=True
        ).exists()
    except Exception:
        return False


def get_user_authorized_schools(user):
    """Établissements accessibles dans l’espace école uniquement."""
    if not user or not getattr(user, "is_authenticated", False):
        return InstituteProfile.objects.none()
    if user.is_superuser:
        return InstituteProfile.objects.filter(active=True).order_by("name")

    from django_school_management.school_modules.models import UserSchoolMembership

    memberships = UserSchoolMembership.objects.filter(user=user)
    ids = set(memberships.filter(is_active=True).exclude(role='parent').values_list('institute_id', flat=True))
    if user.institute_id and user.requested_role != 'parent' and not memberships.filter(
            institute_id=user.institute_id).exists():
        ids.add(user.institute_id)
    return InstituteProfile.objects.filter(pk__in=ids, active=True).order_by("name")


def revoke_school_sessions(institute):
    """
    Révoque immédiatement toutes les sessions actives liées à un établissement
    (lors d'une suspension ou d'une révocation de code).
    """
    if institute is None:
        return 0
    revoked_count = 0
    User = get_user_model()
    school_user_ids = set(
        User.objects.filter(institute=institute, is_superuser=False).values_list("pk", flat=True)
    )
    try:
        from django_school_management.school_modules.models import UserSchoolMembership

        school_user_ids.update(
            UserSchoolMembership.objects.filter(institute=institute)
            .exclude(user__is_superuser=True)
            .values_list("user_id", flat=True)
        )
    except Exception:
        pass

    now = timezone.now()
    for sess in Session.objects.filter(expire_date__gte=now):
        try:
            data = sess.get_decoded()
        except Exception:
            continue
        sess_school_id = data.get(SESSION_SCHOOL_ID_KEY)
        sess_user_id = data.get("_auth_user_id")
        try:
            sess_user_int = int(sess_user_id) if sess_user_id is not None else None
        except (TypeError, ValueError):
            sess_user_int = None

        if sess_school_id == institute.pk or (sess_user_int and sess_user_int in school_user_ids):
            sess.delete()
            revoked_count += 1
    return revoked_count


def serialize_institute(institute, access_code_obj=None):
    """Sérialise un InstituteProfile pour l'API de vérification de code école."""
    display_code = (
        access_code_obj.access_code
        if access_code_obj
        else normalize_school_code(institute.school_code or "")
    )
    return {
        "valid": True,
        "id": institute.pk,
        "uuid": str(access_code_obj.internal_uuid) if access_code_obj else "",
        "name": institute.name,
        "school_code": display_code,
        "logo_url": _get_institute_logo_url(institute),
        "motto": institute.motto or "",
        "academic_year": _get_academic_year_label(institute),
    }


def set_selected_school_in_session(request, institute, access_code_obj=None):
    """Stocke l'établissement validé dans la session côté serveur."""
    session = getattr(request, "session", None)
    if session is None or institute is None:
        return
    if access_code_obj is None:
        try:
            from django_school_management.school_modules.models import SchoolAccessCode

            access_code_obj = SchoolAccessCode.objects.filter(institute=institute).first()
        except Exception:
            access_code_obj = None

    display_code = (
        access_code_obj.access_code
        if access_code_obj
        else normalize_school_code(institute.school_code or "")
    )
    session[SESSION_SCHOOL_CODE_KEY] = display_code
    session[SESSION_SCHOOL_ID_KEY] = institute.pk
    session[SESSION_SCHOOL_UUID_KEY] = str(access_code_obj.internal_uuid) if access_code_obj else ""
    session[SESSION_SCHOOL_NAME_KEY] = institute.name
    session[SESSION_SCHOOL_MOTTO_KEY] = institute.motto or ""
    session[SESSION_SCHOOL_LOGO_KEY] = _get_institute_logo_url(institute)
    session[SESSION_SCHOOL_YEAR_KEY] = _get_academic_year_label(institute)
    session.modified = True


def clear_selected_school_from_session(request):
    """Efface l'établissement sélectionné de la session (retour à l'étape 1)."""
    session = getattr(request, "session", None)
    if session is None:
        return
    for key in (
        SESSION_SCHOOL_CODE_KEY,
        SESSION_SCHOOL_ID_KEY,
        SESSION_SCHOOL_UUID_KEY,
        SESSION_SCHOOL_NAME_KEY,
        SESSION_SCHOOL_MOTTO_KEY,
        SESSION_SCHOOL_LOGO_KEY,
        SESSION_SCHOOL_YEAR_KEY,
    ):
        session.pop(key, None)
    session.modified = True


def get_selected_school_from_session(request):
    """
    Récupère l'InstituteProfile actif et utilisable correspondant à la sélection en session.
    Nettoie la session si l'établissement n'existe plus, est suspendu ou son code est révoqué/expiré.
    """
    session = getattr(request, "session", None)
    if session is None:
        return None

    school_id = session.get(SESSION_SCHOOL_ID_KEY)
    school_code = session.get(SESSION_SCHOOL_CODE_KEY)
    if not school_id and not school_code:
        return None

    from django_school_management.school_modules.models import SchoolAccessCode

    institute = None
    if school_id:
        institute = InstituteProfile.objects.filter(pk=school_id, active=True).first()
    if institute is None and school_code:
        inst, code_obj, err, _ = resolve_school_by_code(school_code)
        if not err:
            institute = inst

    if institute is None:
        clear_selected_school_from_session(request)
        return None

    code_obj = SchoolAccessCode.objects.filter(institute=institute).first()
    if code_obj is not None and not code_obj.is_usable:
        clear_selected_school_from_session(request)
        return None

    return institute


def _extract_school_code(request):
    """Extrait le school_code depuis GET, POST ou corps JSON (préserve les zéros initiaux)."""
    raw = ""
    if request.method == "GET":
        raw = request.GET.get("school_code") or request.GET.get("code") or ""
    else:
        raw = request.POST.get("school_code") or request.POST.get("code") or ""
        if not raw and request.content_type == "application/json":
            try:
                payload = json.loads(request.body.decode("utf-8"))
                if isinstance(payload, dict):
                    raw = payload.get("school_code") or payload.get("code") or ""
            except (ValueError, UnicodeDecodeError):
                raw = ""
    return normalize_school_code(raw)


def _safe_login_redirect(request):
    login_url = reverse("account_login")
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(login_url + "?" + urlencode({"next": next_url}))
    return redirect(login_url)


@require_http_methods(["GET", "POST"])
def verify_school_code_api(request):
    """
    Endpoint JSON : `/account/api/verify-school-code/` (GET/POST).
    Protégé par limitation de tentatives (HTTP 429 si dépassement).
    Vérifie un code unique d'établissement (4 chiffres ou code alternatif)
    et renvoie `{valid, id, uuid, name, school_code, logo_url, motto, academic_year}`.
    """
    client_ip = get_client_ip(request)
    allowed, _ = check_rate_limit(
        "code_verify",
        client_ip,
        max_attempts=CODE_VERIFY_MAX_ATTEMPTS,
        window_seconds=CODE_VERIFY_WINDOW_SECONDS,
        increment=True,
    )
    if not allowed:
        return JsonResponse(
            {
                "valid": False,
                "error_code": "rate_limited",
                "error": "Trop de tentatives de vérification. Veuillez patienter quelques minutes.",
            },
            status=429,
        )

    school_code = _extract_school_code(request)
    if not school_code:
        return JsonResponse(
            {
                "valid": False,
                "name": "",
                "school_code": "",
                "logo_url": "",
                "motto": "",
                "error_code": "empty",
                "error": "Veuillez saisir un code d'établissement.",
            },
            status=400,
        )

    institute, access_code_obj, error_msg, error_code = resolve_school_by_code(school_code)
    if error_msg or institute is None:
        return JsonResponse(
            {
                "valid": False,
                "name": institute.name if institute else "",
                "school_code": school_code,
                "logo_url": "",
                "motto": "",
                "error_code": error_code,
                "error": error_msg,
            },
            status=200,
        )

    reset_rate_limit("code_verify", client_ip)
    should_persist = (
        request.method == "POST"
        or str(request.GET.get("select", "")).lower() in ("1", "true", "yes")
    )
    if should_persist:
        set_selected_school_in_session(request, institute, access_code_obj)

    return JsonResponse(serialize_institute(institute, access_code_obj), status=200)


@require_http_methods(["POST"])
def select_school_step1(request):
    """
    Validation serveur de l'étape 1 (fallback sans JavaScript).
    """
    client_ip = get_client_ip(request)
    allowed, _ = check_rate_limit(
        "code_verify",
        client_ip,
        max_attempts=CODE_VERIFY_MAX_ATTEMPTS,
        window_seconds=CODE_VERIFY_WINDOW_SECONDS,
        increment=True,
    )
    if not allowed:
        messages.error(
            request,
            "Trop de tentatives de vérification du code. Veuillez réessayer dans quelques minutes.",
        )
        return _safe_login_redirect(request)

    school_code = _extract_school_code(request)
    institute, access_code_obj, error_msg, _ = resolve_school_by_code(school_code)
    if error_msg or institute is None:
        messages.error(request, error_msg)
        return _safe_login_redirect(request)

    reset_rate_limit("code_verify", client_ip)
    set_selected_school_in_session(request, institute, access_code_obj)
    return _safe_login_redirect(request)


@require_http_methods(["GET", "POST"])
def reset_school_selection(request):
    """
    Réinitialise l'établissement sélectionné en session (« Changer d'établissement »)
    et renvoie vers l'étape 1.
    """
    clear_selected_school_from_session(request)

    is_ajax = (
        request.headers.get("x-requested-with") == "XMLHttpRequest"
        or request.GET.get("format") == "json"
        or "application/json" in (request.headers.get("accept") or "")
    )
    if is_ajax:
        return JsonResponse({"reset": True}, status=200)

    return _safe_login_redirect(request)


@login_required
@require_http_methods(["GET", "POST"])
def switch_school_view(request):
    """
    Changement sécurisé d'établissement pour les utilisateurs appartenant à plusieurs écoles.
    - Vérifie strictement l'appartenance côté serveur (refuse toute tentative frauduleuse).
    - Vérifie que l'établissement cible et son code d'accès sont actifs.
    - Renouvelle l'identifiant de session, met à jour le contexte et journalise le changement.
    """
    school_id = request.POST.get("institute_id") or request.GET.get("institute_id")
    if not school_id:
        messages.error(request, "Aucun établissement sélectionné.")
        return redirect("index_view")

    try:
        school_id_int = int(school_id)
    except (TypeError, ValueError):
        return JsonResponse({"error": "Identifiant d'établissement invalide."}, status=400)

    target = InstituteProfile.objects.filter(pk=school_id_int).first()
    if target is None or not target.active:
        messages.error(request, "Cet établissement est introuvable ou suspendu.")
        return JsonResponse({"error": "Établissement introuvable ou suspendu."}, status=403)

    from django_school_management.school_modules.models import SchoolAccessCode

    code_obj = SchoolAccessCode.objects.filter(institute=target).first()
    if code_obj is not None and not code_obj.is_usable:
        messages.error(request, "L'accès à cet établissement est actuellement suspendu ou révoqué.")
        return JsonResponse({"error": "Accès établissement suspendu ou révoqué."}, status=403)

    if is_parent_at(request.user, target) or not user_belongs_to_school(request.user, target):
        _log_audit(request, request.user, f"TENTATIVE_REFUSEE_SWITCH_ECOLE:{target.pk}")
        return JsonResponse(
            {"error": "Accès refusé : vous n'appartenez pas à cet établissement."},
            status=403,
        )

    # Rotation de session + effacement de l'ancien contexte + journalisation
    clear_selected_school_from_session(request)
    request.session.cycle_key()
    set_selected_school_in_session(request, target, code_obj)
    _log_audit(request, request.user, f"SWITCH_ECOLE:{target.pk}:{target.name}")
    messages.success(request, f"Contexte basculé sur l'établissement : {target.name}.")

    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("index_view")


@require_http_methods(["GET", "POST"])
@transaction.atomic
def accept_invitation_view(request, token):
    """
    Activation contrôlée de compte sur invitation (personnel / parent / élève).
    - Vérifie la validité du jeton d'invitation (non expiré, non déjà utilisé, école active).
    - Interdit strictement toute élévation de privilèges (le rôle provient uniquement de l'invitation).
    """
    from django_school_management.school_modules.models import (
        SchoolAccessCode,
        SchoolInvitation,
        UserSchoolMembership,
    )

    invitation = get_object_or_404(SchoolInvitation.objects.select_for_update().select_related("institute"), token=token)
    family = invitation.role == 'parent'
    if family and request.resolver_match.namespace != 'parents':
        return redirect('parents:invite', token=token)
    if not family and request.resolver_match.namespace == 'parents':
        raise PermissionDenied
    if not invitation.is_valid or not invitation.institute.active:
        messages.error(request, "Cette invitation est invalide, expirée ou déjà utilisée.")
        return redirect("parents:login" if family else "account_login")

    code_obj = SchoolAccessCode.objects.filter(institute=invitation.institute).first()
    if code_obj and not code_obj.is_usable:
        raise PermissionDenied
    User = get_user_model()
    accounts = User.objects.filter(email__iexact=invitation.email)
    existing = accounts.exists()
    user = request.user
    if existing and family and not request.user.is_authenticated:
        # La première invitation parent d'un salarié ne dépend pas de sa session école.
        context = {"invitation": invitation, "existing_account": True, "confirm_password": True}
        if request.method == 'GET':
            return render(request, 'account/accept_invitation.html', context)
        candidates = accounts.filter(is_active=True, approval_status="a", is_superuser=False, is_staff=False)
        if not check_rate_limit("family_invite", get_client_ip(request))[0]:
            raise PermissionDenied
        user = candidates.first() if candidates.count() == 1 else None
        if not user or not user.check_password(request.POST.get('password', '')):
            context['error_message'] = 'Impossible de confirmer votre identité.'
            return render(request, 'account/accept_invitation.html', context)
        if UserSchoolMembership.objects.filter(user=user, institute=invitation.institute).exists():
            raise PermissionDenied
    elif existing:
        # Le lien autorise une adhésion, jamais une connexion à un compte existant.
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login

            messages.info(request, "Connectez-vous avec votre compte actuel pour accepter cette invitation.")
            return redirect_to_login(request.get_full_path(), reverse("account_login"))
        if not accounts.filter(pk=request.user.pk, is_active=True, approval_status="a", is_superuser=False).exists():
            raise PermissionDenied
        if UserSchoolMembership.objects.filter(user=request.user, institute=invitation.institute).exists():
            raise PermissionDenied("Ce compte possède déjà un rattachement à cette école.")

        code = (request.user.employee_or_student_id or '').strip()
        if invitation.role == 'teacher' and code and invitation.institute.teachers.filter(
                employee_id__iexact=code).exclude(email__iexact=request.user.email).exists():
            # Les cours suivent le matricule : ne jamais ouvrir ceux d'un homonyme de matricule.
            messages.error(request, f"Le matricule {code} désigne déjà un autre enseignant de {invitation.institute.name}. "
                                    "Si cette fiche est la vôtre, demandez à la direction d'y inscrire votre adresse e-mail.")
            return redirect("index_view")

    # Sécurité : même si un champ POST `role` est injecté, on l'ignore strictement
    error_message = None
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        password_confirm = request.POST.get("password_confirm") or ""

        if invitation.role not in dict(UserSchoolMembership.ROLE_CHOICES) or invitation.role in FORBIDDEN_SELF_ROLES:
            error_message = "Ce rôle ne peut pas être activé via ce formulaire."
        elif not existing and (not username or len(password) < 8):
            error_message = "Veuillez saisir un nom d'utilisateur et un mot de passe d'au moins 8 caractères."
        elif not existing and password != password_confirm:
            error_message = "Les deux mots de passe ne correspondent pas."
        elif not existing and User.objects.filter(username__iexact=username).exists():
            error_message = "Ce nom d'utilisateur est déjà utilisé."
        else:
            if not existing:
                user = User.objects.create_user(
                    username=username,
                    email=invitation.email,
                    password=password,
                    institute=invitation.institute,
                    requested_role=invitation.role,
                    approval_status="a",
                    is_active=True,
                    is_staff=False,
                    is_superuser=False,
                )
            UserSchoolMembership.objects.create(
                user=user, institute=invitation.institute, role=invitation.role, is_active=True,
            )
            if invitation.role == "parent" and invitation.student_id:
                from django_school_management.school_modules.models import FamilyLink
                from django_school_management.students.models import Student
                child = get_object_or_404(
                    Student, pk=invitation.student_id,
                    admission_student__choosen_department__institute=invitation.institute,
                )
                FamilyLink.objects.get_or_create(
                    institute=invitation.institute, parent=user, student=child,
                    defaults={"updated_by": invitation.invited_by},
                )
            invitation.accepted_at = timezone.now()
            invitation.save(update_fields=["accepted_at"])
            if not existing or not request.user.is_authenticated:
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            set_selected_school_in_session(request, invitation.institute, code_obj)
            _log_audit(request, user, f"ACTIVATION_INVITATION:{invitation.institute.pk}:{invitation.role}")
            messages.success(request, f"Compte activé avec succès pour {invitation.institute.name}.")
            if family:
                request.session['family_session'] = True
                return redirect('parents:home')
            return redirect("index_view")

    return render(
        request,
        "account/accept_invitation.html",
        {
            "invitation": invitation,
            "existing_account": existing,
            "error_message": error_message,
        },
    )


def _managed_school(request):
    from django_school_management.school_modules.workspace import workspace

    # Même rôle que le reste de l'application : un compte créé avant les rattachements garde son accès.
    space = workspace(request)
    if not space.school or request.user.approval_status != "a" or space.role not in ("admin", "director"):
        raise PermissionDenied
    return space.school


@require_http_methods(["GET", "POST"])
@login_required
def school_code_self_service(request):
    """
    Vue auto-gestion du code école pour les administrateurs d'établissement.
    - Affiche le code d'accès actuel
    - Permet de régénérer un nouveau code 4 chiffres
    - Gère les invitations (voir manage_school_invitations)
    - Nécessite un compte avec rôle admin ou director dans UserSchoolMembership
    """
    from django_school_management.school_modules.models import SchoolAccessCode

    institute = _managed_school(request)
    access_code, _ = SchoolAccessCode.objects.get_or_create(institute=institute)

    context = {
        'institute': institute,
        'access_code': access_code,
        'school_code_display': access_code.access_code,
        'can_regenerate': True,
    }

    return render(request, 'account/school_code_self_service.html', context)


@require_http_methods(["POST"])
@login_required
def regenerate_school_access_code(request):
    """
    Régénère un nouveau code d'accès 4 chiffres pour l'établissement.
    Nécessite un compte admin ou director.
    """
    from django_school_management.school_modules.models import SchoolAccessCode

    institute = _managed_school(request)
    access_code, created = SchoolAccessCode.objects.get_or_create(institute=institute)
    if not created:
        access_code.access_code = SchoolAccessCode.generate_unique_code()
        access_code.save(update_fields=["access_code", "modified"])
    set_selected_school_in_session(request, institute, access_code)

    messages.success(request, f"Nouveau code d'accès généré pour {institute.name} : {access_code.access_code}")
    return redirect('school_modules:school_code_self_service')


@require_http_methods(["GET", "POST"])
@login_required
def manage_school_invitations(request):
    """
    Gère les invitations scolaire : créer, lister, révoquer des invitations.
    Nécessite un compte admin ou director.
    """
    from django_school_management.school_modules.models import SchoolInvitation, UserSchoolMembership

    from django_school_management.school_modules.role_policy import invitation_roles

    institute = _managed_school(request)
    invitations = SchoolInvitation.objects.filter(institute=institute)
    if request.method == 'POST':
        action = request.POST.get('action')
        invitation_token = request.POST.get('invitation_token')
        if action == 'create_invitation':
            role = request.POST.get('role', 'teacher')
            email = request.POST.get('email', '').strip()
            try:
                validate_email(email)
            except ValidationError:
                messages.error(request, "Saisissez une adresse e-mail valide.")
            else:
                if role not in dict(UserSchoolMembership.ROLE_CHOICES) or role in FORBIDDEN_SELF_ROLES:
                    raise PermissionDenied
                if invitations.filter(email__iexact=email, accepted_at=None, expires_at__gte=timezone.now()).exists():
                    messages.warning(request, "Une invitation existe déjà pour cette adresse email.")
                else:
                    invitations.create(institute=institute, email=email, role=role, invited_by=request.user)
                    messages.success(request, f"Invitation créée pour {email}.")
        elif action == 'revoke_invitation' and invitation_token:
            invitation = get_object_or_404(invitations, token=invitation_token, accepted_at=None)
            invitation.delete()
            messages.success(request, "Invitation révoquée avec succès.")
        return redirect("school_modules:manage_school_invitations")

    context = {
        'institute': institute,
        'invitations': invitations,
        'roles': invitation_roles(),
    }

    return render(request, 'account/manage_school_invitations.html', context)


@require_http_methods(["GET", "POST"])
def super_admin_login_view(request):
    """
    Espace dédié de connexion Super-Administrateur (Multi-Établissements).
    - Authentifie par email ou nom d'utilisateur + mot de passe sans code école.
    - Refuse strictement tout compte qui n'est pas `is_superuser`.
    - Protégé contre le brute-force par limitation de tentatives.
    """
    admin_url = f"/{settings.DJANGO_ADMIN_URL}/"

    if request.user.is_authenticated and request.user.is_superuser:
        clear_selected_school_from_session(request)
        if getattr(request.user, "institute_id", None) is not None:
            request.user.institute = None
            request.user.save(update_fields=["institute"])
        return redirect("platform_admin:console")

    error_message = None
    identifier_value = ""
    destination = "dashboard"

    if request.method == "POST":
        client_ip = get_client_ip(request)
        allowed, _ = check_rate_limit(
            "superadmin_login",
            client_ip,
            max_attempts=LOGIN_MAX_ATTEMPTS,
            window_seconds=LOGIN_WINDOW_SECONDS,
            increment=True,
        )
        identifier_value = (request.POST.get("identifier") or "").strip()
        password = request.POST.get("password") or ""
        destination = request.POST.get("destination") or "dashboard"

        if not allowed:
            error_message = "Trop de tentatives de connexion. Veuillez patienter quelques minutes."
        elif not identifier_value or not password:
            error_message = "Veuillez saisir votre identifiant (email ou nom d'utilisateur) et votre mot de passe."
        else:
            user = None
            if "@" in identifier_value:
                user = authenticate(request, email=identifier_value, password=password)
                if user is None:
                    User = get_user_model()
                    matched = User.objects.filter(email__iexact=identifier_value).first()
                    if matched:
                        user = authenticate(request, username=matched.username, password=password)
            else:
                user = authenticate(request, username=identifier_value, password=password)

            if user is None:
                error_message = "Identifiants Super-Administrateur incorrects."
            elif not user.is_active:
                error_message = "Ce compte Super-Administrateur est désactivé."
            elif not user.is_superuser:
                error_message = "Accès refusé : cet espace est strictement réservé aux Super-Administrateurs."
            else:
                reset_rate_limit("superadmin_login", client_ip)
                clear_selected_school_from_session(request)
                if getattr(user, "institute_id", None) is not None:
                    user.institute = None
                    user.save(update_fields=["institute"])
                login(request, user)
                _log_audit(request, user, "SUPERADMIN_LOGIN")
                next_url = request.POST.get("next") or request.GET.get("next") or ""
                if next_url and url_has_allowed_host_and_scheme(
                    next_url,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    return redirect(next_url)
                if destination == "admin":
                    return redirect(admin_url)
                return redirect("platform_admin:console")

    return render(
        request,
        "account/super_admin_login.html",
        {
            "error_message": error_message,
            "identifier_value": identifier_value,
            "destination": destination,
            "admin_url": admin_url,
            "next": request.GET.get("next", ""),
        },
    )
