"""Superposition des réponses sur les PDF de la DESPS. Les originaux ne sont pas modifiés.

Positions en points, mesurées depuis le haut de la page. (clé, page, x1, x2, ligne de base)
"""
from io import BytesIO
from pathlib import Path
from unicodedata import combining, normalize

from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

FOLDER = Path(__file__).parent / 'formulaires_desps'
pdfmetrics.registerFont(TTFont('Formulaire', 'Vera.ttf'))
MIN_SIZE, MIN_WIDTH = 6.5, .7  # en dessous, le texte n'est plus lisible une fois imprimé
YEARS = range(2017, 2027)  # lignes imprimées sur le cursus 2026-2027

TEXT = {
    'immatriculation': [
        # Lettre au ministre
        ('nom', 3, 104, 262, 123), ('prenoms', 3, 125, 264, 144), ('jour', 3, 120, 161, 164), ('mois', 3, 167, 199, 164),
        ('an', 3, 203, 282, 164), ('lieu', 3, 81, 256, 185), ('age', 3, 101, 132, 205), ('contact', 3, 231, 361, 226),
        ('eleve', 3, 72, 466, 436), ('jour', 3, 71, 93, 461), ('mois', 3, 97, 118, 461), ('an', 3, 122, 168, 461),
        ('lieu', 3, 181, 377, 461), ('fait_a', 3, 305, 427, 662),
        # Fiche de demande
        ('drena', 4, 107, 237, 172), ('ddena', 4, 328, 461, 171), ('etablissement', 4, 99, 378, 183),
        ('code', 4, 418, 476, 183), ('niveau', 4, 66, 102, 194), ('serie', 4, 266, 300, 194), ('classe', 4, 378, 474, 194),
        ('lieu', 4, 93, 177, 355), ('ville_naissance', 4, 299, 413, 355), ('pays_naissance', 4, 451, 553, 355),
        ('acte_lieu', 4, 131, 264, 390), ('acte_numero', 4, 364, 423, 390), ('acte_date', 4, 498, 557, 390),
        ('nationalite', 4, 94, 271, 431), ('pere', 4, 143, 556, 450.5), ('mere', 4, 149, 557, 470.5),
        ('contact', 4, 220, 558, 489), ('pays_precedent', 4, 204, 568, 551), ('precedent', 4, 224, 397, 563),
        ('niveau_precedent', 4, 442, 495, 563), ('serie_precedente', 4, 534, 556, 563), ('lv2_autre', 4, 434, 550, 652),
        ('fait_a', 4, 356, 440, 690),
        # Cursus scolaire
        ('nom', 5, 158, 545, 229), ('prenoms', 5, 176, 545, 250), ('date_lieu', 5, 255, 545, 270.5), ('contact', 5, 180, 545, 291),
        ('fait_a', 5, 273, 405, 655),
    ],
    'renoncement': [
        ('demandeur', 0, 183, 552, 144), ('contact', 0, 77, 200, 170), ('piece', 0, 476, 552, 170), ('lien', 0, 295, 429, 197),
        ('eleve', 0, 161, 553, 232), ('origine', 0, 37, 552, 467), ('code_origine', 0, 192, 306, 495),
        ('niveau', 0, 394, 465, 495), ('dfa', 0, 502, 546, 495), ('accueil', 0, 243, 554, 522), ('fait_a', 0, 206, 305, 663),
    ],
    'seconde': [
        ('demandeur', 0, 190, 551, 138), ('profession', 0, 89, 456, 151), ('cni', 0, 71, 421, 164), ('contact', 0, 77, 210, 176),
        ('nom', 0, 111, 552, 201), ('prenoms', 0, 137, 553, 227), ('precedent', 0, 231, 507, 290),
        ('niveau_precedent', 0, 539, 575, 290), ('mo', 0, 446, 508, 318.5), ('accueil', 0, 309, 547, 352),
        ('code_accueil', 0, 113, 213, 375), ('serie', 0, 250, 308, 375), ('fait_a', 0, 206, 314, 428),
    ],
}


