from django.apps import AppConfig


class SchoolModulesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'django_school_management.school_modules'
    verbose_name = 'Modules Métier École'

    def ready(self):
        from . import cartes, family_alerts  # noqa: F401
        from django.contrib.auth.signals import user_logged_in

        def _log_user_login(sender, request, user, **kwargs):
            try:
                from .models import LoginAuditLog

                ip = ''
                ua = ''
                if request:
                    ip = (request.META.get('HTTP_X_FORWARDED_FOR') or request.META.get('REMOTE_ADDR') or '')[:64]
                    ua = (request.META.get('HTTP_USER_AGENT') or '')[:255]
                LoginAuditLog.objects.create(user=user, ip_address=ip, user_agent=ua)
            except Exception:
                pass

        user_logged_in.connect(_log_user_login, dispatch_uid='school_modules_login_audit')

