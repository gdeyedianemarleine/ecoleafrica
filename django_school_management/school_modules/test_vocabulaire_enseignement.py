"""Chaque école ne voit que son enseignement : menus, niveaux, examens et vocabulaire des pages."""
import re

from django.test import RequestFactory
from django.utils.html import strip_tags

from .models import SchoolConfiguration
from .navigation import MODULES, address
from .test_primaire import PrimaryCase
from .workspace import Workspace

SECONDARY = r'\b[3-6][èe]me\b|\b2nde\b|\bTle\b|Terminale|BEPC|\bBAC\b|baccalaur|LV2|\bCNO\b'
PRIMARY = r'\bC[PEM][12]\b|CEPE|maternelle'
VOCATIONAL = r'\bCAP\b|\bBEP\b|\bBT\b|[Ff]ilière'
# Intitulés des droits et journal des visites, communs à toutes les écoles ; tarifs de 6ème créés par le jeu d'essai.
# Le résultat annuel commun reste tenu sur 20 : réinscription et bilan du primaire le disent.
ALLOWED = {'user_privileges', 'permission_matrix', 'login_history', 'comptabilite_hub', 'fee_config',
           'reinscription_admin', 'reinscription_ancien', 'primaire_annee', 'rapports_cio'}
TERMS = r'[Tt]rimestre|/ ?20\b|sur 20|[Cc]oefficient|[Cc]onseils? de classe|[Bb]ulletins? trim'


def visible(html):
    html = re.sub(r'<!--.*?-->|<(script|style)\b.*?</\1>', ' ', html, flags=re.S)
    html = re.sub(r'\b(?:placeholder|title|aria-label|value)="([^"]*)"', r'>\1<', html)
    return ' '.join(strip_tags(html).split())


class VocabularyTests(PrimaryCase):
    maxDiff = None

    def school_of(self, *types, name):
        self.department.name, self.department.short_name = name, name[:5]
        self.department.save()
        for pupil in (self.anna, self.bintou, self.carl):
            person = pupil.admission_student
            person.choosen_department = person.department_choice = self.department
            person.save()
        self.cm2.delete()
        SchoolConfiguration.objects.update_or_create(institute=self.institute, defaults=dict(
            types_enseignement=list(types), enseignement='general', nommage='lettres'))

    def leaks(self, pattern):
        """Pages du menu de la direction où le vocabulaire d'un autre enseignement apparaît encore."""
        request = RequestFactory().get('/')
        request.user, request.session = self.user, {}
        space, found = Workspace(request), {}
        for key in dict.fromkeys((item.route, item.query) for module in MODULES for item in module.items
                                 if not item.route.startswith(('payroll:', 'financial_documents:')) and item.show(space)):
            page = self.client.get(address(key[0]) + key[1])
            if page.status_code != 200 or 'html' not in page['Content-Type']:
                continue
            text = visible(page.content.decode())
            text = re.sub(r'\b(?:BT|BY)\W+(?:Bhoutan|Biélorussie)', '', text)  # codes de pays
            words = [text[max(0, m.start() - 40):m.end() + 40] for m in re.finditer(pattern, text)]
            if words and key[0] not in ALLOWED:
                found[key[0]] = words[:3]
        return found

    def test_primary(self):
        self.school_of('primaire', name='CE1 A')
        self.assertEqual(self.leaks('|'.join((SECONDARY, VOCATIONAL, TERMS))), {})

    def test_secondary(self):
        self.school_of('secondaire', name='5ème A')
        self.assertEqual(self.leaks('|'.join((PRIMARY, VOCATIONAL))), {})

    def test_professional(self):
        self.school_of('professionnel', name='CAP 1 Couture A')
        found = self.leaks('|'.join((PRIMARY, SECONDARY)))
        found.pop('inscription_complete', None)  # la classe précédente d'un élève de CAP peut être la 3ème
        self.assertEqual(found, {})
