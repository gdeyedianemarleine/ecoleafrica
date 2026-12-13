"""Import des journaux de passages. Les valeurs sont validées avant toute écriture."""

import csv
import io
import re
from contextlib import closing
from datetime import date, datetime, time
from pathlib import Path
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.utils import timezone
from openpyxl import load_workbook

MAX_LINES = 10_000
DELIMITERS = {'semi': ';', 'comma': ',', 'tab': '\t'}


def excel_value(value, number_format):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == int(value):
            digits = str(int(value))
            if re.fullmatch('0{1,32}', number_format or ''):
                return digits.zfill(len(number_format))
            return digits
    return value


def xlsx_rows(upload):
    with ZipFile(upload) as archive:
        parts = archive.infolist()
        if len(parts) > 300 or sum(part.file_size for part in parts) > 20 * 1024**2:
            raise ValidationError('Classeur trop volumineux après décompression.')
    upload.seek(0)
    with closing(load_workbook(upload, read_only=True, keep_links=False)) as book:
        if len(book.worksheets) != 1:
            raise ValidationError('Exportez uniquement la feuille de pointage.')
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        for index, row in enumerate(sheet.iter_rows(), 1):
            if any(cell.data_type in ('f', 'e') for cell in row):
                raise ValidationError(f'Ligne {index} : remplacez les formules et erreurs par des valeurs.')
            yield [excel_value(cell.value, cell.number_format) for cell in row]


def xls_rows(upload):
    try:
        import xlrd
    except ImportError as exc:
        raise ValidationError('Ce serveur ne lit pas le format XLS. Enregistrez le fichier en XLSX ou CSV.') from exc
    with xlrd.open_workbook(file_contents=upload.read(), on_demand=True, formatting_info=True) as book:
        if book.nsheets != 1:
            raise ValidationError('Exportez uniquement la feuille de pointage.')
        sheet = book.sheet_by_index(0)
        for index in range(sheet.nrows):
            values = []
            for cell in sheet.row(index):
                if cell.ctype == xlrd.XL_CELL_ERROR:
                    raise ValidationError(f'Ligne {index + 1} : corrigez les erreurs du classeur.')
                if cell.ctype == xlrd.XL_CELL_DATE:
                    stamp = xlrd.xldate_as_datetime(cell.value, book.datemode)
                    values.append(stamp.time() if 0 <= cell.value < 1 else stamp)
                elif cell.ctype == xlrd.XL_CELL_NUMBER:
                    fmt = book.format_map[book.xf_list[cell.xf_index].format_key]
                    values.append(excel_value(cell.value, fmt.format_str))
                else:
                    values.append(cell.value)
            yield values


def journal_rows(upload, delimiter):
    if upload.size > 2 * 1024**2:
        raise ValidationError('Fichier trop volumineux. Limite de 2 Mo.')
    suffix = Path(upload.name).suffix.lower()
    if suffix in ('.csv', '.txt', '.tsv'):
        try:
            raw = upload.read()
            encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
            stream = io.StringIO(raw.decode(encoding), newline='')
            yield from csv.reader(stream, delimiter=delimiter, strict=True)
        except (csv.Error, UnicodeError) as exc:
            raise ValidationError('Vérifiez le séparateur et le codage UTF-8 ou UTF-16 du fichier texte.') from exc
    elif suffix in ('.xlsx', '.xls'):
        try:
            yield from (xlsx_rows(upload) if suffix == '.xlsx' else xls_rows(upload))
        except ValidationError:
            raise
        except Exception as exc:
            # Workbook parsers raise different exceptions for damaged containers and invalid XML.
            raise ValidationError('Classeur Excel illisible. Exportez une feuille sans protection, avec les valeurs seules.') from exc
    else:
        raise ValidationError('Fichier attendu au format CSV, TXT, TSV, XLSX ou XLS.')


def local_stamp(day, hour, date_format):
    if hour is None:
        if isinstance(day, datetime):
            return day
        day, hour = str(day).strip().replace('T', ' ', 1).split(maxsplit=1)
    if isinstance(day, datetime):
        if day.time() != time.min:
            raise ValueError
        day = day.date()
    if not isinstance(day, date):
        day = datetime.strptime(str(day).strip(), date_format).date()
    if not isinstance(hour, time):
        stamp = str(hour).strip().upper()
        fmt = '%I:%M' if stamp.endswith(('AM', 'PM')) else '%H:%M'
        if stamp.count(':') == 2:
            fmt += ':%S'
        if fmt.startswith('%I'):
            fmt += ' %p'
        hour = datetime.strptime(stamp, fmt).time()
    return datetime.combine(day, hour)


def parse_journal(upload, config, badges, date_format='', hour_column=''):
    days = {}
    today = timezone.localdate()
    badge_key = config.badge_column.casefold()
    stamp_key = config.time_column.casefold()
    hour_key = hour_column.casefold()
    with closing(journal_rows(upload, DELIMITERS[config.delimiter])) as rows:
        headers = [str(item or '').strip().casefold() for item in next(rows, [])]
        if not hour_key and len(headers) == 3:
            if set(headers) == {badge_key, 'date', 'time'}:
                stamp_key, hour_key = 'date', 'time'
            elif set(headers) == {badge_key, 'date', 'heure'}:
                stamp_key, hour_key = 'date', 'heure'
        expected = [badge_key, stamp_key] + ([hour_key] if hour_key else [])
        if len(set(expected)) != len(expected) or sorted(headers) != sorted(expected):
            raise ValidationError('Vérifiez les en-têtes, le séparateur et le nombre de colonnes du journal.')
        for number, row in enumerate(rows, 2):
            if number > MAX_LINES + 1:
                raise ValidationError('Limite de 10 000 lignes dépassée.')
            if not any(value not in (None, '') for value in row):
                continue
            if len(row) != len(headers):
                raise ValidationError(f'Ligne {number} : nombre de colonnes incorrect.')
            values = dict(zip(headers, row))
            badge = str(values[badge_key] or '').strip()
            if badge not in badges:
                raise ValidationError(f'Ligne {number} : matricule inconnu. Vérifiez les associations et les zéros initiaux.')
            try:
                if hour_key and values[hour_key] in (None, ''):
                    raise ValueError
                dt = local_stamp(values[stamp_key], values.get(hour_key), date_format or config.date_format)
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValidationError(f'Ligne {number} : date ou heure invalide. Vérifiez le format choisi.') from exc
            if dt.date() > today:
                raise ValidationError(f'Ligne {number} : date future.')
            days.setdefault((badges[badge], dt.date()), set()).add(dt.time().replace(microsecond=0))
    if not days:
        raise ValidationError('Journal vide.')
    return days
