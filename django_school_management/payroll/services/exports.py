"""Exports Excel et PDF communs aux états de paie."""
from io import BytesIO

from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from django_school_management.financial_documents.number_to_words import format_fcfa

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def safe(value):
    """Empêche l’exécution d’une formule issue d’un nom ou d’un commentaire."""
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


def fill_sheet(sheet, headers, rows):
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='153452')
        cell.alignment = Alignment(wrap_text=True, vertical='center')
    for row in rows:
        sheet.append([safe(v) for v in row])
    sheet.freeze_panes = 'C2'
    for index, title in enumerate(headers, 1):
        sheet.column_dimensions[get_column_letter(index)].width = max(12, min(34, len(str(title)) + 5))
        for cell in sheet[get_column_letter(index)][1:]:
            if cell.is_date:
                cell.number_format = 'dd/mm/yyyy'
            if isinstance(cell.value, (int, float)) or hasattr(cell.value, 'as_tuple'):
                cell.number_format = '# ##0' if cell.value == int(cell.value) else '0.00'


def attach(content, filename, content_type):
    response = HttpResponse(content, content_type=content_type)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


def workbook_response(sheets, filename):
    book = Workbook()
    book.remove(book.active)
    for title, headers, rows in sheets:
        fill_sheet(book.create_sheet(title[:31]), headers, rows)
    out = BytesIO()
    book.save(out)
    return attach(out.getvalue(), filename + '.xlsx', XLSX)


def pdf_response(title, subtitle, headers, rows, filename, note=''):
    styles = getSampleStyleSheet()
    small = styles['BodyText'].clone('small', fontSize=7, leading=8.5)
    head = small.clone('head', textColor=colors.white, fontName='Helvetica-Bold')
    right = small.clone('right', alignment=2)

    def cell(value):
        if value is None or value == '':
            return ''
        number = not isinstance(value, str) and hasattr(value, '__int__')
        return Paragraph(format_fcfa(value) if number else escape(str(value)), right if number else small)

    out = BytesIO()
    page = landscape(A4)
    document = SimpleDocTemplate(out, pagesize=page, leftMargin=24, rightMargin=24, topMargin=28, bottomMargin=28, title=title)
    width = page[0] - 48
    weights = [2.4 if h in ('Nom', 'Libellé', 'Émargement', 'Rubrique', 'Déclaration') else 1 for h in headers]
    table = Table([[Paragraph(escape(h), head) for h in headers]] + [[cell(v) for v in row] for row in rows],
                  colWidths=[width * w / sum(weights) for w in weights], repeatRows=1)
    table.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), .4, colors.HexColor('#B8C6D3')), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#153452')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F3F7FB')]), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story = [Paragraph(escape(title), styles['Title']), Paragraph(escape(subtitle), styles['BodyText']), Spacer(1, 8), table]
    if note:
        story += [Spacer(1, 8), Paragraph(escape(note), small)]
    document.build(story)
    return attach(out.getvalue(), filename + '.pdf', 'application/pdf')
