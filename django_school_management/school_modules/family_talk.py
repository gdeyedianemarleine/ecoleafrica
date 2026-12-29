"""Conversations et rendez-vous privés, isolés par rattachement familial."""
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.students.models import Student
from .models import FamilyLink, FamilyMeeting, FamilyMessage
from .vie_models import AnnouncementReceipt
from .workspace import workspace


def active_links(space):
    from .family import school_parents

    if not space.school:
        raise PermissionDenied
    pupils = Student.objects.filter(admission_student__choosen_department__institute=space.school)
    return FamilyLink.objects.filter(
        institute=space.school, student__in=pupils, active=True, parent__in=school_parents(space.school),
    )


def identifier(value):
    if not value or not value.isdecimal() or len(value) > 18:
        raise Http404
    return int(value)


def conversation(link):
    return FamilyMessage.objects.filter(link=link).select_related('author').order_by('-created', '-pk')


def appointments(link):
    return FamilyMeeting.objects.filter(link=link).select_related('organizer').order_by('starts_at', 'pk')


def talk_permissions(space):
    return {
        'can_send': not space.permissions or space.permissions.can_create,
        'can_respond': not space.permissions or space.permissions.can_edit,
    }


def talk_context(space, link):
    if space.role != 'parent':
        raise PermissionDenied
    link = get_object_or_404(active_links(space), pk=link.pk, parent=space.user)
    now = timezone.now()
    thread = conversation(link)
    meetings = appointments(link)
    return {
        **talk_permissions(space),
        'family_messages': thread,
        'unread_count': thread.exclude(author=space.user).filter(read_at__isnull=True).count(),
        'meetings': meetings,
        'next_meeting': meetings.filter(starts_at__gt=now, status__in=['pending', 'yes']).first(),
        'talk_now': now,
        'information_receipts': AnnouncementReceipt.objects.filter(
            student_id=link.student_id, announcement__institute=space.school,
        ).select_related('announcement__author').order_by('-announcement__sent_at', '-pk'),
    }


def send_message(request, link):
    body = request.POST.get('body', '').strip()
    if not body or len(body) > 4000 or '\x00' in body:
        messages.error(request, 'Saisissez un message de 1 à 4 000 caractères.')
        return
    FamilyMessage.objects.create(link=link, author=request.user, body=body)
    messages.success(request, 'Message envoyé.')


def mark_read(request, incoming):
    item = get_object_or_404(incoming, pk=identifier(request.POST.get('message_id')))
    incoming.filter(pk=item.pk, read_at__isnull=True).update(read_at=timezone.now())
    messages.success(request, 'Lecture confirmée.')


@transaction.atomic
def talk_action(request, space, link, tab):
    if space.role != 'parent' or request.method != 'POST' or request.user != space.user:
        raise PermissionDenied
    link = get_object_or_404(active_links(space).select_for_update(), pk=link.pk, parent=request.user)
    action = request.POST.get('action')
    if tab == 'messages' and action == 'send_message':
        send_message(request, link)
    elif tab == 'messages' and action == 'mark_read':
        mark_read(request, conversation(link).exclude(author=request.user))
    elif tab == 'reunions' and action == 'reply_meeting':
        meeting = get_object_or_404(appointments(link), pk=identifier(request.POST.get('meeting_id')))
        answer = request.POST.get('answer')
        if answer not in ('yes', 'no'):
            messages.error(request, 'Choisissez une réponse à la proposition.')
        elif FamilyMeeting.objects.filter(
            pk=meeting.pk, link=link, starts_at__gt=timezone.now(), status__in=['pending', 'yes', 'no']
        ).update(status=answer):
            messages.success(request, 'Votre réponse a été transmise à l’établissement.')
        else:
            messages.error(request, 'Ce rendez-vous est passé ou annulé.')
    else:
        raise PermissionDenied


