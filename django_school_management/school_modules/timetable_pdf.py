"""Emploi du temps hebdomadaire à partir des créneaux publiés de l’école active."""
from io import BytesIO
from xml.sax.saxutils import escape

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph

from .models import TimetableSlot
from .patrimoine_models import Room, room_key
from .planning import pdf_targets, selected, visible_slots
from .workspace import workspace

# Intégrer les polices livrées avec ReportLab pour un rendu identique à l’impression.
pdfmetrics.registerFont(TTFont('Planning', 'Vera.ttf'))
pdfmetrics.registerFont(TTFont('PlanningBold', 'VeraBd.ttf'))

WIDTH, HEIGHT = landscape(A4)
MARGIN, GAP = 24, 6
COLUMN = (WIDTH - 2 * MARGIN - 5 * GAP) / 6
TOP, BOTTOM = HEIGHT - 132, 42
NAVY, BLUE, GREEN = '#133355', '#165399', '#08665E'
MUTED, PALE = '#495F77', '#EDF4FB'


def _paragraph(text, size, color, bold=False):
    font = 'PlanningBold' if bold else 'Planning'
    widest = max((pdfmetrics.stringWidth(word, font, size) for word in text.split()), default=0)
    if widest > COLUMN - 14:
        size = max(size * .87, size * (COLUMN - 15) / widest)
    style = ParagraphStyle('schedule', fontName=font, fontSize=size,
                           leading=size + 1.5, textColor=HexColor(color))
    part = Paragraph(escape(str(text)), style)
    part.wrap(COLUMN - 14, HEIGHT)
    return part


CATEGORIES = {'department': 'Classe', 'teacher': 'Enseignant', 'salle': 'Salle'}


def _card(slot, kind, size):
    teacher = slot.teacher.name if slot.teacher else 'Enseignant à préciser'
    counterpart = {'department': teacher, 'teacher': slot.department.name,
                   'salle': f'{slot.department.name} · {teacher}'}[kind]
    lines = [
        _paragraph(f'{slot.start_time:%H:%M} – {slot.end_time:%H:%M}', size, GREEN, True),
        _paragraph(slot.subject.name, size, NAVY, True),
        _paragraph(counterpart, size - 0.5, MUTED),
    ]
    if slot.room and kind != 'salle':
        lines.append(_paragraph(f'Salle · {slot.room}', size - 0.5, MUTED))
    return sum(line.height for line in lines) + 12, lines


def _pages(week, kind):
    """Réduire légèrement la taille si nécessaire, puis reporter les fiches entières."""
    for size in (10, 9, 8):
        columns = []
        for day, _ in TimetableSlot.DAY_CHOICES:
            pages = [[]]
            available = TOP - BOTTOM
            for slot in week:
                if slot.day_of_week != day:
                    continue
                height, lines = _card(slot, kind, size)
                if height > available and pages[-1]:
                    pages.append([])
                    available = TOP - BOTTOM
                pages[-1].append((height, lines))
                available -= height + GAP
            columns.append(pages)
        if all(len(column) == 1 for column in columns):
            break
    return columns


