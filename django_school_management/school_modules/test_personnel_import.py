from datetime import date, datetime, time
from importlib.util import find_spec
from io import BytesIO
from unittest import skipUnless

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook

from .personnel_models import ClockBadge, StaffDay, ZKTimeConfig
from .tests import SchoolModulesFixtureMixin


def workbook(*rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    book.active['A2'].number_format = '000'
    output = BytesIO()
    book.save(output)
    return output.getvalue()


class ZKTimeImportTests(SchoolModulesFixtureMixin, TestCase):
    def setUp(self):
        self.create_base_fixtures()
        self.institute.onboarding_completed = True
        self.institute.save()
        self.client.force_login(self.user)
        self.url = reverse('school_modules:zktime')
        self.config = ZKTimeConfig.objects.create(institute=self.institute, name='Entrée')
        ClockBadge.objects.create(institute=self.institute, user=self.user, badge='001')

    def upload(self, filename, content, action='upload', **options):
        return self.client.post(self.url, {
            'action': action, 'file': SimpleUploadedFile(filename, content), **options,
        })

    def test_preview_and_duplicate_import(self):
        data = b'PIN;Date;Time\n001;2025-01-10;17:15\n001;2025-01-10;08:10\n001;2025-01-10;08:10\n'
        check = self.upload('export.csv', data, action='preview')
        self.assertContains(check, '2 passage(s) distinct(s)')
        self.assertContains(check, 'Nouvelle journée')
        self.assertContains(check, '08:10:00')
        self.assertContains(check, '17:15:00')
        self.assertFalse(StaffDay.objects.exists())
        for _ in range(2):
            self.assertEqual(self.upload('export.csv', data).status_code, 302)
        self.assertEqual(StaffDay.objects.get().duration, '9 h 05')

    def test_preview_respects_manual_entry(self):
        StaffDay.objects.create(institute=self.institute, user=self.user, date=date(2025, 1, 10),
                                arrival_time=time(9, 15), source='Manuel')
        data = b'PIN;DateTime\n001;2025-01-10 08:10'
        response = self.upload('journal.csv', data, action='preview')
        self.assertContains(response, 'Saisie protégée')
        self.assertContains(response, '09:15:00')
        self.assertEqual(StaffDay.objects.get().arrival_time, time(9, 15))

    def test_csv_date_override_and_custom_headers(self):
        self.config.delimiter = 'comma'
        self.config.badge_column = 'Employee ID'
        self.config.time_column = 'Punch Time'
        self.config.save()
        rows = 'employee id,PUNCH TIME\n001,01/25/2025 06:35:12 PM'
        self.upload('journal.csv', rows.encode('utf-8-sig'), date_format='%m/%d/%Y')
        day = StaffDay.objects.get()
        self.assertEqual((day.date, day.arrival_time), (date(2025, 1, 25), time(18, 35, 12)))

    def test_utf16_tab_separate_custom_columns(self):
        self.config.delimiter = 'tab'
        self.config.time_column = 'Jour'
        self.config.save()
        data = 'Heure locale\tPIN\tJour\n06:24 PM\t001\t20/01/2025'.encode('utf-16')
        self.upload('journal.txt', data, date_format='%d/%m/%Y', hour_column='Heure locale')
        day = StaffDay.objects.get()
        self.assertEqual((day.date, day.arrival_time), (date(2025, 1, 20), time(18, 24)))
        self.assertIsNone(day.departure_time)

    def test_xlsx_typed_cells_and_leading_zeroes(self):
        data = workbook(['PIN', 'Date', 'Heure'], [1, date(2025, 1, 10), time(8, 10)])
        self.upload('journal.xlsx', data)
        self.upload('suite.xlsx', workbook(['PIN', 'DateTime'], ['001', datetime(2025, 1, 10, 17, 15)]))
        self.assertEqual(StaffDay.objects.get().duration, '9 h 05')

    @skipUnless(find_spec('xlrd') and find_spec('xlwt'), 'Module XLS facultatif absent')
    def test_legacy_excel(self):
        import xlwt
        book = xlwt.Workbook()
        sheet = book.add_sheet('Journal')
        sheet.write(0, 0, 'PIN')
        sheet.write(0, 1, 'DateTime')
        sheet.write(1, 0, '001')
        sheet.write(1, 1, datetime(2025, 1, 10, 8, 10), xlwt.easyxf(num_format_str='YYYY-MM-DD HH:MM'))
        raw = BytesIO()
        book.save(raw)
        self.upload('export.xls', raw.getvalue())
        self.assertEqual(StaffDay.objects.get().arrival_time, time(8, 10))

    def test_invalid_rows_never_persist(self):
        for name, data, message in [
            ('journal.csv', b'PIN;DateTime\n001;2025-01-10 08:00\n001;2025-01-10 25:15', 'Ligne 3'),
            ('journal.txt', b'PIN;DateTime;extra\n001;2025-01-10 08:00;X', 'en-têtes'),
            ('journal.xlsx', workbook(['PIN', 'DateTime'], ['001', '=NOW()']), 'formules'),
            ('journal.xlsx', b'illisible', 'illisible'),
            ('journal.csv', b'PIN;DateTime\n001;2999-01-10 08:00', 'date future'),
        ]:
            with self.subTest(message=message):
                self.assertContains(self.upload(name, data), message)
                self.assertFalse(StaffDay.objects.exists())