def _row(start, step, count):
    return [(start + i * step, start + (i + 1) * step) for i in range(count)]


# Une lettre par case : (clé, page, cases, ligne de base).
CELLS = {
    'immatriculation': [
        ('numero', 4, _row(163.9, 14.4, 6) + _row(255.9, 14.45, 6), 235), ('nom', 4, _row(80.9, 14.39, 25), 260.5),
        ('prenoms', 4, _row(93.4, 14.37, 31), 285.5), ('jour', 4, _row(198.8, 13.6, 2), 311),
        ('mois', 4, _row(264, 13.75, 2), 311), ('an', 4, _row(334.2, 13.75, 4), 311), ('cp1', 4, _row(151.8, 14.3, 4), 519),
    ],
    'renoncement': [
        ('matricule', 0, _row(89.5, 24.8, 2) + _row(149.8, 24.87, 6) + _row(305.5, 24.7, 1), 258),
        ('annee_debut', 0, _row(188.5, 24.85, 2), 389.5), ('annee_fin', 0, _row(302.5, 24.75, 2), 389.5),
        ('code_accueil', 0, _row(233.8, 24.87, 6), 540.5),
    ],
    'seconde': [('matricule', 0, _row(94.4, 24.75, 2) + _row(151.2, 24.77, 6) + _row(309.1, 24.8, 1), 253)],
}
# Croix : clé → page, {valeur: centre de la case}
MARKS = {
    'immatriculation': {
        'genre': (4, {'M': (123, 406.5), 'F': (188, 406.5)}),
        'redoublant': (4, {'oui': (179.8, 584.5), 'non': (222.6, 584.5)}),
        'redoublees': (4, {'6ème': (190.7, 606.5), '5ème': (232.9, 606), '4ème': (281.6, 605.5), '3ème': (327, 605.5),
                           '2nde': (379.6, 602.5), '1ère': (419.8, 603)}),
        'bepc': (4, {'oui': (177.2, 628), 'non': (239, 628)}),
        'lv2': (4, {'Aucune': (178.5, 648), 'Allemand': (261.3, 647.5), 'Espagnol': (328.5, 647.5), 'Autre': (378.8, 647)}),
        'epreuve': (4, {'apte': (163, 671.5), 'inapte': (223, 671)}),
    },
    'renoncement': {'pieces': (0, {'bulletin': (89, 583), 'cni': (311.6, 584.5), 'releve': (87.7, 612)})},
    'seconde': {},
}
COLUMNS = [('niveau', 155.9, 212.4), ('etablissement', 212.4, 333.1), ('tutelle', 333.1, 425.4),
           ('moyenne', 425.4, 474.9), ('ville', 474.9, 545.9)]


class Unprintable(Exception):
    def __init__(self, errors):
        super().__init__(errors)
        self.errors = errors


def _font(text):
    """Police et texte imprimables. Un caractère sans dessin est refusé, jamais remplacé par un carré."""
    text = normalize('NFC', ' '.join(str(text).split())).replace('ʼ', '’')
    try:
        text.encode('cp1252')
        return 'Helvetica', text
    except UnicodeEncodeError:
        glyphs = pdfmetrics.getFont('Formulaire').face.charToGlyph
        text = ''.join(c if ord(c) in glyphs else ''.join(x for x in normalize('NFD', c) if not combining(x)) for c in text)
        missing = next((c for c in text if ord(c) not in glyphs), None)
        if missing:
            raise ValueError(f'Le caractère « {missing} » ne peut pas être imprimé.')
        return 'Formulaire', text


