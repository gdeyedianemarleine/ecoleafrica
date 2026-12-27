"""Modèle Excel à douze feuilles et importation contrôlée ligne par ligne."""
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from zipfile import BadZipFile

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.datavalidation import DataValidation

from .. import crypto
from ..models import (
    MonthlyVariable, PayrollImport, Rubric, SalaryProfile, StaffContract, StaffDeduction, StaffFile, StaffRubric,
)
from .audit import log, snapshot
from .exports import fill_sheet
from .salaries import _open_month, new_version
from .variables import record

MAX_ROWS = 5000
MAX_SIZE = 5 * 1024 * 1024
M = ('Matricule', 'matricule', 'text', True)
N = ('Nom (indicatif)', '_name', 'text', False)


def choices(options):
    return {label.casefold(): key for key, label in options} | {key.casefold(): key for key, _ in options}


MARITAL = StaffFile._meta.get_field('marital_status').choices
OPERATORS = SalaryProfile._meta.get_field('momo_operator').choices
ADVANCES = [c for c in StaffDeduction.KINDS if c[0] in ('advance', 'acompte', 'loan')]
HELD = [c for c in StaffDeduction.KINDS if c not in ADVANCES]
RUBRIC = [M, N, ('Code rubrique', 'code', 'text', True), ('Montant', 'amount', 'money', False),
          ('Quantité', 'quantity', 'number', False), ('Début', 'start', 'date', True), ('Fin', 'end', 'date', False),
          ('Motif', 'reason', 'text', False)]
LOAN = [('Montant initial', 'total', 'money', True), ('Mensualité', 'monthly', 'money', True),
        ('Échéances', 'installments', 'number', True), ('Début', 'start', 'date', True), ('Justification', 'reason', 'text', True)]
SHEETS = {
    'Personnel': [M, N, ('Téléphone', 'phone', 'text', False), ('E-mail', 'email', 'text', False),
                  ('Adresse', 'address', 'text', False), ('Fonction', 'function', StaffFile.FUNCTIONS, False),
                  ('Poste', 'job_title', 'text', False), ('Service', 'service', 'text', False),
                  ('Département', 'department', 'text', False), ('Catégorie', 'category', 'text', False),
                  ('Classification', 'classification', 'text', False), ('Date d’embauche', 'hire_date', 'date', False),
                  ('Centre de coût', 'cost_center', 'text', False)],
    'Contrats': [M, N, ('Type', 'kind', StaffContract.TYPES, True), ('Début', 'start', 'date', True), ('Fin', 'end', 'date', False),
                 ('Heures par semaine', 'weekly_hours', 'number', False), ('Heures par mois', 'monthly_hours', 'number', False)],
    'Salaires de base': [M, N, ('Date d’effet', 'effective_from', 'date', True), ('Mode', 'mode', SalaryProfile.MODES, True),
                         ('Salaire de base', 'base_salary', 'money', False), ('Taux horaire', 'hourly_rate', 'money', False),
                         ('Salaire journalier', 'daily_rate', 'money', False), ('Tarif cours', 'course_rate', 'money', False),
                         ('Tarif vacation', 'vacation_rate', 'money', False), ('Tarif remplacement', 'replacement_rate', 'money', False),
                         ('Heures contractuelles', 'contractual_hours', 'number', False),
                         ('Jours contractuels', 'contractual_days', 'number', False), ('Motif', 'reason', 'text', True)],
    'Primes et indemnités': RUBRIC,
    'Avantages en nature': RUBRIC,
    'Profils fiscaux': [M, N, ('Situation matrimoniale', 'marital_status', MARITAL, False),
                        ('Enfants à charge', 'children', 'number', False), ('Parts fiscales', 'tax_parts', 'number', False)],
    'Profils sociaux': [M, N, ('N° CNPS', 'cnps_number', 'text', False), ('Personnes couvertes CMU', 'cmu_covered', 'number', False)],
    'Avances et prêts': [M, N, ('Nature', 'kind', ADVANCES, True), *LOAN],
    'Retenues': [M, N, ('Nature', 'kind', HELD, True), *LOAN, ('Base légale ou accord', 'legal_basis', 'text', True)],
    'Variables mensuelles': [M, N, ('Mois', 'period', 'date', True), ('Élément', 'kind', MonthlyVariable.KINDS, True),
                             ('Valeur', 'value', 'number', True), ('Tarif', 'rate', 'money', False), ('Motif', 'note', 'text', False)],
    'Informations de paiement': [M, N, ('Date d’effet', 'effective_from', 'date', True),
                                 ('Mode', 'payment_method', SalaryProfile.METHODS, True), ('Banque', 'bank_name', 'text', False),
                                 ('Compte bancaire', 'bank_account', 'text', False), ('Opérateur', 'momo_operator', OPERATORS, False),
                                 ('Numéro Mobile Money', 'momo_number', 'text', False)],
}
HELP = 'Instructions et contrôles'


