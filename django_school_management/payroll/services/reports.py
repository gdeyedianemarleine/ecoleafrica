"""Synthèses et états de paie. Seuls les bulletins émis sont comptés."""
from collections import OrderedDict, defaultdict
from datetime import date

from django.db.models import Count, Sum

from ..models import PayrollBudget, PayrollLine, StaffFile
from .declarations import issued_lines

MONTHS = ('Janv.', 'Févr.', 'Mars', 'Avr.', 'Mai', 'Juin', 'Juil.', 'Août', 'Sept.', 'Oct.', 'Nov.', 'Déc.')
FIELDS = ('gross', 'net', 'employer', 'cost', 'tax', 'social', 'paid')
DIMENSIONS = {'function': 'Fonction', 'service': 'Service', 'cost_center': 'Centre de coût'}


def year_totals(institute, year):
    rows = PayrollLine.objects.filter(institute=institute, status='issued', run__period__year=year).order_by().values(
        'run__period__month').annotate(count=Count('pk'), **{f + '_sum': Sum(f) for f in FIELDS})
    return {r['run__period__month']: {'count': r['count'], **{f: int(r[f + '_sum']) for f in FIELDS}} for r in rows}


def overview(institute, year):
    """Douze mois : réel, année précédente, budget et projection des mois à venir."""
    current, previous = year_totals(institute, year), year_totals(institute, year - 1)
    budgets = {b.month.month: int(b.amount) for b in PayrollBudget.objects.filter(institute=institute, month__year=year)}
    last = [current[m]['cost'] for m in sorted(current)][-3:]
    projection = round(sum(last) / len(last)) if last else 0
    final = max(current, default=0)
    months = []
    for m, label in enumerate(MONTHS, 1):
        actual = current.get(m)
        months.append({
            'month': date(year, m, 1), 'label': label, 'actual': actual, 'previous': previous.get(m, {}).get('cost', 0),
            'budget': budgets.get(m, 0), 'forecast': projection if not actual and m > final else 0,
            'gap': actual['cost'] - budgets[m] if actual and budgets.get(m) else None})
    peak = max([1] + [max(x['previous'], x['budget'], x['forecast'], (x['actual'] or {}).get('cost', 0)) for x in months])
    for x in months:
        cost = (x['actual'] or {}).get('cost', 0) or x['forecast']
        x['height'], x['previous_height'], x['budget_height'] = (round(v * 96 / peak, 1) for v in (cost, x['previous'], x['budget']))
    totals = {f: sum(v[f] for v in current.values()) for f in FIELDS}
    before = sum(v['cost'] for v in previous.values())
    comparable = sum(v['cost'] for m, v in previous.items() if m in current)
    return {
        'months': months, 'totals': totals, 'previous_total': before, 'peak': peak, 'projection': projection,
        'change': round((totals['cost'] - comparable) * 100 / comparable, 1) if comparable else None,
        'budget_total': sum(budgets.values()),
        'year_end': totals['cost'] + sum(x['forecast'] for x in months),
    }


def breakdown(institute, year, month, dimension, detailed):
    """Répartition par fonction, service ou centre. Un groupe d’une personne reste confidentiel."""
    dimension = dimension if dimension in DIMENSIONS else 'function'
    lines = PayrollLine.objects.filter(institute=institute, status='issued', run__period__year=year)
    if month:
        lines = lines.filter(run__period__month=month)
    names = dict(StaffFile.FUNCTIONS)
    rows = [{'label': (names.get(r[0], r[0]) if dimension == 'function' else r[0]) or 'Non renseigné', 'count': r[1],
             'gross': int(r[2]), 'net': int(r[3]), 'cost': int(r[4])}
            for r in lines.order_by().values_list('staff__' + dimension).annotate(
                Count('staff', distinct=True), Sum('gross'), Sum('net'), Sum('cost')).order_by('-cost__sum')]
    peak = max([1] + [r['cost'] for r in rows])
    hidden = [] if detailed else [r for r in rows if r['count'] == 1]
    if len(hidden) == 1:  # Sinon le montant masqué se déduirait du total.
        hidden += [r for r in rows if r['count'] > 1][-1:]
    for row in rows:
        row['width'] = round(row['cost'] * 100 / peak, 1)
    for row in hidden:
        row.update(gross=None, net=None, cost=None, width=0)
    return rows, bool(hidden)


def _person(line):
    return [line.staff.matricule, line.staff.name]


