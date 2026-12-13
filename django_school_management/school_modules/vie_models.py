from django.conf import settings
from django.db import models


class DailyAttendance(models.Model):
    class Status(models.TextChoices):
        PRESENT = 'present', 'Présent'
        ABSENT = 'absent', 'Absent'
        LATE = 'late', 'En retard'
        EXCUSED = 'excused', 'Absence justifiée'

    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    department = models.ForeignKey('academics.Department', null=True, on_delete=models.SET_NULL)
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE)
    day = models.DateField(db_index=True)
    status = models.CharField(max_length=10, choices=Status.choices)
    note = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-day']
        constraints = [
            models.UniqueConstraint(fields=['institute', 'student', 'day'], name='unique_daily_attendance'),
        ]


class SchoolAnnouncement(models.Model):
    institute = models.ForeignKey('institute.InstituteProfile', on_delete=models.CASCADE)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    audience = models.TextField()
    title = models.CharField(max_length=150)
    body = models.TextField(max_length=4000)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-sent_at', '-pk']


class AnnouncementReceipt(models.Model):
    """Destinataires fixés à la publication, même en cas de changement de classe."""

    announcement = models.ForeignKey(SchoolAnnouncement, related_name='receipts', on_delete=models.CASCADE)
    student = models.ForeignKey('students.Student', on_delete=models.CASCADE)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['announcement', 'student'], name='unique_announcement_receipt'),
        ]