def template(institute):
    """Modèle prérempli avec les matricules et les données non sensibles déjà connues."""
    staff = list(StaffFile.objects.filter(institute=institute).exclude(status='left'))
    book = Workbook()
    book.remove(book.active)
    for title, columns in SHEETS.items():
        sheet = book.create_sheet(title)
        rows = []
        if title in ('Personnel', 'Profils fiscaux', 'Profils sociaux'):
            for s in staff:
                rows.append([s.matricule, s.name] + [
                    getattr(s, f'get_{key}_display')() if isinstance(kind, (list, tuple)) else getattr(s, key)
                    for _, key, kind, _ in columns[2:]])
        elif title in ('Salaires de base', 'Informations de paiement'):
            rows = [[s.matricule, s.name] for s in staff]
        fill_sheet(sheet, [c[0] + (' *' if c[3] else '') for c in columns], rows)
        for index, (_, _, kind, _) in enumerate(columns, 1):
            if isinstance(kind, (list, tuple)):
                formula = '"' + ','.join(label.replace(',', ' ') for _, label in kind) + '"'
                if len(formula) <= 255:
                    rule = DataValidation(type='list', formula1=formula, allow_blank=True)
                    sheet.add_data_validation(rule)
                    letter = sheet.cell(1, index).column_letter
                    rule.add(f'{letter}2:{letter}{MAX_ROWS}')
    fill_sheet(book.create_sheet(HELP), ['Règle', 'Détail'], [
        ['Matricule', 'Seul identifiant de rapprochement. Un matricule inconnu est refusé, aucun salarié n’est créé.'],
        ['Astérisque', 'Colonne obligatoire. Les autres cellules vides ne modifient rien.'],
        ['Dates', 'Format JJ/MM/AAAA. Pour les variables, indiquer le premier jour du mois.'],
        ['Lignes sans donnée', 'Une ligne avec seulement le matricule et le nom est ignorée.'],
        ['Approbation', 'Salaires, primes et retenues importés restent à approuver. Une version validée n’est jamais remplacée.'],
        ['Parts fiscales', 'Prises en compte seulement après contrôle du justificatif dans le dossier.'],
        *[['Rubrique ' + r.code, f'{r.label} ({r.get_kind_display()})'] for r in Rubric.objects.filter(institute=institute, active=True)],
    ])
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def convert(value, kind):
    if isinstance(value, str):
        value = value.strip().removeprefix("'")
    if value in (None, ''):
        return None
    if kind == 'text':
        return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
    if kind == 'date':
        if isinstance(value, datetime):
            return value.date().isoformat()
        if isinstance(value, date):
            return value.isoformat()
        for form in ('%d/%m/%Y', '%Y-%m-%d'):
            try:
                return datetime.strptime(str(value), form).date().isoformat()
            except ValueError:
                pass
        raise ValueError('date attendue au format JJ/MM/AAAA')
    if kind in ('money', 'number'):
        try:
            number = Decimal(str(value).replace('\u202f', '').replace('\xa0', '').replace(' ', '').replace(',', '.'))
        except InvalidOperation:
            raise ValueError('nombre attendu') from None
        if not number.is_finite() or number < 0:
            raise ValueError('nombre positif attendu')
        if kind == 'money' and number != number.to_integral_value():
            raise ValueError('montant entier attendu')
        return f'{number.normalize():f}'
    key = choices(kind).get(str(value).casefold())
    if key is None:
        raise ValueError('valeur attendue : ' + ', '.join(label for _, label in kind))
    return key


