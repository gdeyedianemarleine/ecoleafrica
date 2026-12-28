"""Bulletins trimestriels sur le gabarit 595 × 841 points."""
from io import BytesIO
from textwrap import fill
from unicodedata import normalize

import qrcode
from django.utils import timezone
from django.utils.crypto import salted_hmac
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from .bulletins import rounded
from .services_reinscription import normalize_level_and_serie

HEIGHT = 841
TERMS = {1: '1er', 2: '2e', 3: '3e'}


def number(value):
    return 'NC' if value is None else f'{value:.2f}'.rstrip('0').rstrip('.')


def appreciation(score):
    if score is None:
        return ''
    for limit, label in [(18, 'Excellent'), (16, 'Très Bien'), (14, 'Bien'), (12, 'Assez-Bien'),
                         (10, 'Passable'), (8, 'Insuffisant'), (6, 'Faible')]:
        if score >= limit:
            return label
    return 'Très Faible'


def group(name):
    key = normalize('NFKD', name.lower()).encode('ascii', 'ignore').decode().strip()
    for i, prefixes in enumerate([
        ('composition franc', 'expression orale', 'orthographe', 'grammaire', 'dictee', 'expression ecrite'),
        ('francais', 'histoire', 'geographie', 'anglais', 'espagnol', 'allemand', 'philo', 'latin', 'lv'),
        ('math', 'physique', 'sciences phy', 'svt', 'sciences de la vie', 'chimie', 'pct'),
        ('eps', 'arts', 'conduite', 'informatique', 'edhc'),
    ]):
        for order, prefix in enumerate(prefixes):
            if key.startswith(prefix):
                return i, order
    return 3, 99


def table_rows(card):
    annual = card['annual_summary']
    groups = [[], [], [], []]
    for g in card['results']:
        category, order = group(g.subject.name)
        annual_score = annual['subject_means'][g.subject_id] if annual else None
        groups[category].append((order, g.subject.name, g.score_20, g.coeff, g.weighted_score,
                                 g.rank, annual_score, g.teacher_name, appreciation(g.score_20)))
    if card['counted']:
        score = card['conduct_score']
        groups[3].append((2, 'Conduite', score, 1, score, None, None, '', card['appreciation'] or appreciation(score)))
    coeff = points = 0
    for idx, title in enumerate(['Bilan Français', 'BILAN LETTRES', 'BILAN SCIENCES', 'BILAN AUTRES']):
        for row in sorted(groups[idx], key=lambda r: r[0]):
            coeff += row[3]
            points += row[4]
            yield False, row[1:]
        # Le français est un sous-total des lettres, jamais un coefficient supplémentaire.
        if coeff and (idx or len(groups[0]) > 1):
            yield True, (title, rounded(points/coeff), coeff, points)
        if idx:
            coeff = points = 0
    yield True, ('TOTAUX', None, card['total_coeffs'], card['total_weighted'])


