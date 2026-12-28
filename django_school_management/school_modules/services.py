import csv
import io
import math
import re
import unicodedata
import zipfile
from datetime import date, datetime, time
from decimal import Decimal

from django.http import HttpResponse
from django.utils import timezone


def calculate_sms_segments(text: str) -> dict:
    """Calcule le nombre de caractères, l'encodage (GSM-7 / Unicode) et le nombre de SMS."""
    text = text or ''
    length = len(text)
    is_ascii = all(ord(c) < 128 for c in text)
    if is_ascii:
        single_limit, multi_limit = 160, 153
        encoding = 'GSM-7 (Standard)'
    else:
        single_limit, multi_limit = 70, 67
        encoding = 'Unicode (Accents / Spéciaux)'

    if length == 0:
        segments = 0
    elif length <= single_limit:
        segments = 1
    else:
        segments = math.ceil(length / multi_limit)

    return {
        'length': length,
        'encoding': encoding,
        'segments': segments,
        'single_limit': single_limit,
        'multi_limit': multi_limit,
    }


def decode_text(raw: bytes) -> str:
    """Texte d'un CSV : UTF-8, UTF-16 ou l'encodage Windows-1252 d'Excel en français."""
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16')
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw.decode('cp1252')


def csv_value(value):
    if value is None:
        return ''
    if isinstance(value, datetime):
        value = timezone.localtime(value) if timezone.is_aware(value) else value
        return value.strftime('%d/%m/%Y %H:%M')
    if isinstance(value, date):
        return value.strftime('%d/%m/%Y')
    if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + value
    return value


def csv_response(filename: str, headers, rows) -> HttpResponse:
    """CSV lisible par Excel en français : une seule marque UTF-8, points-virgules, aucune formule active."""
    output = io.StringIO()
    output.write('\ufeff')
    writer = csv.writer(output, delimiter=';')
    for row in [headers, *rows]:
        writer.writerow([csv_value(cell) for cell in row])
    response = HttpResponse(output.getvalue(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename.removesuffix(".csv")}.csv"'
    return response


# Identifiants et numéros à garder en texte : Excel retirerait leurs zéros initiaux.
TEXT_HEADER = re.compile(r'matricule|idee|telephone|contact|whatsapp|\bcode|^recu$|badge')


def excel_value(value, *, text=False):
    """Dates en vraies dates, nombres en nombres, identifiants en texte."""
    if value is None:
        return None
    if isinstance(value, bool):
        return 'Oui' if value else 'Non'
    if isinstance(value, datetime):
        return timezone.make_naive(value) if timezone.is_aware(value) else value
    if isinstance(value, (date, time)):
        return value
    if isinstance(value, (int, float, Decimal)) and not text:
        return int(value) if isinstance(value, Decimal) and value == value.to_integral_value() else value
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', str(value))


def fill_sheet(sheet, headers, rows) -> None:
    """Présentation commune des classeurs : en-tête gras figé, largeurs, filtres et types de cellules."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    header_fill = PatternFill(start_color='0B1F3A', end_color='0B1F3A', fill_type='solid')
    header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    header_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    zebra_fill = PatternFill(start_color='F8FAFC', end_color='F8FAFC', fill_type='solid')
    data_font = Font(name='Calibri', size=10, color='1E293B')
    data_alignment = Alignment(vertical='center', wrap_text=False)
    thin = Side(style='thin', color='CBD5E1')
    header_border = Border(left=thin, right=thin, top=thin, bottom=Side(style='medium', color='D4A017'))
    cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)

    labels = ['' if label is None else str(label) for label in headers]
    plain = [unicodedata.normalize('NFKD', label.casefold()).encode('ascii', 'ignore').decode() for label in labels]
    textual = [bool(TEXT_HEADER.search(label)) for label in plain]
    widths = [len(label) for label in labels]
    for index, label in enumerate(labels, 1):
        cell = sheet.cell(1, index, label)
        cell.data_type = 's'
        cell.fill, cell.font, cell.alignment, cell.border = header_fill, header_font, header_alignment, header_border
    sheet.row_dimensions[1].height = 28
    last = 1
    for last, row in enumerate(rows, 2):
        sheet.row_dimensions[last].height = 20
        for index, raw in enumerate(row, 1):
            text = index <= len(textual) and textual[index - 1]
            value = excel_value(raw, text=text)
            cell = sheet.cell(last, index, value)
            if isinstance(value, str):
                cell.data_type = 's'
            if text:
                cell.number_format = '@'
            elif isinstance(value, datetime):
                cell.number_format = 'dd/mm/yyyy hh:mm'
            elif isinstance(value, date):
                cell.number_format = 'dd/mm/yyyy'
            cell.font, cell.alignment, cell.border = data_font, data_alignment, cell_border
            if last % 2:
                cell.fill = zebra_fill
            length = 10 if isinstance(value, date) else len(str(value)) if value is not None else 0
            if index > len(widths):
                widths.append(length)
            widths[index - 1] = max(widths[index - 1], length)
    for index, width in enumerate(widths, 1):
        dimension = sheet.column_dimensions[get_column_letter(index)]
        dimension.width = min(max(width + 4, 12), 45)
        if index <= len(textual) and textual[index - 1]:
            # Vaut aussi pour les lignes encore vides d'un modèle.
            dimension.number_format = '@'
    sheet.freeze_panes = 'A2'
    if labels:
        sheet.auto_filter.ref = f'A1:{get_column_letter(len(labels))}{last}'


def workbook_response(book, filename: str) -> HttpResponse:
    buffer = io.BytesIO()
    book.save(buffer)
    response = HttpResponse(
        buffer.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{filename.removesuffix(".xlsx")}.xlsx"'
    return response


def export_tabular_response(filename: str, headers: list, rows, title: str = 'Export') -> HttpResponse:
    """
    Exporte des données tabulaires en fichier Excel (.xlsx si openpyxl est disponible,
    sinon CSV UTF-8 BOM parfaitement lisible par Excel).
    """
    try:
        import openpyxl
    except ImportError:
        return csv_response(filename.removesuffix('.xlsx'), headers, rows)
    book = openpyxl.Workbook()
    book.active.title = re.sub(r'[\[\]:*?/\\]', ' ', title)[:31]
    fill_sheet(book.active, headers, rows)
    return workbook_response(book, filename)


def export_photos_zip_response(students) -> HttpResponse:
    """Empaquette les photos des élèves inscrits dans une archive ZIP téléchargeable."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        count = 0
        for student in students:
            photo = getattr(student.admission_student, 'photo', None)
            if photo and getattr(photo, 'name', None):
                try:
                    if photo.storage.exists(photo.name):
                        with photo.open('rb') as f:
                            ext = photo.name.split('.')[-1]
                            safe_id = student.registration_number or student.temporary_id or str(student.pk)
                            label = f"{safe_id}_{student.admission_student.name}"
                            name = ''.join(c for c in label if c.isalnum() or c in ' _-').strip()
                            if ext.casefold() not in ('png', 'jpg', 'jpeg', 'webp'):
                                continue
                            zf.writestr(f"{name or student.pk}.{ext}", f.read())
                            count += 1
                except Exception:
                    continue
        if count == 0:
            zf.writestr('LISEZMOI.txt', 'Aucune photo élève trouvée dans le dossier média.')

    buffer.seek(0)
    response = HttpResponse(buffer.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = 'attachment; filename="photos_eleves.zip"'
    return response