def render_week(school, session, target, kind, week):
    buffer = BytesIO()
    pdf = Canvas(buffer, pagesize=(WIDTH, HEIGHT))
    category = CATEGORIES[kind]
    pdf.setTitle(f'Emploi du temps · {category} · {target.name}')
    pdf.setAuthor(school.name)
    logo = getattr(getattr(school, 'configuration_ecole', None), 'logo_png', None)
    columns = _pages(week, kind)
    total = max(map(len, columns))
    minutes = sum((s.end_time.hour-s.start_time.hour)*60 + s.end_time.minute-s.start_time.minute for s in week)
    timestamp = timezone.localtime().strftime('%d/%m/%Y à %H:%M')

    def text(x, y, value, size=10, color=NAVY, bold=False, right=False, width=None):
        font = 'PlanningBold' if bold else 'Planning'
        value = ' '.join(str(value).split())
        if width:
            size = min(size, size * width / max(pdf.stringWidth(value, font, size), 1))
        pdf.setFont(font, size)
        pdf.setFillColor(HexColor(color))
        (pdf.drawRightString if right else pdf.drawString)(x, y, value)

    for page in range(total):
        pdf.setFillColor(HexColor(GREEN))
        pdf.rect(0, HEIGHT-5, WIDTH, 5, fill=1, stroke=0)
        left = MARGIN
        if logo:
            pdf.drawImage(ImageReader(BytesIO(bytes(logo))), left, HEIGHT-75, 52, 52,
                          preserveAspectRatio=True, mask='auto')
            left += 62
        text(left, HEIGHT-29, school.name, 12, BLUE, True, width=540)
        text(left, HEIGHT-54, f'{category} · {target.name}', 19, NAVY, True, width=530)
        text(left, HEIGHT-74, 'EMPLOI DU TEMPS HEBDOMADAIRE', 9, MUTED, True)
        if session:
            text(WIDTH-MARGIN, HEIGHT-30, f'Année scolaire {session}', 11, NAVY, True, True)
        count = len(week)
        text(WIDTH-MARGIN, HEIGHT-54, f'{count} séance{"s" if count != 1 else ""}   /   {minutes // 60} h {minutes % 60:02}',
             12, GREEN, True, True)
        for index, ((_, label), column) in enumerate(zip(TimetableSlot.DAY_CHOICES, columns)):
            x, y = MARGIN + index*(COLUMN+GAP), TOP
            pdf.setFillColor(HexColor(NAVY))
            pdf.roundRect(x, TOP+7, COLUMN, 28, 5, fill=1, stroke=0)
            text(x+9, TOP+17, label, 11, '#FFFFFF', True)
            if page >= len(column) or not column[page]:
                text(x+8, y-18, 'Aucun cours' if not page else '—', 9, MUTED)
                continue
            for height, lines in column[page]:
                pdf.setFillColor(HexColor(PALE))
                pdf.roundRect(x, y-height, COLUMN, height, 5, fill=1, stroke=0)
                baseline = y-6
                for line in lines:
                    baseline -= line.height
                    line.drawOn(pdf, x+7, baseline)
                y -= height + GAP
        pdf.setStrokeColor(HexColor('#CAD8E5'))
        pdf.line(MARGIN, 34, WIDTH-MARGIN, 34)
        text(MARGIN, 17, f'École Africa   /   Édité le {timestamp}', 9, MUTED)
        text(WIDTH-MARGIN, 17, f'Page {page+1} / {total}', 9, MUTED, right=True)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


@login_required
@never_cache
@require_GET
def timetable_pdf(request):
    space = workspace(request)
    if not space.can_plan or not space.can_print:
        raise PermissionDenied
    if len(request.GET) != 1 or not set(request.GET) <= CATEGORIES.keys():
        raise Http404
    key = next(iter(request.GET))
    if len(request.GET.getlist(key)) != 1:
        raise Http404
    classes, teachers = pdf_targets(space)
    rooms = Room.objects.none() if space.role in ('teacher', 'student') else Room.objects.filter(institute=space.school)
    target = selected({'department': classes, 'teacher': teachers, 'salle': rooms}[key], request.GET[key])
    slots = visible_slots(space).select_related('department', 'subject', 'teacher').order_by(
        'day_of_week', 'start_time', 'pk')
    if key == 'salle':
        week = [slot for slot in slots if room_key(slot.room) == target.key]
    else:
        week = list(slots.filter(**{key: target}))
    pdf = render_week(space.school, space.session, target, key, week)
    kind = CATEGORIES[key].lower()
    filename = f'emploi-du-temps-{kind}-{slugify(target.name)[:60] or target.pk}.pdf'
    return HttpResponse(pdf, content_type='application/pdf',
                        headers={'Content-Disposition': f'inline; filename="{filename}"'})