def read(upload):
    """Lit un classeur .xlsx ou un CSV (feuille Salaires de base) sans rien enregistrer."""
    if upload.size > MAX_SIZE:
        raise ValidationError('Fichier limité à 5 Mo.')
    tables = {}
    if upload.name.lower().endswith('.csv'):
        import csv
        raw = upload.read()
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('cp1252', 'replace')
        delimiter = max(';,\t', key=text.partition('\n')[0].count)
        tables['Salaires de base'] = list(csv.reader(text.splitlines(), delimiter=delimiter))
    else:
        try:
            book = load_workbook(upload, read_only=True, data_only=True)
        except (InvalidFileException, BadZipFile, KeyError, ValueError, OSError):
            raise ValidationError('Fichier Excel .xlsx illisible.') from None
        for title in SHEETS:
            if title in book.sheetnames:
                tables[title] = book[title].iter_rows(values_only=True, max_row=MAX_ROWS + 1, max_col=30)
    if not tables:
        raise ValidationError('Aucune feuille du modèle dans ce fichier.')
    rows, errors = [], []
    for title, table in tables.items():
        table = iter(table)
        header = [str(h or '').replace('*', '').strip().casefold() for h in next(table, [])]
        columns = {c[0].casefold(): c for c in SHEETS[title]}
        missing = [c[0] for c in SHEETS[title] if c[3] and c[0].casefold() not in header]
        if missing:
            errors.append({'sheet': title, 'line': 1, 'message': 'Colonnes absentes : ' + ', '.join(missing)})
            continue
        for number, values in enumerate(table, 2):
            cells = {columns[h][1]: (v, columns[h]) for h, v in zip(header, values) if h in columns}
            data = {}
            if not any(v not in (None, '') for k, (v, _) in cells.items() if k not in ('matricule', '_name')):
                continue
            for key, (value, (label, _, kind, required)) in cells.items():
                if key == '_name':
                    continue
                try:
                    converted = convert(value, kind)
                except ValueError as error:
                    errors.append({'sheet': title, 'line': number, 'message': f'{label} : {error}'})
                    continue
                if converted is not None:
                    data[key] = converted
                elif required:
                    errors.append({'sheet': title, 'line': number, 'message': f'{label} : valeur obligatoire.'})
            rows.append({'sheet': title, 'line': number, 'data': data})
    if not rows and not errors:
        raise ValidationError('Aucune donnée à importer.')
    return rows, errors


def _typed(sheet, data):
    types = {key: kind for _, key, kind, _ in SHEETS[sheet]}
    return {k: date.fromisoformat(v) if types[k] == 'date' else Decimal(v) if types[k] in ('money', 'number') else v
            for k, v in data.items()}


