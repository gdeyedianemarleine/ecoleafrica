from model_utils.models import TimeStampedModel
from django_prometheus.models import ExportModelOperationsMixin

from django.db import models
from django.conf import settings
from django.urls import reverse

from django_school_management.students.models import Student
from django_school_management.academics.models import AcademicSession, Subject, Semester, Department


class Exam(ExportModelOperationsMixin('exam'), TimeStampedModel):
    EXAM_CHOICES = (
        ('m', 'Mid Term'),
        ('f', 'Final')
    )
    exam_name = models.CharField(
        max_length=1,
        choices=EXAM_CHOICES
    )
    exam_date = models.DateTimeField()

    def __str__(self):
        return f'{self.get_exam_name_display()} - \
            {self.exam_date.year}'


class CurrentResultManager(models.Manager):
    """Notes de l'année en cours de chaque élève. Une réinscription conserve les années passées à part."""

    def get_queryset(self):
        return super().get_queryset().filter(
            models.Q(ac_session=models.F('student__ac_session')) | models.Q(ac_session=None))


class Result(ExportModelOperationsMixin('result'), TimeStampedModel):
    student = models.ForeignKey(
        Student,
        on_delete=models.CASCADE,
        related_name='results'
    )
    semester = models.ForeignKey(
        Semester,
        on_delete=models.CASCADE
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE
    )
    # Vide seulement si l'élève n'a pas d'année scolaire.
    ac_session = models.ForeignKey(
        AcademicSession, on_delete=models.PROTECT, blank=True, null=True, editable=False, related_name='+')
    exam = models.ForeignKey(
        Exam, on_delete=models.CASCADE,
        blank=True, null=True
    )
    practical_marks = models.SmallIntegerField(
        blank=True,
        null=True
    )
    theory_marks = models.SmallIntegerField(
        blank=True,
        null=True
    )
    total_marks = models.SmallIntegerField(
        blank=True,
        null=True
    )

    objects = CurrentResultManager()
    every_year = models.Manager()

    class Meta:
        base_manager_name = 'every_year'
        constraints = [
            models.UniqueConstraint(fields=['student', 'semester', 'subject', 'ac_session'], name='unique_result_year'),
            models.UniqueConstraint(fields=['student', 'semester', 'subject'], condition=models.Q(ac_session=None),
                                    name='unique_result_without_year'),
        ]

    def __str__(self):
        return f'{self.student} | {self.subject} | {self.total_marks}'
    
    def save(self, *args, **kwargs):
        if self.theory_marks and self.practical_marks:
            self.total_marks = self.practical_marks + self.theory_marks
        elif self.practical_marks and not self.theory_marks:
            self.total_marks = self.practical_marks
        else:
            self.total_marks = self.theory_marks
        if self.ac_session_id is None and self.student.ac_session_id:
            self.ac_session_id = self.student.ac_session_id
            if kwargs.get('update_fields') is not None:
                kwargs['update_fields'] = {*kwargs['update_fields'], 'ac_session'}
        super().save(*args, **kwargs)


class SubjectGroup(ExportModelOperationsMixin('subject_group'), TimeStampedModel):
    """ Keep track of group of subjects that belongs to a
    department, semester
    """
    department = models.ForeignKey(
        Department,
        related_name='subjects',
        on_delete=models.DO_NOTHING
    )
    semester = models.ForeignKey(
        Semester,
        related_name='subjects',
        on_delete=models.CASCADE
    )
    subjects = models.ManyToManyField(Subject, blank=True)

    def __str__(self):
        return f'{self.department} - {self.semester}'
    
    def get_subjects(self):
        return " | ".join([str(sg) for sg in self.subjects.all()])

    def create_resource(self):
        return reverse('result:create_subject_group')
