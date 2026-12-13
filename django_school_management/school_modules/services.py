import csv
import io
import math
import zipfile

from django.http import HttpResponse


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


def csv_value(value):
    if value is None:
        return ''
    if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + value
    return value


def export_tabular_response(filename: str, headers: list, rows: list) -> HttpResponse:
    """
    Exporte des données tabulaires en fichier Excel (.xlsx si openpyxl est disponible,
    sinon CSV UTF-8 BOM parfaitement lisible par Excel).
    Applique le style professionnel ECOLE PRO AFRICA (en-têtes Bleu Nuit #0B1F3A,
    texte blanc gras, bordures fines, ajustement automatique des colonnes, gel A2).
    """
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Export'

        # Styles ECOLE PRO AFRICA
        header_fill = PatternFill(start_color='0B1F3A', end_color='0B1F3A', fill_type='solid')
        header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
        header_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

        zebra_fill = PatternFill(start_color='F8FAFC', end_color='F8FAFC', fill_type='solid')
        data_font = Font(name='Calibri', size=10, color='1E293B')
        data_alignment = Alignment(vertical='center', wrap_text=False)

        thin_side = Side(style='thin', color='CBD5E1')
        gold_bottom = Side(style='medium', color='D4A017')
        header_border = Border(
            left=thin_side, right=thin_side, top=thin_side, bottom=gold_bottom
        )
        cell_border = Border(
            left=thin_side, right=thin_side, top=thin_side, bottom=thin_side
        )

        # Ligne d'en-têtes
        clean_headers = [str(h) if h is not None else '' for h in headers]
        ws.append(clean_headers)
        ws.row_dimensions[1].height = 28
        col_widths = [len(h) for h in clean_headers]

        for col_idx in range(1, len(clean_headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.data_type = 's'
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = header_alignment
            cell.border = header_border

        # Lignes de données
        for row_idx, row in enumerate(rows, start=2):
            formatted_row = []
            for cell_val in row:
                if cell_val is None:
                    formatted_row.append('')
                elif isinstance(cell_val, (int, float)) and not isinstance(cell_val, bool):
                    formatted_row.append(cell_val)
                else:
                    formatted_row.append(str(cell_val))

            ws.append(formatted_row)
            ws.row_dimensions[row_idx].height = 20
            is_zebra = (row_idx % 2 == 1)

            for col_idx, val in enumerate(formatted_row, start=1):
                cell = ws.cell(row=row_idx, column=col_idx)
                if isinstance(val, str):
                    cell.data_type = 's'
                cell.font = data_font
                cell.alignment = data_alignment
                cell.border = cell_border
                if is_zebra:
                    cell.fill = zebra_fill

                val_len = len(str(val))
                if col_idx <= len(col_widths):
                    if val_len > col_widths[col_idx - 1]:
                        col_widths[col_idx - 1] = val_len
                else:
                    col_widths.append(val_len)

        # Ajustement automatique de la largeur des colonnes
        for col_idx, max_len in enumerate(col_widths, start=1):
            col_letter = get_column_letter(col_idx)
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 45)

        # Gel de la première ligne et filtre automatique
        ws.freeze_panes = 'A2'
        if clean_headers:
            last_col = get_column_letter(len(clean_headers))
            ws.auto_filter.ref = f'A1:{last_col}{max(len(rows) + 1, 1)}'

        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        response = HttpResponse(
            buffer.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        safe_name = filename if filename.endswith('.xlsx') else f'{filename}.xlsx'
        response['Content-Disposition'] = f'attachment; filename="{safe_name}"'
        return response
    except Exception:
        output = io.StringIO()
        output.write('\ufeff')
        writer = csv.writer(output, delimiter=';')
        writer.writerow([csv_value(v) for v in headers])
        for row in rows:
            writer.writerow([csv_value(cell) for cell in row])

        response = HttpResponse(output.getvalue(), content_type='text/csv; charset=utf-8')
        safe_name = filename.replace('.xlsx', '.csv')
        if not safe_name.endswith('.csv'):
            safe_name = f'{safe_name}.csv'
        response['Content-Disposition'] = f'attachment; filename="{safe_name}"'
        return response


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
