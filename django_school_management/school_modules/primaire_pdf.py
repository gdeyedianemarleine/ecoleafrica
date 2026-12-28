"""Bulletin de composition et livret annuel du primaire, dessinés avec la feuille des bulletins."""
from io import BytesIO

from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen.canvas import Canvas

from .quarter_pdf import HEIGHT, Sheet, number

LEFT, RIGHT = 35, 560
BOTTOM = 700


def _header(sheet, item, student, title, subtitle):
    c = sheet.cell
    pupil = student.admission_student
    sheet.picture(sheet.school.logo, LEFT, 28, 46, 46)
    c(90, 380, 30, 18, sheet.school.name.upper(), True, 'left', 13, 0)
    c(390, RIGHT, 30, 14, f'Année scolaire {student.ac_session}', True, 'right', 10, 0)
    c(LEFT, RIGHT, 86, 22, title, True, size=14, shade=.93)
    c(LEFT, RIGHT, 108, 18, subtitle, True, size=11)
    c(LEFT, RIGHT, 134, 62)
    born = pupil.date_of_birth.strftime('%d/%m/%Y') if pupil.date_of_birth else '—'
    c(LEFT+4, 490, 138, 18, 'Nom : '+pupil.name.upper(), True, 'left', 12, 0)
    c(LEFT+4, 250, 158, 16, f"Matricule : {student.registration_number or '—'}", False, 'left', 10, 0)
    c(250, 490, 158, 16, f'Date de naissance : {born}', False, 'left', 10, 0)
    c(LEFT+4, 250, 175, 16, f'Classe : {item.label}', True, 'left', 10, 0)
    c(250, 490, 175, 16, f"Maître ou maîtresse : {item.teacher or '—'}", False, 'left', 10, 0)
    if sheet.photos:
        sheet.picture(pupil.photo, 508, 137, 46, 56)
    return 208


def _signatures(sheet, y):
    width = (RIGHT-LEFT)/3
    for i, title in enumerate(['Le parent ou tuteur', 'Le maître ou la maîtresse', 'La direction']):
        sheet.cell(LEFT+i*width, LEFT+(i+1)*width, y, 16, title, True, border=0)
        sheet.cell(LEFT+i*width, LEFT+(i+1)*width, y, 74)


def _row(sheet, edges, y, height, values, bold=False, shade=None):
    for i, value in enumerate(values):
        sheet.cell(edges[i], edges[i+1], y, height, value, bold, 'left' if i < 1 else 'center', 10, shade=shade)
    return y+height


def _rank(line):
    return f"{line['rank']} / {line['ranked']}" if line['rank'] else 'Non classé'


def composition_document(space, item, composition, cards):
    output = BytesIO()
    pdf = Canvas(output, pagesize=(595, HEIGHT))
    pdf.setTitle(f'{item.label} — {composition.title}')
    sheet = Sheet(pdf, space, None)
    subjects = list(composition.subjects.all())
    title = 'BILAN DU PRÉSCOLAIRE' if composition.preschool else 'BULLETIN DE COMPOSITION'
    subtitle = f'{composition.title} · {composition.held_on:%d/%m/%Y}'
    if not composition.published_at:
        subtitle += ' · PROVISOIRE'
    draw = _appraisals if composition.preschool else _marks
    for card in cards:
        y = _header(sheet, item, card['student'], title, subtitle)
        y = draw(sheet, item, card, subjects, y, (title, subtitle))
        _signatures(sheet, max(y+14, BOTTOM))
        pdf.showPage()
    pdf.save()
    return output.getvalue()