def _fit(pdf, text, x1, x2, y, size=10, center=False):
    font, text = _font(text)
    room, width = x2 - x1, pdfmetrics.stringWidth(text, font, 1)
    size = max(MIN_SIZE, min(size, room / width)) if width else size
    scale = min(1, room / (width * size)) if width else 1
    if scale < MIN_WIDTH:
        raise ValueError('Ce texte est trop long pour l’emplacement du formulaire. Abrégez-le.')
    line = pdf.beginText(x1 + (room - width * size * scale) / 2 if center else x1, y)
    line.setFont(font, size)
    line.setHorizScale(scale * 100)
    line.textOut(text)
    pdf.drawText(line)


def _cell(pdf, text, x1, x2, top):
    """Cellule du cursus : une ligne, ou deux petites si le nom est long."""
    font, clean = _font(text)
    if pdfmetrics.stringWidth(clean, font, 7.5) > x2 - x1:
        lines = simpleSplit(clean, font, 6.5, x2 - x1)
        if len(lines) == 2:
            for i, value in enumerate(lines):
                _fit(pdf, value, x1, x2, top - 8 - i * 7.5, 6.5, True)
            return
    _fit(pdf, text, x1, x2, top - 13, 9, True)


def fill(slug, data, pages, title, subject):
    """Remplit les pages demandées. Lève Unprintable({clé: message}) plutôt que de couper un texte."""
    reader = PdfReader(FOLDER / f'{slug}.pdf')
    writer = PdfWriter()
    errors = {}
    for number in pages:
        page = reader.pages[number]
        height = float(page.mediabox.height)
        buffer = BytesIO()
        pdf = Canvas(buffer, pagesize=(float(page.mediabox.width), height))
        pdf.setFillColorRGB(.03, .12, .4)

        def attempt(key, draw, *args):
            try:
                draw(pdf, *args)
            except ValueError as error:
                errors.setdefault(key, str(error))

        for key, where, x1, x2, y in TEXT[slug]:
            if where == number and data.get(key):
                attempt(key, _fit, data[key], x1, x2, height - y + 1)
        for key, where, boxes, y in CELLS[slug]:
            value = str(data.get(key) or '')
            if where != number or not value:
                continue
            if len(normalize('NFC', value)) > len(boxes):
                if key in ('nom', 'prenoms'):
                    # Trop de lettres pour les cases : le texte entier est écrit juste au-dessus.
                    attempt(key, _fit, value, boxes[0][0], boxes[-1][1], height - y + 12.8, 8.5)
                else:
                    errors.setdefault(key, f'Le formulaire n’a que {len(boxes)} cases. Corrigez ou laissez vide.')
                continue
            for letter, (x1, x2) in zip(normalize('NFC', value), boxes):
                if letter.strip():
                    attempt(key, _fit, letter, x1 + 1, x2 - 1, height - y, 11, True)
        for key, (where, options) in MARKS[slug].items():
            chosen = data.get(key) or []
            for value in ([chosen] if isinstance(chosen, str) else chosen):
                if where == number and value in options:
                    x, y = options[value]
                    pdf.setFont('Helvetica-Bold', 12)
                    pdf.drawCentredString(x, height - y - 4.3, 'X')
        if slug == 'immatriculation' and number == 5:
            for i, year in enumerate(YEARS):
                top = height - 386.2 - i * 19.48
                if (data.get(f'cursus_{year}_niveau') or '').strip().upper() == 'INTERRUPTION':
                    # Consigne imprimée sur le modèle : écrire INTERRUPTION sur toute la ligne.
                    _fit(pdf, 'I N T E R R U P T I O N', 160, 542, top - 13, 9, True)
                    continue
                for column, x1, x2 in COLUMNS:
                    key = f'cursus_{year}_{column}'
                    if data.get(key):
                        attempt(key, _cell, data[key], x1 + 2, x2 - 2, top)
        pdf.showPage()
        pdf.save()
        buffer.seek(0)
        page.merge_page(PdfReader(buffer).pages[0])
        writer.add_page(page)
    if errors:
        raise Unprintable(errors)
    writer.add_metadata({'/Title': title, '/Subject': subject})
    result = BytesIO()
    writer.write(result)
    return result.getvalue()