class Sheet:
    def __init__(self, pdf, space, term):
        self.pdf, self.school, self.policy = pdf, space.school, space.policy
        self.photos = 'photos' not in space.denied
        self.term = term
        campuses = list(self.school.campuses.filter(is_archived=False)[:2])
        self.campus = campuses[0] if len(campuses) == 1 else None

    def cell(self, left, right, top, height, label='', bold=False, align='center',
             size=10, border=.65, shade=None):
        p = self.pdf
        if border:
            p.setLineWidth(border)
            if shade is not None:
                p.setFillGray(shade)
            p.rect(left, HEIGHT-top-height, right-left, height, fill=int(shade is not None))
            p.setFillGray(0)
        if not label:
            return
        font = 'Helvetica-Bold' if bold else 'Helvetica'
        lines = str(label).split('\n')
        width = right-left-4
        size = min(size, height/len(lines), width/max([p.stringWidth(s, font, 1) for s in lines]+[1]))
        p.setFont(font, size)
        for i, line in enumerate(lines):
            x = {'left': left+2, 'right': right-2, 'center': (left+right)/2}[align]
            y = HEIGHT-top-height/2-size*(.34+i-(len(lines)-1)/2)
            {'center': p.drawCentredString, 'left': p.drawString, 'right': p.drawRightString}[align](x, y, line)

    def picture(self, photo, x, y, w, h):
        if not photo:
            return
        try:
            with photo.open('rb') as f:
                data = f.read(2_000_001)
            if len(data) <= 2_000_000:
                self.pdf.drawImage(ImageReader(BytesIO(data)), x, HEIGHT-y-h, w, h,
                                   preserveAspectRatio=True, mask='auto')
        except (OSError, ValueError, KeyError):
            pass

    def header(self, card):
        st = card['student']
        pupil = st.admission_student
        profile = getattr(st, 'extended_profile', None)
        y = 156 if self.term == 3 else 171
        def text(l, r, top, value, bold=False, align='center'):
            self.cell(l, r, top, 12, value, bold, align, border=0)
        text(30, 275, 8, "MINISTERE DE L'EDUCATION NATIONALE ET DE")
        text(30, 275, 19, "L'ALPHABETISATION")
        text(401, 569, 8, "REPUBLIQUE DE COTE D'IVOIRE")
        for l, r in ((30, 275), (401, 569)):
            text(l, r, 31, '.............................', True)
        text(26, 279, 54, self.school.name.upper())
        text(401, 569, 54, 'Union - Discipline - Travail')
        self.picture(self.school.logo, 29, 79, 38, 38)
        text(79, 367, 78, 'Adresse: '+(self.campus.address if self.campus else '—'), False, 'left')
        text(79, 367, 104, 'Tél: '+(self.campus.phone if self.campus else '—'), False, 'left')
        text(401, 569, 78, f'Année Scolaire : {st.ac_session}', True)
        text(401, 569, 91, 'Code: '+(self.policy.official_code or '—'))
        text(401, 569, 104, 'Statut: '+(self.policy.get_sector_display() or '—'))
        self.cell(182, 414, y-34, 32, border=1.5)
        self.cell(182, 414, y-33, 17, 'BULLETIN DE NOTES', True, size=15, border=0)
        self.cell(182, 414, y-16, 14, TERMS[self.term]+' Trimestre', True, size=12, border=0)
        self.cell(33, 562, y, 72, border=1.5)
        text(34, 504, y+2, 'Nom : '+pupil.name.upper(), True, 'left')
        if self.photos:
            self.picture(pupil.photo, 506, y+3, 52, 66)
        serie = normalize_level_and_serie(pupil.choosen_department.name)[1]
        dob = pupil.date_of_birth
        columns = [
            [('Idee', st.temporary_id or st.roll), ('Matricule', st.registration_number),
             ('Classe', card['classroom']), ('Effectif', card['size'])],
            [('Sexe', pupil.gender), ('Date de Naissance', dob.strftime('%d/%m/%Y') if dob else ''),
             ('Lieu de Naissance', profile and profile.lieu_naissance), ('Nationalité', profile and profile.nationalite)],
            [('Red', profile and ('Oui' if profile.est_redoublant else 'Non')),
             ('Statut', profile and profile.statut_affecte), ('Régime', profile and profile.regime_bourse), ('Série', serie)],
        ]
        for left, right, fields in zip([34, 159, 351], [159, 351, 505], columns):
            for i, (label, value) in enumerate(fields):
                end = left+self.pdf.stringWidth(label+' : ', 'Helvetica-Bold', 10)+4
                text(left, end, y+16+i*13.5, label+' :', True, 'left')
                text(end-3, right, y+16+i*13.5, str(value or '—'), False, 'left')
        return y+73

    def grades(self, card, rows, height):
        y = self.header(card)
        c = self.cell
        edges = [35, 154, 191, 216.5, 265, 293]
        labels = ['Disciplines', 'Moy/20', 'Coef', 'Moy*Coef', 'Rang']
        if self.term == 3:
            edges.append(322)
            labels.append('Moy.\nAnn.')
        edges.extend([448 if self.term == 3 else 420, 560])
        for i, label in enumerate(labels):
            c(edges[i], edges[i+1], y, 40, label, True, shade=.935)
        c(edges[-3], 560, y, 14, 'Professeurs', True, shade=.935)
        c(edges[-3], edges[-2], y+14, 26, 'Nom et Prénoms', True, shade=.935)
        c(edges[-2], 560, y+14, 26, 'Appréciations et\nSignature', True, shade=.935)
        y += 40
        for subtotal, row in rows:
            name, score, coeff, points = row[:4]
            values = [name, number(score) if score is not None else '', number(coeff), number(points)]
            if not subtotal:
                rank, avg, teacher, comment = row[4:]
                values.append(('1er' if rank == 1 else f'{rank}ème') if rank else '')
                if self.term == 3:
                    values.append(number(avg))
                values.extend([teacher, comment])
            shade = (.87 if name == 'TOTAUX' else .93) if subtotal and name != 'Bilan Français' else None
            for i, value in enumerate(values):
                align = 'left' if i == 0 or i >= len(edges)-3 else 'center'
                c(edges[i], edges[i+1], y, height, value, subtotal, align, shade=shade)
            if subtotal:
                c(edges[4], 560, y, height, shade=shade)
            y += height
        return y

    def summary(self, card, y):
        c = self.cell
        term = TERMS[self.term]
        annual = card['annual_summary']
        hours = card['absence_hours']
        for l, r, title in [(33, 216, 'Assiduité'), (216, 390, f'Moyenne du {term} Trimestre'),
                            (390, 562, 'Résultats de la Classe')]:
            c(l, r, y, 14, title, True, border=1.25)
        y += 14
        c(33, 130, y, 14, 'Total Heures Abs:')
        c(33, 130, y+14, 28, f'{hours}H' if hours is not None else '—')
        detail = '0H' if hours == 0 else '—'
        c(130, 216, y, 14, 'Justifiées: '+detail, align='left')
        c(130, 216, y+14, 14)
        c(130, 216, y+28, 14, 'Non justifiées: '+detail, align='left')
        rank = f"{card['rank']} / {card['ranked']}" if card['rank'] else 'Non classé'
        c(216, 390, y, 14, 'Moyenne:  '+number(card['average']), True, 'left')
        c(216, 390, y+14, 14)
        c(216, 390, y+28, 14, 'Rang:  '+rank, True, 'left')
        for i, (name, key) in enumerate([('Générale', 'mean'), ('Mini', 'low'), ('Maxi', 'high')]):
            c(390, 562, y+14*i, 14, 'Moyenne '+name+': '+number(card[key]), align='left')
        y += 43
        if self.term > 1:
            t1, t2 = annual['terms'][:2] if annual else (card['first'], card['average'])
            c(64, 532, y, 14, 'Résultats Trimestriels', True, border=1.3)
            c(64, 320, y+14, 15, 'Rappel Moyenne 1er Trimestre :  '+number(t1))
            c(320, 532, y+14, 15, 'Moyenne 2ème Trimestre :  '+number(t2))
            y += 30
        if annual:
            c(44, 552, y, 14, "Résultats de Fin d'Année", True, border=1.3)
            rank = f"{annual['rank']}/{annual['ranked']}" if annual['rank'] else 'Non classé'
            c(44, 297, y+14, 26, 'Moyenne Annuelle: '+number(annual['average'])+'\nRang Annuel: '+rank)
            c(297, 552, y+14, 26, 'Appréciation du Conseil de Classe\n'+appreciation(annual['average']))
            y += 41
        c(30, 210, y, 25, 'Mentions Conseil de Classe', border=1.3)
        c(30, 210, y+25, 14, 'Distinctions')
        c(30, 210, y+39, 21, '—')
        c(30, 210, y+60, 14, 'Sanctions')
        c(30, 210, y+74, 21, '—')
        title = "Décision de Fin d'Année" if annual else 'Appréciation du Conseil de Classe'
        c(210, 378, y, 25, title, bool(annual), border=1.3)
        c(210, 378, y+25, 35, fill(annual['decision'], 34) if annual else appreciation(card['average']), True)
        c(210, 378, y+60, 14, 'Nom, signature du Prof. principal')
        pp = card['prof_principal']
        c(210, 378, y+74, 21, pp.teacher.name if pp else '', True)
        c(378, 566, y, 25, "Nom, Signature et Cachet du Chef\nd'Etab.", border=1.3)
        c(378, 566, y+25, 70, border=1.3)
        c(378, 566, y+25, 14, timezone.now().strftime('le %d/%m/%Y'), border=0)
        c(73, 562, y+100, 12, 'Appréciations indicatives selon les moyennes, à confirmer par le conseil.',
          size=8, align='left', border=0)
        # Identifiant opaque du bulletin, sans matricule ni lien public.
        st = card['student']
        ref = salted_hmac('bulletin', f'{self.school.pk}:{st.ac_session_id}:{st.pk}:{self.term}').hexdigest()
        qr = qrcode.make('EA-'+ref[:20].upper(), border=1)
        self.pdf.drawImage(ImageReader(qr.get_image()), 30, HEIGHT-y-134, 34, 34)


def document(space, cards, term):
    output = BytesIO()
    pdf = Canvas(output, pagesize=(595, HEIGHT))
    pdf.setTitle('Bulletin de notes — '+TERMS[term]+' trimestre')
    sheet = Sheet(pdf, space, term)
    available = {1: 350, 2: 320, 3: 292}[term]
    for card in cards:
        rows = list(table_rows(card))
        limit = available // 11
        pages = (len(rows)+limit-1)//limit
        count = (len(rows)+pages-1)//pages
        height = min(15 if term == 3 else 16, available/count)
        for i in range(pages):
            y = sheet.grades(card, rows[i*count:(i+1)*count], height)
            if i == pages-1:
                sheet.summary(card, y+1)
            if pages > 1:
                sheet.cell(400, 562, 823, 12, f'Page {i+1} / {pages}', align='right', border=0)
            pdf.showPage()
    pdf.save()
    return output.getvalue()