def _marks(sheet, item, card, subjects, y, _):
    edges = [LEFT, 360, 460, RIGHT]
    y = _row(sheet, edges, y, 22, ['Matière', 'Note', 'Barème'], True, .93)
    height = min(20, 380/len(subjects))
    for subject in subjects:
        mark = card['marks'].get(subject.pk)
        value = 'Non saisie' if not mark else 'Dispensé' if mark.score is None else number(mark.score).replace('.', ',')
        y = _row(sheet, edges, y, height, [subject.name, value, subject.scale])
    line = card['result']
    if line['average'] is None:
        return _row(sheet, [LEFT, RIGHT], y+8, 24, ['Résultat non calculé : notes incomplètes ou élève dispensé.'], True)
    y = _row(sheet, edges, y, 22, ['TOTAL', number(line['total']).replace('.', ','), line['scale']], True, .93)+8
    third = (RIGHT-LEFT)/3
    for i, (label, value) in enumerate([
            ('Moyenne', f"{line['average']:.2f} / 10"), ('Rang', _rank(line)),
            ('Moyenne de la classe', f"{line['mean']:.2f} / 10")]):
        left = LEFT+i*third
        sheet.cell(left, left+third, y, 16, label, True, border=0)
        sheet.cell(left, left+third, y+16, 20, value.replace('.', ','), True, size=13, border=0)
        sheet.cell(left, left+third, y, 38)
    return y+38


def _appraisals(sheet, item, card, subjects, y, titles):
    edges = [LEFT, 215, RIGHT]
    y = _row(sheet, edges, y, 22, ['Domaine', 'Appréciation'], True, .93)
    for subject in subjects:
        mark = card['marks'].get(subject.pk)
        lines = simpleSplit(mark.comment if mark else '—', 'Helvetica', 10, RIGHT-215-12)
        height = max(24, 13*len(lines)+8)
        if y+height > BOTTOM-10:
            sheet.pdf.showPage()
            y = _row(sheet, edges, _header(sheet, item, card['student'], *titles), 22,
                     ['Domaine (suite)', 'Appréciation'], True, .93)
        sheet.cell(LEFT, 215, y, height, '\n'.join(simpleSplit(subject.name, 'Helvetica-Bold', 10, 170)), True, 'left', 10)
        sheet.cell(215, RIGHT, y, height, '\n'.join(lines), False, 'left', 10)
        y += height
    return y


def booklet_document(space, item, rows):
    output = BytesIO()
    pdf = Canvas(output, pagesize=(595, HEIGHT))
    pdf.setTitle(f'Livret annuel — {item.label}')
    sheet = Sheet(pdf, space, None)
    states = {'absent': 'Absent', 'incomplet': 'Notes incomplètes', 'dispense': 'Dispensé'}
    for row in rows:
        y = _header(sheet, item, row['student'], 'LIVRET ANNUEL', 'Résultats des compositions')
        edges = [LEFT, 320, 440, RIGHT]
        y = _row(sheet, edges, y, 22, ['Composition', 'Total', 'Moyenne / 10'], True, .93)
        for composition, line in row['taken']:
            done = line['average'] is not None
            y = _row(sheet, edges, y, 20, [
                composition.title,
                f"{number(line['total'])} / {line['scale']}".replace('.', ',') if done else '—',
                f"{line['average']:.2f}".replace('.', ',') if done else states[line['state']]])
        y += 10
        mean = lambda value: '—' if value is None else f'{value:.2f} / 10'.replace('.', ',')
        record = row['record']
        official = row['official'] is not None
        mga = row['official'] if official else row['mga']
        for label, value in [
                ('Moyenne des compositions mensuelles', mean(row['monthly'])),
                ('Composition de passage', mean(row['passage'])),
                ('Moyenne générale annuelle (MGA)', mean(mga) if mga is not None else row['reason']),
                ('Rang annuel', _rank(row))]:
            y = _row(sheet, [LEFT, 320, RIGHT], y, 22, [label, value], True)
        sheet.cell(LEFT, RIGHT, y, 18, 'MGA = (moyenne des compositions mensuelles + 2 × composition de passage) / 3. '
                   'Circulaire n°3027 du 11/09/2026.', size=8, border=0, align='left')
        decision = record.get_council_decision_display() if official and record.council_closed else 'En attente de validation'
        sheet.cell(LEFT, RIGHT, y+26, 18, 'Décision de fin d’année', True, shade=.93)
        sheet.cell(LEFT, RIGHT, y+44, 28, decision, True, size=12)
        _signatures(sheet, BOTTOM)
        pdf.showPage()
    pdf.save()
    return output.getvalue()