class MeetingForm(forms.ModelForm):
    class Meta:
        model = FamilyMeeting
        fields = ('title', 'starts_at', 'location', 'details')
        labels = {
            'title': 'Objet', 'starts_at': 'Date et heure',
            'location': 'Lieu', 'details': 'Précisions facultatives',
        }
        widgets = {
            'starts_at': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
            'details': forms.Textarea(attrs={'rows': 3, 'maxlength': 4000}),
        }

    def clean_starts_at(self):
        value = self.cleaned_data['starts_at']
        if value <= timezone.now():
            raise forms.ValidationError('Choisissez un créneau à venir.')
        return value

    def clean_details(self):
        value = self.cleaned_data['details']
        if len(value) > 4000:
            raise forms.ValidationError('Limitez les précisions à 4 000 caractères.')
        return value


def staff_action(request, space, link, form):
    action = request.POST.get('action')
    permissions = space.permissions
    if permissions:
        creating = action in ('create_message', 'create_meeting')
        if not (permissions.can_create if creating else permissions.can_edit):
            raise PermissionDenied
    if action == 'create_message':
        send_message(request, link)
    elif action == 'mark_read':
        mark_read(request, conversation(link).filter(author_id=link.parent_id))
    elif action == 'create_meeting':
        if not form.is_valid():
            return False
        meeting = form.save(commit=False)
        meeting.link = link
        meeting.organizer = request.user
        meeting.status = 'pending'
        if appointments(link).filter(starts_at=meeting.starts_at).exclude(status='cancelled').exists():
            form.add_error('starts_at', 'Une proposition existe déjà à cette heure pour cette famille.')
            return False
        meeting.save()
        messages.success(request, 'Proposition transmise à la famille.')
    elif action == 'cancel_meeting':
        meeting = get_object_or_404(appointments(link), pk=identifier(request.POST.get('meeting_id')))
        if appointments(link).filter(pk=meeting.pk, starts_at__gt=timezone.now()).exclude(
            status='cancelled'
        ).update(status='cancelled'):
            messages.success(request, 'Rendez-vous annulé.')
        else:
            messages.error(request, 'Ce rendez-vous est passé ou déjà annulé.')
    else:
        raise PermissionDenied
    return True


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def staff_talk(request):
    space = workspace(request)
    if not space.management or 'communication' in space.denied:
        raise PermissionDenied
    links = space.limit(active_links(space), 'student__admission_student__choosen_department')
    query = request.GET.get('q', '').strip()[:100]
    selected = request.GET.get('link')
    posting = request.method == 'POST'
    form = MeetingForm(request.POST if posting and request.POST.get('action') == 'create_meeting' else None)
    context = {'space': space, 'meeting_form': form, 'query': query, 'talk_now': timezone.now()}
    context.update(talk_permissions(space), can_manage_links=not {'droits', 'inscription'} & space.denied)
    if posting:
        with transaction.atomic():
            link = get_object_or_404(links.select_for_update(), pk=identifier(selected))
            if staff_action(request, space, link, form):
                params = urlencode({'link': link.pk})
                return redirect(reverse('school_modules:family_talk') + '?' + params)
    links = links.select_related('parent', 'student__admission_student__choosen_department')
    if selected:
        link = get_object_or_404(links, pk=identifier(selected))
        context.update(link=link, family_messages=conversation(link), meetings=appointments(link))
    if query:
        links = links.filter(
            Q(student__admission_student__name__icontains=query) | Q(student__registration_number__icontains=query)
            | Q(parent__first_name__icontains=query) | Q(parent__last_name__icontains=query)
        )
    thread = FamilyMessage.objects.filter(link_id=OuterRef('pk'))
    links = links.annotate(
        unread=Exists(thread.filter(author_id=OuterRef('parent_id'), read_at__isnull=True)),
        last_activity=Subquery(thread.order_by('-created').values('created')[:1]),
    ).order_by('-unread', F('last_activity').desc(nulls_last=True), 'student__admission_student__name', 'pk')
    context['contacts'] = Paginator(links, 25).get_page(request.GET.get('page'))
    return render(request, 'school_modules/family/staff_talk.html', context)
