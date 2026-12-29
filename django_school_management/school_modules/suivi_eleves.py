"""Élèves à suivre, tous enseignements : raisons lisibles, estimation prudente et convocation des parents.

Aucun score, aucun service externe. Un message est préparé, jamais envoyé depuis cette page.
"""
from decimal import ROUND_CEILING, Decimal
from io import BytesIO
from types import SimpleNamespace
from xml.sax.saxutils import escape

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from django_school_management.students.models import Student

from . import primaire
from .assistant import TERMS, Assistant, decimal, money, page
from .classes_ecole import classes_de, filtrer, libelle_eleve
from .models import Composition, SMSMessage
from .planning import selected
from .primaire_models import PASSAGE
from .role_policy import EDUCATORS
from .sms_delivery import arrears, phone_of, plain, prepare
from .workspace import workspace

CLASSROOM = 'admission_student__choosen_department'
MOTIFS = {'resultats': 'Résultats faibles', 'baisse': 'Baisse', 'absences': 'Absences', 'impayes': 'Impayés'}
SMS_LIMIT = 480


def groups_scope(space):
    """Élèves des classes du primaire que ce compte suit."""
    rule = Q(pk__in=[])
    for item in primaire.classes(space).values():
        if item.preschool:
            continue
        place = Q(**{CLASSROOM: item.department_id})
        if item.shared:
            index = Q(extended_profile__classe_indice=item.index)
            place &= index if item.index else index | Q(extended_profile=None)
        rule |= place
    return primaire._roster(space).filter(rule)


def primary_reasons(assistant):
    """{élève: (moyenne, raisons, motifs)} d'après ses deux dernières compositions complètes."""
    space, limits = assistant.space, assistant.limits
    groups = primaire.classes(space)
    kept = [key for key, item in groups.items() if not item.preschool]
    if not kept:
        return {}
    only = getattr(assistant, 'only', None)
    students = groups_scope(space)
    if only:
        students = students.filter(pk=only)
    recent = {key: [] for key in kept}
    for item in Composition.objects.filter(
            institute=space.school, ac_session=space.session, held_on__lte=assistant.today,
            department__in={groups[key].department_id for key in kept}).order_by('-held_on', '-pk'):
        found = recent.get(f'{item.department_id}:{item.class_index}')
        # Une composition récente peut être en cours de saisie : on en lit une de plus.
        if found is not None and len(found) < 3:
            found.append(item)
    used = [item for items in recent.values() for item in items]
    members, result = {}, {}
    for pk, dept, index in students.order_by().values_list('pk', CLASSROOM + '_id', 'extended_profile__classe_indice'):
        key = f'{dept}:{index or ""}'
        members.setdefault(key if key in recent else f'{dept}:', []).append(pk)
    for key, ids in members.items() if used else ():
        if not recent.get(key):
            continue
        lines = primaire.scores(recent[key], ids)
        for pk in ids:
            values = [line['average'] for item in recent[key]
                      if (line := lines[item.pk, pk])['average'] is not None][:2]
            if not values:
                continue
            texts, kinds = [], set()
            fall = values[1] - values[0] if len(values) > 1 else 0
            if values[0] < limits.moyenne_primaire:
                kinds.add('resultats')
            if fall >= limits.baisse_primaire:
                kinds.add('baisse')
            if kinds:
                texts.append(f'moyenne {decimal(values[0])} sur 10')
            if 'baisse' in kinds:
                texts.append(f'−{decimal(fall)} point{"s" if fall >= 2 else ""} depuis la composition précédente')
            if kinds:
                result[pk] = values[0], texts, kinds
    return result


def _assistant(request):
    space = workspace(request)
    assistant = Assistant(space)
    if not space.school or not assistant.can_follow:
        raise PermissionDenied
    return space, assistant


def _term(request):
    value = request.GET.get('trimestre')
    return int(value) if value in ('1', '2', '3') else None