def book(institute, start, end):
    lines = issued_lines(institute, start, end).order_by('run__period', 'staff__last_name', 'pk')
    headers = ['Mois', 'Matricule', 'Nom', 'Base', 'Primes et indemnités', 'Avantages', 'Brut', 'Cotisations', 'ITS',
               'Avances et retenues', 'Net', 'Charges patronales', 'Coût employeur']
    rows = [[f'{l.run.period:%m/%Y}', *_person(l), l.result['columns']['base'], int(l.bonuses), int(l.benefits), int(l.gross),
             int(l.social), int(l.tax), int(l.advances), int(l.net), int(l.employer), int(l.cost)] for l in lines]
    return headers, _with_total(rows, 3)


def _with_total(rows, first):
    if not rows:
        return rows
    return rows + [['Total'] + [''] * (first - 1) + [sum(r[i] for r in rows) for i in range(first, len(rows[0]))]]


def journal(institute, start, end):
    """Totaux par rubrique."""
    totals = OrderedDict()
    for line in issued_lines(institute, start, end):
        for row in line.result['lines']:
            key = row['code'], row['label'].split(' (')[0] if row['code'] == 'ITS' else row['label']
            item = totals.setdefault(key, [0, 0, 0])
            for i, name in enumerate(('gain', 'deduction', 'employer')):
                item[i] += row[name]
    return ['Code', 'Rubrique', 'Gains', 'Retenues salariales', 'Part patronale'], _with_total(
        [[*k, *v] for k, v in totals.items()], 2)


def annual(institute, start, end):
    people = {}
    for line in issued_lines(institute, start, end).order_by('staff__last_name'):
        item = people.setdefault(line.staff_id, _person(line) + [line.staff.cnps_number, 0, 0, 0, 0, 0, 0, 0])
        for i, value in enumerate((1, line.gross, line.result['totals']['taxable'], line.social, line.tax, line.net,
                                   line.employer), 3):
            item[i] += int(value)
    return ['Matricule', 'Nom', 'N° CNPS', 'Bulletins', 'Brut', 'Brut imposable', 'Cotisations', 'ITS', 'Net',
            'Charges patronales'], _with_total(list(people.values()), 3)


def contributions(institute, start, end, prefix='CNPS'):
    people, codes = {}, OrderedDict()
    for line in issued_lines(institute, start, end).order_by('staff__last_name'):
        found = [c for c in line.result['contributions'] if c['code'].startswith(prefix)]
        item = people.setdefault(line.staff_id, {'who': _person(line) + [line.staff.cnps_number], 'v': defaultdict(int)})
        item['v']['gross'] += int(line.gross)
        for c in found:
            codes.setdefault(c['code'], c['label'])
            for key in ('base', 'employee', 'employer'):
                item['v'][c['code'], key] += c[key]
    headers = ['Matricule', 'Nom', 'N° CNPS', 'Brut']
    for label in codes.values():
        headers += [f'{label} assiette', f'{label} salarié', f'{label} employeur']
    rows = [i['who'] + [i['v']['gross']] + [i['v'][c, k] for c in codes for k in ('base', 'employee', 'employer')]
            for i in people.values()]
    return headers, _with_total(rows, 3)


def tax(institute, start, end):
    people = {}
    for line in issued_lines(institute, start, end).order_by('staff__last_name'):
        t = line.result['totals']
        item = people.setdefault(line.staff_id, _person(line) + [line.result['parts'], 0, 0, 0, 0, 0])
        for i, value in enumerate((int(line.gross), t['taxable'], t['gross_tax'], t['tax_reduction'], t['tax']), 3):
            item[i] += value
    return ['Matricule', 'Nom', 'Parts', 'Brut', 'Brut imposable', 'ITS brut', 'Réduction', 'ITS retenu'], _with_total(
        list(people.values()), 3)


def employer(institute, start, end):
    sums = OrderedDict()
    for line in issued_lines(institute, start, end):
        for c in line.result['contributions']:
            item = sums.setdefault(c['code'], [c['code'], c['label'], 0, 0, 0])
            for i, key in enumerate(('base', 'employee', 'employer'), 2):
                item[i] += c[key]
    return ['Code', 'Libellé', 'Assiette', 'Part salariale', 'Part patronale'], _with_total(list(sums.values()), 2)


STATES = {
    'livre': ('Livre de paie', book), 'journal': ('Journal de paie', journal), 'annuel': ('État annuel des salaires', annual),
    'cnps': ('État nominatif CNPS', contributions),
    'cmu': ('État nominatif CMU', lambda i, s, e: contributions(i, s, e, 'CMU')),
    'its': ('État nominatif ITS', tax), 'employeur': ('Récapitulatif des cotisations', employer),
}
