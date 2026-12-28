"""Cartes au format CR80 (ISO/IEC 7810 ID-1 : 85,60 × 53,98 mm), recto verso."""
import re
import unicodedata
from io import BytesIO

import qrcode
from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from django_school_management.financial_documents.models import FinancialDocumentTemplate

from .cartes import ONE
from .models import SchoolConfiguration

W, H = 85.60, 53.98
PAGE_W, PAGE_H = 210, 297
COLUMNS, ROWS, GAP_X, GAP_Y = 2, 5, 4, 2
LEFT = (PAGE_W - COLUMNS * W - GAP_X) / 2
TOP = (PAGE_H - ROWS * H - (ROWS - 1) * GAP_Y) / 2
INK, MUTED, LINE = '#12263A', '#4A5B6C', '#C9D3DD'
COLORS = {'eleve': '#0B6E4F', 'enseignant': '#7A2E8E', 'personnel': '#A3480A'}
BOLD, PLAIN = 'Helvetica-Bold', 'Helvetica'


def printable(value):
    """Les polices PDF standard couvrent le français. Un caractère d'une autre écriture perd son signe."""
    def letter(char):
        try:
            char.encode('cp1252')
            return char
        except UnicodeEncodeError:
            return unicodedata.normalize('NFKD', char).encode('ascii', 'ignore').decode()
    return ' '.join(''.join(map(letter, unicodedata.normalize('NFC', str(value or '')))).split())


def wrap(value, width, font, size):
    lines = ['']
    for word in re.findall(r'[^\s-]+-?|-', value):
        joined = lines[-1] + ('' if not lines[-1] or lines[-1].endswith('-') else ' ') + word
        if lines[-1] and stringWidth(joined, font, size) > width:
            lines.append(word)
        else:
            lines[-1] = joined
    return lines


def fit(value, width, most, size, smallest, font=BOLD):
    """Réduire puis couper : le texte ne sort jamais de sa zone (largeur en mm)."""
    value, width = printable(value), width * mm
    while True:
        lines = wrap(value, width, font, size)
        if len(lines) <= most and all(stringWidth(line, font, size) <= width for line in lines):
            return size, lines
        if size <= smallest:
            break
        size -= .5
    lines = lines[:most - 1] + [' '.join(lines[most - 1:]).replace('- ', '-')]
    for index, line in enumerate(lines):
        if stringWidth(line, font, size) > width:
            while line and stringWidth(line + '…', font, size) > width:
                line = line[:-1]
            lines[index] = line.rstrip() + '…'
    return size, lines


def contact(school):
    """(téléphones, adresse) de la page Configuration, vides s'ils ne sont pas saisis."""
    config = SchoolConfiguration.objects.filter(institute=school).defer('logo_png').first()
    if not config:
        return [], ''
    return (list(filter(None, (config.telephone, config.secondaire))),
            ', '.join(filter(None, (config.adresse, config.commune, config.ville))))


class Design:
    """Identité de l'école, lue une seule fois pour toutes les cartes."""

    def __init__(self, school):
        self.name = school.name
        self.logo = None
        try:
            if school.logo:
                with school.logo.open('rb') as stream:
                    data = stream.read(5_000_001)
                self.logo = ImageReader(BytesIO(data))
                self.logo.getRGBData()
        except (OSError, ValueError, SyntaxError):
            self.logo = None
        chosen = FinancialDocumentTemplate.objects.filter(institute=school).order_by('-is_default', 'pk').values_list(
            'primary_color', flat=True).first() or ''
        self.color = chosen if re.fullmatch(r'#[0-9A-Fa-f]{6}', chosen) else '#163A50'
        red, green, blue = (int(self.color[i:i + 2], 16) for i in (1, 3, 5))
        self.on_color = INK if red * .299 + green * .587 + blue * .114 > 150 else '#FFFFFF'
        self.phones, self.address = contact(school)