def owed(space, student=None):
    """Retards de paiement, seulement pour un compte qui a accès à la comptabilité."""
    if not space.finance:
        return {}
    if student:
        space = SimpleNamespace(school=space.school, students=space.students.filter(pk=student.pk),
                                invoices=space.invoices.filter(student=student))
    return {item.pk: amount for item, amount in arrears(space)}


@login_required
@never_cache
@require_GET
def eleves_suivis(request):
    space, assistant = _assistant(request)
    term = _term(request) or assistant.term
    found = assistant.watch(term)
    debts = owed(space)
    for item in found:
        if debts.get(item['pk']):
            item['kinds'] = item['kinds'] | {'impayes'}
            item['reasons'] = [*item['reasons'], f'{money(debts[item["pk"]])} en retard de paiement']
    total = len(found)
    students = Student.objects.filter(pk__in=[item['pk'] for item in found])
    options = classes_de(students)
    classe, motif = request.GET.get('classe', ''), request.GET.get('motif', '')
    if classe:
        inside = set(filtrer(students, classe).values_list('pk', flat=True))
        found = [item for item in found if item['pk'] in inside]
    if motif in MOTIFS:
        found = [item for item in found if motif in item['kinds']]
    rows = Paginator(found, 25).get_page(request.GET.get('page'))
    lines = [dict(item, student=student, name=student.admission_student.name, classe=libelle_eleve(student),
                  url=page('suivi_eleve', student.pk, trimestre=term)) for student, item in assistant.students(list(rows))]
    return render(request, 'school_modules/enseignements/suivis.html', dict(
        space=space, page_obj=rows, lines=lines, total=total, count=len(found), term=term, terms=TERMS,
        provisional=not assistant.ended(term), options=options, classe=classe, motif=motif,
        motifs={key: label for key, label in MOTIFS.items() if key != 'impayes' or space.finance},
        rule=assistant.follow_rule(), calendar=space.offre.trimestres))


# --- Estimation ---------------------------------------------------------------------------------------

def needed(target, values, weights):
    """Moyenne minimale sur les périodes restantes pour atteindre `target`, arrondie au centième supérieur."""
    rest = sum(weight for value, weight in zip(values, weights) if value is None)
    if not rest:
        return None
    known = sum(Decimal(value) * weight for value, weight in zip(values, weights) if value is not None)
    return ((Decimal(target) * sum(weights) - known) / rest).quantize(Decimal('0.01'), rounding=ROUND_CEILING)


def _sentence(value, scale, target, when):
    goal = f'{decimal(target)} de moyenne annuelle'
    if value > scale:
        return f'Même avec {scale} sur {scale} {when}, {goal} ne serait plus atteint par le calcul. Le conseil décide.'
    if value <= 0:
        return f'{goal[0].upper() + goal[1:]} est déjà acquis par le calcul, quelle que soit la suite.'
    return f'Il faudrait au moins {decimal(value)} sur {scale} {when} pour atteindre {goal}.'


def projection(space, student, values):
    """Estimation du secondaire, du technique et du professionnel. `values` : moyennes connues {trimestre: valeur}."""
    from .secondaire import Rules
    from .technique_rules import passage
    from .views_stats_inscription import _division
    from .services_reinscription import normalize_level_and_serie

    label = student.admission_student.choosen_department.name
    rules = Rules(space.school)
    weights, target = rules.weights(label), rules.passing
    level, serie = normalize_level_and_serie(_division(label)[0])
    track = passage(space.school, level, serie, target)
    if track:
        target = track.seuil
    if target is None:
        return dict(text='Aucune estimation : la filière n’a pas de moyenne de passage. Le conseil décide.', basis='')
    known = [values.get(n) for n in (1, 2, 3)]
    if not any(v is not None for v in known):
        return None
    rest = [n for n, value in zip((1, 2, 3), known) if value is None]
    if not rest:
        return None
    when = f'au {TERMS[rest[0]]}' if len(rest) == 1 else 'en moyenne aux trimestres ' + ' et '.join(map(str, rest))
    basis = 'Calcul : (T1 + 2 × T2 + 2 × T3) ÷ 5, circulaire n°3027/MENAET/DPFC du 11/09/2026.' if weights == (
        1, 2, 2) else 'Calcul : moyenne simple des trois trimestres, selon le réglage de votre école.'
    if level == '3ème':
        basis += ' En 3ème, l’orientation de la CNO compte aussi.'
    elif level == 'Terminale' or (track and track.fin):
        basis += ' En fin de cycle, le résultat à l’examen décide.'
    return dict(text=_sentence(needed(target, known, weights), 20, target, when), basis=basis)


