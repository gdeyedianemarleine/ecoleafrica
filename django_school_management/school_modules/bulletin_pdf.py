"""Page A4 en points PDF, coordonnées depuis le haut de la feuille."""
from io import BytesIO

from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

WIDTH, HEIGHT = 595.28, 841.89
LEFT = 25.51
RIGHT = WIDTH - LEFT
INK, BLUE, PALE, GRID = '#142C44', '#174264', '#EAF1F6', '#9AABBB'


def number(value):
    return '—' if value is None else f'{value:.2f}'.replace('.', ',')


def portrait(pdf, photo):
    if not photo:
        return
    try:
        with photo.open('rb') as stream:
            data = stream.read(2_000_001)
        if len(data) <= 2_000_000:
            pdf.drawImage(ImageReader(BytesIO(data)), RIGHT-53, HEIGHT-150, 51, 62,
                          preserveAspectRatio=True, anchor='c', mask='auto')
    except (OSError, ValueError, KeyError):
        # Une photo absente du stockage ne bloque pas la liasse.
        return


def draw_page(pdf, space, card, label, rows, part, pages):
    def box(x, top, w, h, fill=None):
        pdf.setStrokeColor(HexColor(GRID))
        if fill:
            pdf.setFillColor(HexColor(fill))
        pdf.rect(x, HEIGHT-top-h, w, h, stroke=int(not fill), fill=int(bool(fill)))

    def line(x, top, end, bottom):
        pdf.setStrokeColor(HexColor(GRID))
        pdf.line(x, HEIGHT-top, end, HEIGHT-bottom)

    def text(x, top, w, value, size=10, bold=False, align='left', color=INK):
        value = ' '.join(str(value).split())
        font = 'Helvetica-Bold' if bold else 'Helvetica'
        width = pdf.stringWidth(value, font, size)
        if width > w:
            size = max(7, size*w/width)
            if pdf.stringWidth(value, font, size) > w:
                while value and pdf.stringWidth(value+'…', font, size) > w:
                    value = value[:-1]
                value += '…'
        pdf.setFont(font, size)
        pdf.setFillColor(HexColor(color))
        draw = {'left': pdf.drawString, 'center': pdf.drawCentredString, 'right': pdf.drawRightString}
        draw[align](x + {'left': 0, 'center': w/2, 'right': w}[align], HEIGHT-top, value)

    pdf.setLineWidth(.57)
    annual = card.get('annual', False)
    st = card['student']
    pupil = st.admission_student
    full = RIGHT-LEFT
    text(LEFT, 34, 369, space.school.name.upper(), 13, True, color=BLUE)
    text(RIGHT-165, 34, 165, f'Année scolaire {st.ac_session or "—"}', 10, True, 'right')
    box(LEFT, 45, full, 30, BLUE)
    text(LEFT+9, 65, 330, 'BULLETIN DE NOTES', 14, True, color='#FFFFFF')
    text(RIGHT-189, 65, 180, label.upper(), 12, True, 'right', '#FFFFFF')
    box(LEFT, 86, full, 66)
    line(RIGHT-55, 86, RIGHT-55, 152)
    text(LEFT+9, 103, 465, pupil.name.upper(), 12, True)
    text(LEFT+9, 122, 188, f'Matricule : {st.registration_number or st.temporary_id or "—"}')
    text(229, 122, 178, 'Naissance : ' + (pupil.date_of_birth.strftime('%d/%m/%Y') if pupil.date_of_birth else '—'))
    text(413, 122, 95, f'Sexe : {pupil.gender or "—"}')
    text(LEFT+9, 141, 188, 'Classe : ' + card['classroom'], bold=True)
    text(229, 141, 178, f"Effectif : {card['size']}")
    text(413, 141, 95, f"N° : {st.roll or '—'}")
    if 'photos' not in space.denied:
        portrait(pdf, pupil.photo)

    cols = [LEFT, 166, 221, 263, 323, 365, RIGHT]
    headers = ['DISCIPLINE', 'MOY. / 20', 'COEF.', 'POINTS', 'RANG', 'ENSEIGNANT']
    if annual:
        cols = [LEFT, 206, 270, 334, 398, 465, RIGHT]
        headers = ['DISCIPLINE', 'T1 / 20', 'T2 / 20', 'T3 / 20', 'COEF.', 'ANNÉE / 20']
    left_columns = (0,) if annual else (0, 5)
    box(LEFT, 164, full, 23, BLUE)
    for i, title in enumerate(headers):
        text(cols[i]+5, 179, cols[i+1]-cols[i]-10, title, 9, True,
             'left' if i in left_columns else 'center', '#FFFFFF')
    count = max(14, len(rows))
    height = 322/count
    for n in range(count):
        y = 187+n*height
        if n % 2 == 0:
            box(LEFT, y, full, height, '#F2F6F9')
        line(LEFT, y+height, RIGHT, y+height)
        if n < len(rows):
            for i, value in enumerate(rows[n]):
                text(cols[i]+5, y+height/2+3.3, cols[i+1]-cols[i]-10, value,
                     10, i == (5 if annual else 1), 'left' if i in left_columns else 'center')
    for x in cols:
        line(x, 187, x, 509)
    if not rows:
        text(LEFT+5, 202, 130, 'Aucune note saisie', 10, True)
    if part < pages:
        text(LEFT, 532, full, 'Suite des disciplines sur la page suivante', 10, True)
    else:
        box(LEFT, 509, full, 23, PALE)
        if annual:
            text(LEFT+5, 524, 172, 'MOYENNES TRIMESTRIELLES', 10, True)
            for i, mark in enumerate(card['terms'], 1):
                text(cols[i], 524, cols[i+1]-cols[i], number(mark), 10, True, 'center')
        else:
            text(LEFT+5, 524, 175, 'TOTAL PONDÉRÉ', 10, True)
            for i, field in ((2, 'total_coeffs'), (3, 'total_weighted')):
                text(cols[i], 524, cols[i+1]-cols[i], number(card[field]), 10, True, 'center')
        for i, (title, value) in enumerate([
            ('MOYENNE ANNUELLE' if annual else 'MOYENNE TRIMESTRIELLE',
             'Incomplet' if annual and card['average'] is None else number(card['average'])+' / 20'),
            ('RANG ANNUEL' if annual else 'RANG DANS LA CLASSE', f"{card['rank']} / {card['ranked']}" if card['rank'] else 'Non classé'),
            ('MOYENNE DE CLASSE', number(card['mean'])+' / 20'),
        ]):
            x = LEFT+i*full/3
            box(x, 543, full/3, 47)
            text(x+4, 558, full/3-8, title, 8.5, True, 'center', BLUE)
            text(x+4, 581, full/3-8, value, 15, True, 'center')
        if annual:
            absences = '    '.join(f'T{i} : {h} h' if h is not None else f'T{i} : —'
                                   for i, h in enumerate(card['annual_absences'], 1))
            text(LEFT, 608, 340, 'Absences    '+absences)
            text(390, 608, RIGHT-390, f"Élèves classés : {card['ranked']} / {card['size']}", align='right')
            box(LEFT, 618, full, 57)
            text(LEFT+7, 634, full-14, 'DÉCISION DU CONSEIL DE CLASSE', 9, True, color=BLUE)
            text(LEFT+7, 651, full-14, card['decision'], 11, True)
            note = 'Moyenne annuelle corrigée officiellement.' if card['corrected'] else (
                'Trois moyennes sont requises pour le classement.' if card['average'] is None
                else 'Moyenne annuelle validée par l’établissement.' if card['published']
                else 'Moyenne annuelle = (T1 + 2 × T2 + 2 × T3) / 5.' if card['weighted']
                else 'Moyenne annuelle = (T1 + T2 + T3) / 3.')
            text(LEFT+7, 666, full-14, note, 9)
        else:
            hours = card['absence_hours']
            text(LEFT, 608, 170, f"Absences : {hours} h" if hours is not None else 'Absences : —')
            text(203, 608, 184, 'Conduite : '+number(card['conduct_score'])+' / 20')
            text(390, 608, RIGHT-390, f"Élèves classés : {card['ranked']} / {card['size']}", align='right')
            box(LEFT, 618, full, 57)
            text(LEFT+7, 634, full-14, 'Appréciation de conduite : '+(card['appreciation'] or '—'))
            text(LEFT+7, 652, full-14, 'Avis du conseil de classe', 10, True)
        pp = card['prof_principal']
        for i, title in enumerate(['Le parent ou tuteur', 'Le professeur principal', 'La direction']):
            x = LEFT+i*full/3
            box(x, 688, full/3, 96)
            text(x+4, 705, full/3-8, title, 10, True, 'center')
            if i == 1 and pp:
                text(x+4, 773, full/3-8, pp.teacher.name, 10, False, 'center')
    line(LEFT, 798, RIGHT, 798)
    text(LEFT, 812, 350, f"{card['classroom']}   /   {label}   /   {st.ac_session or '—'}", 9)
    text(RIGHT-165, 812, 165, f'École Africa   •   {part} / {pages}', 9, False, 'right')
    pdf.showPage()


def document(space, cards, label):
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=(WIDTH, HEIGHT), pageCompression=1)
    pdf.setTitle('Bulletins de notes - '+label)
    pdf.setAuthor(space.school.name)
    for card in cards:
        rows = [(g.subject.name, number(g.score_20), number(g.coeff), number(g.weighted_score),
                 g.rank, g.teacher_name) for g in card['results']]
        if card.get('annual'):
            rows = [(row[0], *(number(v) for v in row[1:])) for row in card['annual_rows']]
        elif card['counted']:
            mark = number(card['conduct_score'])
            rows.append(('Conduite', mark, '1,00', mark, '—', ''))
        pages = max(1, (len(rows)+20)//21)
        for i in range(pages):
            draw_page(pdf, space, card, label, rows[21*i:21*(i+1)], i+1, pages)
    pdf.save()
    return output.getvalue()