class Card:
    """Dessin d'une face, en millimètres depuis le coin supérieur gauche de la carte."""

    def __init__(self, pdf, design, left=0, bottom=0):
        self.pdf, self.design, self.left, self.bottom = pdf, design, left, bottom

    def __enter__(self):
        self.pdf.saveState()
        self.pdf.translate(self.left * mm, self.bottom * mm)
        return self

    def __exit__(self, *_):
        self.pdf.restoreState()

    def box(self, x, y, w, h, color, stroke=None, radius=0):
        self.pdf.setFillColor(HexColor(color))
        if stroke:
            self.pdf.setStrokeColor(HexColor(stroke))
            self.pdf.setLineWidth(.5)
        self.pdf.roundRect(x * mm, (H - y - h) * mm, w * mm, h * mm, radius * mm, stroke=int(bool(stroke)), fill=1)

    def text(self, x, y, value, size, font=PLAIN, color=INK, align='left'):
        self.pdf.setFont(font, size)
        self.pdf.setFillColor(HexColor(color))
        draw = {'left': self.pdf.drawString, 'center': self.pdf.drawCentredString, 'right': self.pdf.drawRightString}
        draw[align](x * mm, (H - y) * mm, value)

    def block(self, x, y, width, value, most, size, smallest, font=PLAIN, color=INK, align='left'):
        """Écrire sur plusieurs lignes et renvoyer le bas du bloc."""
        size, lines = fit(value, width, most, size, smallest, font)
        step = size * 1.16 / mm
        for index, line in enumerate(lines):
            self.text(x, y + size * .76 / mm + index * step, line, size, font, color, align)
        return y + len(lines) * step

    def picture(self, image, x, y, w, h):
        self.pdf.drawImage(image, x * mm, (H - y - h) * mm, w * mm, h * mm, preserveAspectRatio=True,
                           anchor='c', mask='auto')

    def qr(self, value, x, y, side):
        """Modules tracés en noir pur, nets à toutes les résolutions. La marge blanche est comprise."""
        code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
        code.add_data(value)
        code.make(fit=True)
        rows = code.get_matrix()
        unit = side / len(rows)
        self.box(x, y, side, side, '#FFFFFF')
        self.pdf.setFillColorRGB(0, 0, 0)
        path = self.pdf.beginPath()
        for line, row in enumerate(rows):
            start = None
            for column, dark in enumerate([*row, False]):
                if dark and start is None:
                    start = column
                elif not dark and start is not None:
                    path.rect((x + start * unit) * mm, (H - y - (line + 1) * unit) * mm,
                              (column - start) * unit * mm, unit * mm)
                    start = None
        self.pdf.drawPath(path, stroke=0, fill=1)

    def front(self, person, photo, year):
        design, tone = self.design, COLORS[person.category]
        self.box(0, 0, W, H, '#FFFFFF')
        self.box(0, 0, W, 12.5, design.color)
        left = 4
        if design.logo:
            self.box(3.5, 1.5, 9.5, 9.5, '#FFFFFF', radius=1)
            self.picture(design.logo, 4, 2, 8.5, 8.5)
            left = 15.5
        size, lines = fit(design.name, W - left - 4, 2, 10.5, 6.5)
        height = len(lines) * size * 1.16 / mm
        self.block(left, (12.5 - height) / 2, W - left - 4, design.name, 2, size, size, BOLD, design.on_color)

        if photo:
            self.picture(ImageReader(BytesIO(photo)), 4, 15.2, 22, 28)
        else:
            self.box(4, 15.2, 22, 28, '#EDF1F5', LINE)
            initials = ''.join(word[0] for word in printable(person.name).split()[:2]).upper()
            self.text(15, 31.2, initials, 20, BOLD, MUTED, 'center')

        y = self.block(30, 15.2, W - 34, person.name, 3, 12, 8, BOLD)
        y = self.block(30, y + 1.2, W - 34, person.label, 2 if y < 27 else 1, 10, 6.5, BOLD, tone)
        self.text(30, 38.6, f'Année scolaire {printable(year)}', 8, color=MUTED)
        self.text(30, 42.8, f'N° {person.card.number}', 9, BOLD)

        self.box(0, 46.2, W, H - 46.2, tone)
        self.text(W / 2, 51.3, ONE[person.category].upper(), 11, BOLD, '#FFFFFF', 'center')

    def back(self, person):
        design, tone, card = self.design, COLORS[person.category], person.card
        self.box(0, 0, W, H, '#FFFFFF')
        self.box(0, 0, W, 3, tone)
        self.qr(card.token, 2, 8, 32)
        self.text(18, 43.5, f'N° {card.number}', 9, BOLD, align='center')
        x, width = 36, W - 39
        y = self.block(x, 6, width, 'Présentez ce code à l’entrée.', 1, 8, 7)
        if card.valid_until:
            y = self.block(x, y + .8, width, f'Valable jusqu’au {card.valid_until:%d/%m/%Y}', 1, 8.5, 7, BOLD)
        y = self.block(x, y + 2, width, 'En cas de perte', 1, 8.5, 8, BOLD, tone)
        y = self.block(x, y + .3, width, 'Prévenez l’école sans attendre : la carte sera bloquée.', 2, 7.5, 6.5)
        y = self.block(x, y + 1.8, width, 'Carte trouvée ? Merci de la rapporter à :', 1, 7.5, 6)
        y = self.block(x, y + .4, width, design.name, 2, 7.5, 5.5, BOLD)
        if design.address:
            y = self.block(x, y + .3, width, design.address, 2, 7, 5.5)
        for phone in design.phones:
            y = self.block(x, y + .3, width, 'Tél. ' + phone, 1, 7.5, 6, BOLD)
        self.box(0, H - 3, W, 3, design.color)


