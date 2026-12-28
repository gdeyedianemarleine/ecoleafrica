"""Points « À traiter » des obligations : subvention, autorisations, examens nationaux et échéances officielles."""
from . import autorisations, echeances, inscriptions_examens, subventions


def obligations(space, today):
    """Alertes de la rubrique « Démarches officielles », selon les droits du compte."""
    if not space.school:
        return
    if echeances.manages(space):
        dates = echeances.split(space.school, today)
        yield from _deadlines(dates)
        yield from _exams(space, dates)
    yield from _authorizations(space, today)
    yield from _subsidy(space)


def _alert(key, level, count, one, many, reason, rule, **extra):
    from .assistant import Alert
    return Alert(key, 'demarches', level, count, one if count == 1 else many, reason, rule, **extra)


def _deadlines(dates):
    from .assistant import day, page
    late, soon, _ = dates
    for key, level, items, one, many in (
            ('echeances-retard', 'urgent', late, 'échéance officielle dépassée', 'échéances officielles dépassées'),
            ('echeances', 'important', soon, 'échéance officielle proche', 'échéances officielles proches')):
        yield _alert(key, level, len(items), one, many,
                     f'{items[0].title}, le {day(items[0].due_on)}.' if items else '',
                     'Échéances saisies par votre école et non marquées comme faites.',
                     url=page('echeances'), action='Ouvrir le calendrier', due=items[0].due_on if items else None)


def _authorizations(space, today):
    from .assistant import day, page
    if not autorisations.manages(space):
        return
    expired, soon = autorisations.to_renew(space, today)

    def rows(items):
        return [dict(title=str(item), detail=f'N° {item.number} · expire le {day(item.expires_on)}', action='Ouvrir le registre',
                     url=page('autorisations', **({'registre': 'personnes'} if item.person else {}))) for item in items]
    for key, level, items, one, many in (
            ('autorisations-expirees', 'urgent', expired, 'autorisation expirée', 'autorisations expirées'),
            ('autorisations', 'important', soon, 'autorisation à renouveler', 'autorisations à renouveler')):
        yield _alert(key, level, len(items), one, many, f'{items[0]}, le {day(items[0].expires_on)}.' if items else '',
                     'D’après les dates et les délais de rappel saisis dans le registre.',
                     due=items[0].expires_on if items else None, rows=lambda items=items: rows(items))


def _exams(space, dates):
    from .assistant import page
    if not inscriptions_examens.manages(space) or not space.session:
        return
    progress = inscriptions_examens.progress(space)
    checks = [exam for exam, counts in progress.items() if counts['paid']]
    yield _alert('examens-recus', 'important', sum(progress[exam]['paid'] for exam in checks),
                 'reçu du Trésor à vérifier', 'reçus du Trésor à vérifier', ', '.join(checks) + '.',
                 'Candidats dont le droit d’examen est déclaré payé, sans vérification du reçu.',
                 url=page('inscriptions_examens', examen=checks[0], etat='paid') if checks else '', action='Vérifier les reçus')
    left = {exam: sum(n for key, n in counts.items() if key not in ('paid', 'validated', 'absent'))
            for exam, counts in progress.items()}
    left = {exam: count for exam, count in left.items() if count}
    late, soon, later = dates
    due = next((item for item in (*late, *soon, *later) if item.kind == 'examens'), None)
    near = due in (*late, *soon)
    yield _alert('examens-demarches', 'important' if near else 'prevoir', sum(left.values()),
                 'inscription d’examen à terminer', 'inscriptions d’examen à terminer',
                 ', '.join(f'{exam} : {count}' for exam, count in left.items()) + '.',
                 'Élèves des classes d’examen dont l’inscription officielle n’est pas encore validée.',
                 url=page('inscriptions_examens', examen=next(iter(left), '')), action='Suivre les inscriptions',
                 due=due and due.due_on)


def _subsidy(space):
    from .assistant import money, page
    if not subventions.manages(space):
        return
    if space.session:
        yield _alert('subvention-eleves', 'prevoir', subventions.missing_pupils(space).order_by().count(),
                     'élève affecté sur aucun état', 'élèves affectés sur aucun état',
                     'La part de l’État n’est pas suivie pour eux cette année.',
                     'Élèves affectés de l’année en cours absents des états de subvention.',
                     url=page('subventions'), action='Préparer un état')
    states = subventions.with_totals(subventions.SubsidyStatement.objects.filter(
        institute=space.school).exclude(status='cancelled').select_related('ac_session'))
    drafts = [item for item in states if item.status == 'draft']
    yield _alert('subvention-brouillons', 'prevoir', len(drafts), 'état de subvention à arrêter',
                 'états de subvention à arrêter', f'{drafts[0]}.' if drafts else '',
                 'États nominatifs en préparation. Ils ne comptent pas encore dans le montant attendu.',
                 url=page('subventions'), action='Ouvrir les états')
    waiting = [item for item in states if item.waiting]
    yield _alert('subvention-mandats', 'important', len(waiting), 'mandat de l’État non reçu en totalité',
                 'mandats de l’État non reçus en totalité',
                 f'{money(sum(item.waiting for item in waiting))} mandatés et non reçus.',
                 'Périodes dont les mandats enregistrés dépassent les versements reçus. Rien n’est réclamé aux familles.',
                 url=page('subventions'), action='Suivre les versements')