class Importer:
    def __init__(self, institute, user, request=None):
        self.institute, self.user, self.request = institute, user, request
        self.staff = {s.matricule: s for s in StaffFile.objects.filter(institute=institute)}
        self.rubrics = {r.code: r for r in Rubric.objects.filter(institute=institute, active=True)}
        self.profiles, self.seen = {}, set()

    def save(self, obj, before=None):
        obj.full_clean(exclude=['created_by'])
        obj.save()
        log(self.institute, self.user, 'import Excel', obj, before=before, request=self.request)

    def handle(self, sheet, data):
        values = _typed(sheet, data)
        staff = self.staff.get(values.pop('matricule', None))
        if not staff:
            raise ValidationError('Salarié inconnu. Créez d’abord son dossier.')
        identity = (sheet, staff.pk, str(sorted((k, str(v)) for k, v in values.items() if k in (
            'code', 'start', 'period', 'kind'))))
        if identity in self.seen:
            raise ValidationError('Ligne en double pour ce salarié.')
        self.seen.add(identity)
        common = {'institute': self.institute, 'staff': staff, 'created_by': self.user}
        if sheet in ('Personnel', 'Profils fiscaux', 'Profils sociaux'):
            before = snapshot(staff)
            if values.get('tax_parts', staff.tax_parts) != staff.tax_parts:
                staff.tax_parts_justified = False
            for key, value in values.items():
                setattr(staff, key, int(value) if key in ('children', 'cmu_covered') else value)
            if snapshot(staff) != before:
                self.save(staff, before)
        elif sheet == 'Contrats':
            if not StaffContract.objects.filter(staff=staff, kind=values['kind'], start=values['start'], end=values.get('end')).exists():
                self.save(StaffContract(**common, **values))
        elif sheet in ('Salaires de base', 'Informations de paiement'):
            effective, reason = values.pop('effective_from'), values.pop('reason', 'Import des informations de paiement')
            _open_month(staff, effective)
            profile = self.profiles.get((staff.pk, effective))
            if not profile:
                if SalaryProfile.objects.filter(staff=staff, status='draft').exists():
                    raise ValidationError('Une configuration attend déjà une approbation.')
                profile = new_version(staff, self.user, effective, reason)
                self.profiles[staff.pk, effective] = profile
            for key, value in values.items():
                setattr(profile, key, value)
            self.save(profile)
        elif sheet in ('Primes et indemnités', 'Avantages en nature'):
            rubric = self.rubrics.get(values.pop('code'))
            if not rubric or (rubric.kind == 'benefit') != (sheet == 'Avantages en nature'):
                raise ValidationError('Code de rubrique inconnu pour cette feuille.')
            if StaffRubric.objects.filter(staff=staff, rubric=rubric, start=values['start']).exclude(status='rejected').exists():
                raise ValidationError('Cette rubrique existe déjà à cette date.')
            self.save(StaffRubric(**common, rubric=rubric, **values))
        elif sheet in ('Avances et prêts', 'Retenues'):
            values['installments'] = int(values['installments'])
            if StaffDeduction.objects.filter(staff=staff, kind=values['kind'], start=values['start'], total=values['total']
                                             ).exclude(status='rejected').exists():
                raise ValidationError('Cette retenue existe déjà.')
            self.save(StaffDeduction(**common, **values))
        else:
            values['period'] = values['period'].replace(day=1)
            if MonthlyVariable.objects.filter(staff=staff, period=values['period'], kind=values['kind'], status='validated').exists():
                raise ValidationError('Cet élément est déjà validé.')
            record(MonthlyVariable(institute=self.institute, staff=staff, **values), self.user, self.request)


class _Rollback(Exception):
    pass


def run_rows(institute, user, rows, *, commit, request=None):
    """Exécute l’import dans une transaction. Une seule erreur, ou un contrôle à blanc, annule tout."""
    errors = []
    try:
        with transaction.atomic():
            importer = Importer(institute, user, request)
            for row in rows:
                try:
                    with transaction.atomic():
                        importer.handle(row['sheet'], row['data'])
                except (ValidationError, KeyError) as error:
                    text = ' '.join(error.messages) if isinstance(error, ValidationError) else 'Donnée obligatoire absente.'
                    errors.append({'sheet': row['sheet'], 'line': row['line'], 'message': text})
            if errors or not commit:
                raise _Rollback
    except _Rollback:
        pass
    return errors


def preview(institute, user, upload):
    rows, errors = read(upload)
    broken = {(e['sheet'], e['line']) for e in errors}
    errors += run_rows(institute, user, [r for r in rows if (r['sheet'], r['line']) not in broken], commit=False)
    summary = {}
    for row in rows:
        summary[row['sheet']] = summary.get(row['sheet'], 0) + 1
    return PayrollImport.objects.create(
        institute=institute, created_by=user, filename=upload.name[-150:], summary=summary, errors=errors,
        payload_secret=crypto.encrypt(json.dumps(rows)))


@transaction.atomic
def apply(item, user, request=None):
    item = PayrollImport.objects.select_for_update().get(pk=item.pk)
    if item.applied_at or item.errors:
        raise ValidationError('Cet import est déjà appliqué ou contient des erreurs.')
    errors = run_rows(item.institute, user, json.loads(crypto.decrypt(item.payload_secret)), commit=True, request=request)
    if errors:
        first = errors[0]
        raise ValidationError(f"Les données ont changé depuis le contrôle ({first['sheet']}, ligne {first['line']} : {first['message']}).")
    item.applied_at, item.payload_secret = timezone.now(), ''
    item.save()
    log(item.institute, user, 'import appliqué', item, request=request)
    return item