def marks(pdf):
    """Repères de coupe dans les marges, dans le prolongement des bords de chaque carte."""
    pdf.setStrokeColorRGB(0, 0, 0)
    pdf.setLineWidth(.25)
    for column in range(COLUMNS):
        for x in (LEFT + column * (W + GAP_X), LEFT + column * (W + GAP_X) + W):
            pdf.line(x * mm, 2 * mm, x * mm, (TOP - 1.5) * mm)
            pdf.line(x * mm, (PAGE_H - 2) * mm, x * mm, (PAGE_H - TOP + 1.5) * mm)
    for row in range(ROWS):
        for y in (TOP + row * (H + GAP_Y), TOP + row * (H + GAP_Y) + H):
            pdf.line(5 * mm, y * mm, (LEFT - 1.5) * mm, y * mm)
            pdf.line((PAGE_W - LEFT + 1.5) * mm, y * mm, (PAGE_W - 5) * mm, y * mm)


def spot(index, mirrored=False):
    """Coin inférieur gauche d'une carte sur la planche. Au verso, les colonnes s'inversent."""
    row, column = divmod(index, COLUMNS)
    if mirrored:
        column = COLUMNS - 1 - column
    return LEFT + column * (W + GAP_X), PAGE_H - TOP - H - row * (H + GAP_Y)


def document(school, people, photos, year, sheet=False):
    output = BytesIO()
    pdf = Canvas(output, pagesize=(PAGE_W * mm, PAGE_H * mm) if sheet else (W * mm, H * mm), pageCompression=1)
    pdf.setTitle('Cartes d’accès')
    design = Design(school)
    if not sheet:
        for person in people:
            with Card(pdf, design) as card:
                card.front(person, photos.get(person.key), year)
            pdf.showPage()
            with Card(pdf, design) as card:
                card.back(person)
            pdf.showPage()
    else:
        size = COLUMNS * ROWS
        for start in range(0, len(people), size):
            group = people[start:start + size]
            for index, person in enumerate(group):
                with Card(pdf, design, *spot(index)) as card:
                    card.front(person, photos.get(person.key), year)
            marks(pdf)
            pdf.showPage()
            for index, person in enumerate(group):
                with Card(pdf, design, *spot(index, mirrored=True)) as card:
                    card.back(person)
            marks(pdf)
            pdf.showPage()
    pdf.save()
    return output.getvalue()