def primary_projection(row):
    """MGA = (moyenne des compositions mensuelles + 2 × passage) ÷ 3, sur 10."""
    if not row or row['monthly'] is None or row['passage'] is not None:
        return None
    value = needed(primaire.PASS_MARK, (row['monthly'], None), (1, 2))
    return dict(text=_sentence(value, 10, primaire.PASS_MARK, 'à la composition de passage'),
                basis='Calcul : (moyenne des compositions mensuelles + 2 × composition de passage) ÷ 3, '
                      'circulaire n°3027/MENAET/DPFC du 11/09/2026.')


# --- Fiche de suivi et convocation --------------------------------------------------------------------

def default_text(student, school):
    name = student.admission_student.name
    return plain(f'{school.name} : les parents de {name} sont priés de contacter l’école pour convenir d’un '
                 'rendez-vous au sujet de sa scolarité.')


class MessageForm(forms.Form):
    texte = forms.CharField(label='Message aux parents', max_length=SMS_LIMIT,
                            widget=forms.Textarea(attrs={'rows': 4, 'class': 'form-control'}),
                            help_text='Relisez et corrigez. N’y inscrivez ni note ni montant : le téléphone peut être '
                                      'lu par une autre personne.')


def _pupil(request, pk):
    space, assistant = _assistant(request)
    base = Student.objects.select_related(CLASSROOM, 'extended_profile', 'ac_session')
    found = base.filter(Q(pk__in=assistant.pupils.values('pk')) | Q(pk__in=groups_scope(space).values('pk')))
    student = selected(found, str(pk))
    # Les mêmes règles que la liste, limitées à cet élève.
    assistant.pupils = Student.objects.filter(pk=student.pk).order_by()
    assistant.only = student.pk
    return space, assistant, student


def can_message(space):
    return space.management and 'sms' not in space.denied and space.can_create


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def suivi_eleve(request, pk):
    space, assistant, student = _pupil(request, pk)
    phone, allowed = phone_of(student), can_message(space)
    form = MessageForm(request.POST if request.method == 'POST' else None,
                       initial={'texte': default_text(student, space.school)})
    if request.method == 'POST':
        if not allowed or not phone:
            raise PermissionDenied
        if form.is_valid():
            text = plain(form.cleaned_data['texte'])
            if SMSMessage.objects.filter(institute=space.school, student=student, body=text, status='pending').exists():
                messages.info(request, 'Ce message est déjà préparé. Rien n’a été ajouté.')
            else:
                prepare(space.school, 'info', [(student, text, phone)], request.user)
                messages.success(request, 'Message préparé, non envoyé. Relisez-le et envoyez-le depuis la page SMS.')
            return redirect('school_modules:suivi_eleve', pk=student.pk)
    term = _term(request) or assistant.term
    reasons = next((item['reasons'] for item in assistant.watch(term)), [])
    group = next((item for item in primaire.classes(space).values()
                  if item.department_id == student.admission_student.choosen_department_id and not item.preschool), None)
    values, estimate, annual = {}, None, None
    if group:
        annual = primaire.annual(space, group, [student])[1][0]
        estimate = primary_projection(annual)
    else:
        values = assistant.averages([1, 2, 3]).get(student.pk, {})
        if assistant.teacher:
            estimate = dict(text='Aucune estimation : vous ne voyez que vos matières.', basis='') if values else None
        else:
            # Un trimestre en cours fausserait le calcul : seuls comptent les trimestres terminés, s'il y en a.
            closed = {n: value for n, value in values.items() if assistant.ended(n)}
            estimate = projection(space, student, closed or values)
            if estimate and not closed:
                estimate['basis'] += ' Moyennes encore provisoires.'
    debt = owed(space, student).get(student.pk)
    return render(request, 'school_modules/enseignements/suivi_eleve.html', dict(
        space=space, student=student, info=student.admission_student, classe=libelle_eleve(student), term=term,
        terms=TERMS, reasons=reasons, group=group, annual=annual, estimate=estimate, debt=debt and money(debt),
        averages=[(TERMS[n], values.get(n), not assistant.ended(n)) for n in (1, 2, 3)] if values else [],
        form=form, phone=phone, allowed=allowed, prepared=SMSMessage.objects.filter(
            institute=space.school, student=student, status='pending', category='info').count() if allowed else 0,
        can_print=space.impressions, rule=assistant.follow_rule()))


