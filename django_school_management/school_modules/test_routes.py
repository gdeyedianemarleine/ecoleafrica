"""Robot de parcours : aucune erreur 500, aucun lien mort, aucun formulaire vers une adresse inexistante."""
import logging
import re
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urljoin, urlsplit

from django.urls import Resolver404, get_resolver, resolve, reverse

from .models import FamilyLink, FeeInvoice, TuitionPayment
from .test_modules_ecole import SchoolCase

# Adresses sans page, fichiers, console de la plateforme et sorties de session.
IGNORED = re.compile(r'^/(static|media|admin|superadmin|metrics|__debug__)|logout|deconnexion')
FORBIDDEN = ('Bientôt disponible', 'bientôt disponible', '{{ ', '{% ', '>None<')


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.forms = [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and attrs.get('href'):
            self.links.append(attrs['href'].strip())
        if tag == 'form':
            self.forms.append(attrs.get('action') or '')


def named_routes(pk, patterns=None, prefix=''):
    """Toutes les adresses nommées de l'application, avec un identifiant réel."""
    for item in patterns if patterns is not None else get_resolver().url_patterns:
        space = getattr(item, 'namespace', None)
        if hasattr(item, 'url_patterns'):
            if space not in ('admin', 'platform_admin', 'djdt'):
                yield from named_routes(pk, item.url_patterns, prefix + (space + ':' if space else ''))
        elif item.name:
            converters = getattr(item.pattern, 'converters', {})
            values = {key: pk if type(value).__name__ == 'IntConverter' else 'x' for key, value in converters.items()}
            try:
                yield reverse(prefix + item.name, kwargs=values)
            except Exception:  # adresse à motif particulier : atteinte par les liens
                continue


class RouteTests(SchoolCase):
    def setUp(self):
        super().setUp()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.client.raise_request_exception = False
        FeeInvoice.objects.create(
            institute=self.institute, student=self.student, invoice_number='ROUTE-1', status='issued',
            issue_date=date.today(), due_date=date.today() + timedelta(days=9), invoice_type='tuition',
            total_amount=10000)
        TuitionPayment.objects.create(
            student=self.student, amount=5000, receipt_number='ROUTE-2', ac_session=self.session)

    def crawl(self, start, extra=()):
        queue = [(start, 'départ'), *((path, 'route') for path in extra)]
        seen, problems, opened = set(), [], 0
        while queue:
            address, source = queue.pop(0)
            parts = urlsplit(address)
            if parts.netloc not in ('', 'testserver') or IGNORED.search(parts.path):
                continue
            path = parts.path + ('?' + parts.query if parts.query else '')
            try:
                match = resolve(parts.path)
                # Une adresse et ses réglages suffisent : inutile d'ouvrir chaque élève ou chaque page de liste.
                key = (match.view_name or match.route, tuple(sorted({k for k, _ in parse_qsl(parts.query)})))
            except Resolver404:
                problems.append((source, path, 'adresse inexistante'))
                continue
            if key in seen:
                continue
            seen.add(key)
            page = self.client.get(path)
            opened += 1
            if page.status_code >= 500:
                problems.append((source, path, page.status_code))
            elif page.status_code == 404 and source != 'route':
                problems.append((source, path, 404))
            elif page.status_code in (301, 302):
                queue.append((urljoin(path, page['Location']), 'route' if source == 'route' else path))
            if page.status_code != 200 or page.streaming or 'html' not in page.get('Content-Type', ''):
                continue
            html = page.content.decode()
            text = re.sub(r'<(script|style).*?</\1>', '', html, flags=re.S)
            problems += [(path, word, 'texte interdit') for word in FORBIDDEN if word in text]
            found = Links()
            found.feed(html)
            for link in found.links:
                if link == '#':
                    problems.append((path, '#', 'lien sans destination'))
                elif not link.startswith(('#', 'mailto:', 'tel:', 'javascript:', 'data:', 'blob:', 'sms:')):
                    queue.append((urljoin('http://testserver' + path, link), path))
            for action in found.forms:
                target = urlsplit(urljoin('http://testserver' + path, action))
                try:
                    if target.netloc == 'testserver':
                        resolve(target.path)
                except Resolver404:
                    problems.append((path, target.path, 'formulaire sans destination'))
        self.assertEqual(problems, [])
        return opened

    def test_management(self):
        self.assertGreater(self.crawl('/dashboard/', named_routes(self.student.pk)), 200)

    def test_public_pages(self):
        self.client.logout()
        self.crawl('/', ('/accounts/login/', reverse('parents:login'), reverse('password_reset')))

    def test_teacher(self):
        self.other_user.institute = self.institute
        self.other_user.employee_or_student_id = self.teacher.employee_id
        self.other_user.save()
        self.client.force_login(self.other_user)
        self.crawl('/dashboard/')

    def test_accountant(self):
        self.client.force_login(self.agent('caisse', 'accountant'))
        self.assertGreater(self.crawl('/dashboard/'), 15)

    def test_student(self):
        pupil = self.agent('eleve', 'student')
        pupil.employee_or_student_id = self.student.registration_number
        pupil.save()
        self.client.force_login(pupil)
        self.assertGreater(self.crawl('/dashboard/'), 5)

    def test_parent(self):
        parent = self.agent('parent', 'parent')
        FamilyLink.objects.create(parent=parent, institute=self.institute, student=self.student)
        self.client.force_login(parent)
        self.assertGreater(self.crawl(reverse('parents:home')), 5)
