"""Render role menus to a private temporary directory using only synthetic data."""
import json
import logging
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.test'
import django
django.setup()
from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django_school_management.school_modules.test_desps import xlsx
from django_school_management.school_modules.personnel_models import ClockBadge, ZKTimeConfig
from django_school_management.school_modules.models import TeacherAssignment, UserSchoolMembership
from django_school_management.school_modules.tests import SchoolModulesFixtureMixin

logging.disable(logging.CRITICAL)
if connection.vendor != 'sqlite' or connection.settings_dict['NAME'] != ':memory:':
    raise RuntimeError('SQLite in memory required')
connection.settings_dict['TEST']['MIGRATE'] = False
connection.creation.create_test_db(verbosity=0, serialize=False)
fixture = SchoolModulesFixtureMixin()
fixture.create_base_fixtures()
school = fixture.institute
school.onboarding_completed = True
school.save()
TeacherAssignment.objects.create(teacher=fixture.teacher, subject=fixture.subject, batch=fixture.batch)
User = get_user_model()
ZKTimeConfig.objects.create(institute=school, name='Entrée')
ClockBadge.objects.create(institute=school, user=fixture.user, badge='001')
roles = dict(User.REQUESTED_ACCOUNT_TYPE_CHOICES)
roles.update(UserSchoolMembership.ROLE_CHOICES)
roles['superadmin'] = 'Super-Admin'
output = Path(sys.argv[1])
output.mkdir(mode=0o700, exist_ok=False)
errors = []
for role in roles:
    admin = role == 'superadmin'
    user = User.objects.create(
        email=role+'@example.test', username='mobile_'+role, is_active=True, approval_status='a',
        institute=None if admin else school, requested_role=role, is_superuser=admin, is_staff=admin,
        employee_or_student_id={'teacher': fixture.teacher.employee_id, 'student':'MAT001'}.get(role))
    if role in dict(UserSchoolMembership.ROLE_CHOICES):
        UserSchoolMembership.objects.create(institute=school, user=user, role=role)
    client = Client(raise_request_exception=False)
    client.force_login(user)
    home = '/platform/' if admin else '/dashboard/'
    if role == 'subscriber':
        response = client.get(home, follow=True)
        if response.status_code != 200 or response.request['PATH_INFO'] == home:
            raise RuntimeError('Unexpected subscriber access', response.status_code, response.redirect_chain)
        home = response.request['PATH_INFO']
    pages = [home]
    manifest = []
    for url in pages:
        if url.endswith('#preview'):
            response = client.post(url.split('#')[0], {
                'action': 'preview', 'file': SimpleUploadedFile('test.csv', b'PIN;DateTime\n001;2025-01-10 08:10'),
            })
        elif url.endswith('#check'):
            response = client.post(url.split('#')[0], {
                'action': 'check', 'code':'000190',
                'reference':xlsx(['Matricule','Code établissement','Photo'],['MAT001','000190','Non']),
            })
        else:
            response = client.get(url)
        if response.status_code != 200 or 'text/html' not in response['Content-Type']:
            errors.append((role,url))
            print('SKIP', role, url, response.status_code, response.get('Location',''), flush=True)
            continue
        if url == home and role != 'subscriber':
            soup = BeautifulSoup(response.content, 'html.parser')
            for a in soup.select('#schoolNavigation a[href], #schoolShortcuts a[href], #saasSidebar a[href]'):
                link = a['href'].split('#', 1)[0]
                if (link.startswith('/') and not urlsplit(link).netloc and link not in pages
                        and 'logout' not in link and not link.startswith('/admin/')):
                    pages.append(link)
            for name, fragment in [('zktime','#preview'),('desps','#check')]:
                path = reverse('school_modules:'+name)
                if path in pages:
                    pages.append(path+fragment)
        filename = f'{role}-{len(manifest)}.html'
        (output / filename).write_bytes(response.content)
        manifest.append([filename,url])
    (output / (role+'.json')).write_text(json.dumps(manifest))
    print(role,len(manifest),flush=True)

sys.exit(bool(errors))
