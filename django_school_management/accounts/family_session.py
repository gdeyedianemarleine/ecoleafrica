"""Deux sessions Django indépendantes sur une même origine, sans réglage global mutable."""
from django.conf import settings
from django.contrib.messages.storage.cookie import CookieStorage
from django.utils.cache import add_never_cache_headers


class FamilyCookies:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.path_info.startswith('/parents/'):
            return self.get_response(request)
        names = (settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME, CookieStorage.cookie_name)
        for name in names:
            request.COOKIES.pop(name, None)
            if 'parents_' + name in request.COOKIES:
                request.COOKIES[name] = request.COOKIES['parents_' + name]
        response = self.get_response(request)
        for name in names:
            if name in response.cookies:
                cookie = response.cookies.pop(name)
                key = 'parents_' + name
                cookie.set(key, cookie.value, cookie.coded_value)
                cookie['path'] = '/parents/'
                response.cookies[key] = cookie
        add_never_cache_headers(response)
        return response
