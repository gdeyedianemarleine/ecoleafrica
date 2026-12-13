from django.conf import settings


def force_parent(client, parent):
    """Isoler la session de test familiale, comme lors d'une connexion par matricule."""
    client.logout()
    client.force_login(parent)
    session = client.session
    session['family_session'] = True
    session.save()
    name = settings.SESSION_COOKIE_NAME
    client.cookies['parents_' + name] = client.cookies.pop(name).value
