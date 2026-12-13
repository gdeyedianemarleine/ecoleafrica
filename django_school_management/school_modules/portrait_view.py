from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from django_school_management.students.models import PrivatePortrait
from django_school_management.students.portrait_storage import SchoolStorage
from .workspace import workspace


@login_required
@never_cache
@require_safe
def portrait_view(request, key):
    space = workspace(request)
    name = SchoolStorage.private + key.hex + '.jpg'
    if (not space.school or 'photos' in space.denied
            or not space.students.filter(admission_student__photo=name).exists()):
        raise Http404
    photo = get_object_or_404(PrivatePortrait, pk=name)
    response = HttpResponse(bytes(photo.image), content_type='image/jpeg')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cross-Origin-Resource-Policy'] = 'same-origin'
    return response