def _letter(student, school, day, hour, motive):
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    body = ParagraphStyle('corps', fontName='Helvetica', fontSize=11.5, leading=18, spaceAfter=10)
    center = ParagraphStyle('centre', parent=body, alignment=TA_CENTER)
    title = ParagraphStyle('titre', parent=center, fontName='Helvetica-Bold', fontSize=16, leading=24, spaceAfter=20)
    right = ParagraphStyle('droite', parent=body, alignment=TA_RIGHT)

    def text(value):
        return escape(str(value or '').replace('’', "'"))

    when = f'le <b>{day:%d/%m/%Y}</b>' if day else 'le ....................................'
    when += f' à <b>{hour:%H h %M}</b>' if hour else ' à ....................'
    number = f', matricule {text(student.registration_number)}' if student.registration_number else ''
    parts = [
        Paragraph(f'<b>{text(school.name)}</b>', center), Paragraph(f'Année scolaire {text(student.ac_session)}', center),
        Spacer(1, 24), Paragraph('CONVOCATION DES PARENTS', title),
        Paragraph('Madame, Monsieur,', body),
        Paragraph(f"Vous êtes priés de vous présenter à l'établissement {when}, au sujet de la scolarité de "
                  f'<b>{text(student.admission_student.name)}</b>{number}, élève en classe de '
                  f'<b>{text(libelle_eleve(student))}</b>.', body)]
    if motive:
        parts.append(Paragraph('Motif : ' + text(motive), body))
    parts += [Paragraph('Merci de vous munir de cette convocation.', body), Spacer(1, 20),
              Paragraph(f'Le {timezone.localdate():%d/%m/%Y}', right),
              Paragraph("Le responsable de l'établissement", right)]
    output = BytesIO()
    SimpleDocTemplate(output, pagesize=A4, leftMargin=62, rightMargin=62, topMargin=62, bottomMargin=50,
                      title='Convocation des parents', author=school.name).build(parts)
    return output.getvalue()


class LetterForm(forms.Form):
    jour = forms.DateField(required=False, input_formats=['%Y-%m-%d'])
    heure = forms.TimeField(required=False)
    motif = forms.CharField(required=False, max_length=200)


def can_summon(space):
    """La vie scolaire et la direction des études convoquent depuis le dossier. La lettre ne porte aucune note."""
    return bool(space.academic and space.allows('notes', 'print') and (
        space.management or space.role in EDUCATORS | {'academic_officer', 'directeur_etudes'}))


@login_required
@never_cache
@require_GET
def convocation_pdf(request, pk):
    space = workspace(request)
    if can_summon(space):
        student = selected(space.students.select_related('extended_profile', 'ac_session'), str(pk))
    else:
        space, _, student = _pupil(request, pk)
        if not space.impressions:
            raise PermissionDenied
    form = LetterForm(request.GET)
    if not form.is_valid():
        raise Http404
    data = form.cleaned_data
    return HttpResponse(
        _letter(student, space.school, data['jour'], data['heure'], data['motif']), content_type='application/pdf',
        headers={'Content-Disposition': f'inline; filename="convocation-{student.pk}.pdf"',
                 'X-Content-Type-Options': 'nosniff'})
