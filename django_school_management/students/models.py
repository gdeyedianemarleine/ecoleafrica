from model_utils.models import TimeStampedModel
from django_prometheus.models import ExportModelOperationsMixin

from django.db import (
    models, OperationalError, 
    IntegrityError, transaction
)
from django.conf import settings
from django_school_management.academics.models import (
    Department, Semester,
    AcademicSession, Batch, 
    TempSerialID
)
from django_school_management.institute.models import City, InstituteProfile
from django_school_management.teachers.models import Teacher
from .utils import model_help_texts


class StudentManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(
            is_alumni=False,
            is_dropped=False
        )


class AlumniManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(
            is_alumni=True
        )


class StudentBase(TimeStampedModel):
    TRIBAL_STATUS = (
        (1, 'Yes'),
        (0, 'No'),
    )
    CHILDREN_OF_FREEDOM_FIGHTER = (
        (1, 'Yes'),
        (0, 'No'),
    )
    name = models.CharField(model_help_texts.STUDENT_BASE_NAME, max_length=100)
    photo = models.ImageField(upload_to='students/applicant/')
    fathers_name = models.CharField(model_help_texts.STUDENT_BASE_FATHER_NAME, max_length=100)
    mothers_name = models.CharField(model_help_texts.STUDENT_BASE_MOTHER_NAME, max_length=100)
    date_of_birth = models.DateField(blank=True, null=True)
    email = models.EmailField()
    city = models.ForeignKey(
        City,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='students',
    )
    current_address = models.TextField()
    permanent_address = models.TextField()
    mobile_number = models.CharField(max_length=11)
    guardian_mobile_number = models.CharField(max_length=11)
    tribal_status = models.PositiveSmallIntegerField(
        choices=TRIBAL_STATUS, default=0
    )
    children_of_freedom_fighter = models.PositiveSmallIntegerField(
        choices=TRIBAL_STATUS, default=0
    )
    department_choice = models.ForeignKey(
        Department,
        on_delete=models.CASCADE
    )
    class Meta:
        abstract = True

    def __str__(self):
        return self.name


class CounselingComment(ExportModelOperationsMixin('counseling_comment'), TimeStampedModel):
    counselor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE, null=True
    )
    registrant_student = models.ForeignKey(
        'AdmissionStudent',
        on_delete=models.CASCADE, null=True
    )
    comment = models.CharField(max_length=150)

    def __str__(self):
        date = self.created.strftime("%d %B %Y")
        return self.comment
    
    class Meta:
        ordering = ['-created', ]


class AdmissionStudent(ExportModelOperationsMixin('admission_student'), StudentBase):
    APPLICATION_TYPE_CHOICE = (
        ('1', 'Online'),
        ('2', 'Offline')
    )
    EXAM_NAMES = (
        ('HSC', 'Baccalauréat'),
        ('SSC', 'BEPC'),
        ('DAKHIL', 'Examen d’école franco-arabe'),
        ('VOCATIONAL', 'Diplôme professionnel'),
    )
    gender = models.CharField(
        max_length=1,
        choices=(('M', 'Male'), ('F', 'Female')),
        blank=True,
        null=True,
        help_text='Gender (Male/Female).',
    )
    counseling_by = models.ForeignKey(
        Teacher, related_name='counselors',
        on_delete=models.CASCADE, null=True
    )
    counsel_comment = models.ManyToManyField(
        CounselingComment, blank=True
    )
    choosen_department = models.ForeignKey(
        Department, related_name='admission_students',
        on_delete=models.CASCADE,
        blank=True, null=True
    )
    exam_name = models.CharField(
        choices=EXAM_NAMES,
        max_length=10,
        blank=True,
        null=True,
    )
    passing_year = models.CharField(max_length=4, blank=True, null=True)
    group = models.CharField(max_length=15, blank=True, null=True)
    board = models.CharField(max_length=100, blank=True, null=True)
    ssc_roll = models.CharField(max_length=10, blank=True, null=True)
    ssc_registration = models.CharField(max_length=12, blank=True, null=True)
    gpa = models.DecimalField(
        decimal_places=2,
        max_digits=4,
        blank=True,
        null=True,
    )
    marksheet_image = models.ImageField(
        model_help_texts.ADMISSION_STUDENT_MARKSHEET_IMAGE,
        upload_to='students/applicants/marksheets/',
        blank=True, null=True
    )
    admission_policy_agreement = models.BooleanField(
        model_help_texts.ADMISSION_STUDENT_ADMISSION_POLICY_AGGREMENT_TEXT,
        default=False
    )
    admitted = models.BooleanField(default=False)
    admission_date = models.DateField(blank=True, null=True)
    paid = models.BooleanField(default=False)
    application_type = models.CharField(
        max_length=1,
        choices=APPLICATION_TYPE_CHOICE,
        default='1'
    )
    migration_status = models.CharField(
        max_length=255,
        blank=True, null=True
    )
    rejected = models.BooleanField(default=False)
    assigned_as_student = models.BooleanField(default=False)
    # School/madrasah: class applying for (1-10). JSC/JDC section shown when >= 9.
    applying_for_class = models.PositiveSmallIntegerField(
        blank=True, null=True,
        help_text='For school/madrasah: class level (1-10). JSC/JDC fields shown for 9-10.',
    )
    # Polytechnic BD: when HSC Science, can admit directly to 4th semester.
    admit_to_semester = models.PositiveSmallIntegerField(
        blank=True, null=True,
        help_text='Polytechnic: 1 or 4 (when HSC Science eligible for direct 4th sem).',
    )

    def __str__(self):
        return f"{self.name}"

    def save(self, *args, **kwargs):
        # Migration status (department change) only relevant for polytechnic counselling flow
        if self.choosen_department and self.department_choice != self.choosen_department:
            institute = getattr(self.department_choice, 'institute', None)
            if institute and institute.is_polytechnic:
                self.migration_status = (
                    f'From {self.department_choice} to {self.choosen_department}'
                )
        super().save(*args, **kwargs)


class Student(ExportModelOperationsMixin('student'), TimeStampedModel):
    admission_student = models.ForeignKey(
        AdmissionStudent,
        on_delete=models.CASCADE
    )
    roll = models.CharField(max_length=20, unique=True, blank=True, null=True)
    registration_number = models.CharField(max_length=20, unique=True, blank=True, null=True)
    temp_serial = models.CharField(max_length=50, blank=True, null=True)
    temporary_id = models.CharField(max_length=50, blank=True, null=True)
    semester = models.ForeignKey(
        Semester, on_delete=models.CASCADE)
    ac_session = models.ForeignKey(
        AcademicSession, on_delete=models.CASCADE,
        blank=True, null=True
    )
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE,
        blank=True, null=True, related_name='students'
    )
    guardian_mobile = models.CharField(max_length=11, blank=True, null=True)
    admitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL, null=True
    )
    is_alumni = models.BooleanField(default=False)
    is_dropped = models.BooleanField(default=False)

    # Managers
    objects = StudentManager()
    alumnus = AlumniManager()

    class Meta:
        ordering = ['semester', 'roll', 'registration_number']

    def __str__(self):
        return '{} ({}) semester {} dept.'.format(
            self.admission_student.name,
            self.semester,
            self.admission_student.choosen_department
        )

    def _find_last_admitted_student_serial(self):
        # What is the last temp_id for this year, dept?
        item_serial_obj = TempSerialID.objects.filter(
            department=self.admission_student.choosen_department,
            year=self.ac_session,
        ).order_by('serial').last()

        if item_serial_obj:
            # Return last temp_id
            serial_number = item_serial_obj.serial
            return int(serial_number)
        else:
            # If no temp_id object for this year and department found
            # return 0
            return 0
    
    def get_temp_id(self):
        # Get current year (academic) last two digit
        year_digits = str(self.ac_session.year)[-2:]
        # Get batch of student's department
        batch_digits = self.batch.number
        # Get department code
        department_code = self.admission_student.choosen_department.code
        # Get admission serial of student by department
        temp_serial_key = self.temp_serial
        # return something like: 21-15-666-15
        temp_id = f'{year_digits}-{batch_digits}-' \
                    f'{department_code}-{temp_serial_key}'
        return temp_id

    def save(self, *args, **kwargs):
        # Check if chosen_dept == batch.dept is same or not.
        if self.admission_student.choosen_department != self.batch.department:
            raise OperationalError(
                f'Cannot assign {self.admission_student.choosen_department} '
                f'departments student to {self.batch.department} department.')
        elif self.admission_student.choosen_department == self.batch.department:
            # Set AdmissionStudent assigned_as_student=True
            self.admission_student.assigned_as_student = True
            self.admission_student.save()

        # Create temporary id for student id if temporary_id is not set yet.
        if not self.temp_serial or not self.temporary_id:
            last_temp_id = self._find_last_admitted_student_serial()
            current_temp_id = str(last_temp_id + 1)
            self.temp_serial = current_temp_id
            self.temporary_id = self.get_temp_id()
            super().save(*args, **kwargs)
            try:
                with transaction.atomic():  
                    temp_serial_id = TempSerialID.objects.create(
                        student=self,
                        department=self.admission_student.choosen_department,
                        year=self.ac_session,
                        serial=current_temp_id
                    )
                    temp_serial_id.save()
            except IntegrityError:
                pass
        else:
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """ Override delete method """
        # If student is deleted, AdmissionStudent.assigned_as_student
        # should be false.
        self.admission_student.assigned_as_student = False
        self.admission_student.save(*args, **kwargs)


class RegularStudent(ExportModelOperationsMixin('regular_student'), TimeStampedModel):
    student = models.ForeignKey(Student, on_delete=models.CASCADE)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, 
        on_delete=models.CASCADE
    )
    semester = models.ForeignKey(
        Semester, on_delete=models.CASCADE)

    def __str__(self):
        return f"{self.student.name} {self.semester}"


# =====================================================================
# Module d'inscription / réinscription (ÉCOLE PRO AFRICA - établissements ivoiriens)
# =====================================================================

# Années des diplômes professionnels ; l’école précise la spécialité dans ses filières.
VOCATIONAL_LEVELS = [(f'{diploma}{year}', f'{diploma} {year}')
                     for diploma in ('CAP', 'BEP', 'BT', 'BP') for year in range(1, 5)]


class Enrollment(TimeStampedModel):
    """
    Dossier d'inscription / réinscription / transfert d'un élève.
    Pilotage du processus multi-étapes avec état de brouillon, soumission,
    validation administrative et paiement.
    """
    ENROLLMENT_TYPE_CHOICES = [
        ('new', 'Nouvelle inscription'),
        ('re', 'Réinscription'),
        ('transfer', 'Transfert'),
    ]
    STATUS_CHOICES = [
        ('draft', 'Brouillon'),
        ('submitted', 'Soumis'),
        ('under_review', 'En cours de validation'),
        ('approved', 'Approuvé'),
        ('rejected', 'Rejeté'),
        ('completed', 'Terminé'),
    ]
    LEVEL_CHOICES = [
        ('PS', 'Petite Section'), ('MS', 'Moyenne Section'), ('GS', 'Grande Section'),
        ('CP', 'CP'), ('CE1', 'CE1'), ('CE2', 'CE2'), ('CM1', 'CM1'), ('CM2', 'CM2'),
        ('6eme', '6ème'), ('5eme', '5ème'), ('4eme', '4ème'), ('3eme', '3ème'),
        ('2nde', '2nde'), ('1ere', '1ère'), ('Tle', 'Terminale'),
        *VOCATIONAL_LEVELS,
    ]
    GENDER_CHOICES = [
        ('M', 'Mâle'),
        ('F', 'Femme'),
    ]
    ORPHAN_STATUS_CHOICES = [
        ('full', 'Orphelin(e) plein'),
        ('partial', 'Orphelin(e) partiel'),
        ('none', 'Aucun'),
    ]
    SCHOLARSHIP_STATUS_CHOICES = [
        ('none', 'Non boursier'),
        ('full', 'Boursier plein'),
        ('partial', 'Boursier partiel'),
    ]

    institute = models.ForeignKey(
        InstituteProfile, on_delete=models.CASCADE, related_name='enrollments')
    student = models.ForeignKey(
        Student, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='enrollments',
        help_text='Élève existant (cas réinscription/transfert).')
    admission_student = models.ForeignKey(
        AdmissionStudent, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='enrollments',
        help_text='Dossier d\'admission en ligne lié (cas nouvelle inscription).')
    enrollment_type = models.CharField(
        max_length=10, choices=ENROLLMENT_TYPE_CHOICES, default='new')
    status = models.CharField(
        max_length=15, choices=STATUS_CHOICES, default='draft')
    academic_session = models.ForeignKey(
        AcademicSession, on_delete=models.CASCADE, related_name='enrollments')
    department = models.ForeignKey(
        Department, on_delete=models.CASCADE, related_name='enrollments')
    level = models.CharField(max_length=10, choices=LEVEL_CHOICES)
    batch = models.ForeignKey(
        Batch, on_delete=models.CASCADE, related_name='enrollments',
        null=True, blank=True)
    semester = models.ForeignKey(
        Semester, on_delete=models.CASCADE, related_name='enrollments',
        null=True, blank=True)
    # === Informations personnelles (depuis formulaire HTML) ===
    full_name = models.CharField(
        max_length=150, default='',
        help_text='Nom complet de l\'élève.')
    fathers_name = models.CharField(
        max_length=100, blank=True, null=True,
        help_text='Nom du père.')
    mothers_name = models.CharField(
        max_length=100, blank=True, null=True,
        help_text='Nom de la mère.')
    gender = models.CharField(
        max_length=1, choices=GENDER_CHOICES, blank=True, null=True,
        help_text='Sexe de l\'élève (M/F).')
    date_of_birth = models.DateField(blank=True, null=True)
    place_of_birth = models.CharField(
        max_length=100, blank=True, null=True,
        help_text='Lieu de naissance.')
    nationality = models.CharField(
        max_length=50, blank=True, null=True,
        help_text='Nationalité.')
    current_address = models.TextField(
        blank=True, null=True,
        help_text='Adresse actuelle (commune/quartier).')
    permanent_address = models.TextField(
        blank=True, null=True,
        help_text='Adresse permanente.')
    mobile_number = models.CharField(
        max_length=15, blank=True, null=True,
        help_text='Téléphone de l\'élève.')
    # === Informations scolaires ===
    matricule = models.CharField(
        max_length=30, unique=True, blank=True, null=True,
        help_text='Matricule interne généré automatiquement.')
    previous_school = models.CharField(
        max_length=255, blank=True, null=True,
        help_text='Ancien établissement (cas transfert).')
    previous_level = models.CharField(
        max_length=10, blank=True, null=True,
        help_text='Dernier niveau fréquenté.')
    gpa = models.DecimalField(
        decimal_places=2, max_digits=4,
        blank=True, null=True,
        help_text='Moyenne générale obtenue.')
    ssc_roll = models.CharField(
        max_length=10, blank=True, null=True,
        help_text='Numéro de roll du diplôme.')
    ssc_registration = models.CharField(
        max_length=12, blank=True, null=True,
        help_text='Numéro d\'inscription du diplôme.')
    # === Statuts ===
    is_scholarship = models.CharField(
        max_length=10, choices=SCHOLARSHIP_STATUS_CHOICES, default='none',
        help_text='Statut boursier.')
    orphan_status = models.CharField(
        max_length=10, choices=ORPHAN_STATUS_CHOICES, default='none',
        help_text='Statut d\'orphelin.')
    assigned_status = models.CharField(
        max_length=1,
        choices=(
            ('Y', 'Affecté'),
            ('N', 'Non affecté'),
        ),
        default='N',
        help_text='Statut d\'affectation (affecté/non affecté).'
    )
    # === Informations supplémentaires ===
    has_sibling = models.BooleanField(default=False)
    sibling_name = models.CharField(max_length=100, blank=True, null=True)
    medical_notes = models.TextField(blank=True, null=True)
    transport_needed = models.BooleanField(default=False)
    canteen_needed = models.BooleanField(default=False)
    # === Informations financières ===
    total_fees = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text='Frais scolaires totaux calculés.')
    fees_paid = models.DecimalField(
        max_digits=10, decimal_places=2, default=0)
    # === Administration ===
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        blank=True, related_name='approved_enrollments')
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, null=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name='created_enrollments')

    class Meta:
        ordering = ['-created']
        verbose_name = 'Dossier d\'inscription'
        verbose_name_plural = 'Dossiers d\'inscription'
        unique_together = ['student', 'academic_session']

    def __str__(self):
        return f'{self.matricule or self.pk} - {self.get_level_display()} - {self.institute.name}'

    @property
    def is_paid(self):
        return self.fees_paid >= self.total_fees

    @property
    def balance(self):
        return max(self.total_fees - self.fees_paid, 0)

    def generate_matricule(self):
        if self.matricule:
            return self.matricule
        year_digits = str(self.academic_session.year)[-2:]
        dept_code = str(self.department.code) if self.department.code else '00'
        level_code = self.level
        last = Enrollment.objects.filter(
            institute=self.institute,
            academic_session=self.academic_session,
            department=self.department,
        ).exclude(pk=self.pk).count()
        serial = str(last + 1).zfill(4)
        self.matricule = f'{year_digits}-{dept_code}-{level_code}-{serial}'
        return self.matricule

    def save(self, *args, **kwargs):
        if not self.matricule and self.status != 'draft':
            self.generate_matricule()
        super().save(*args, **kwargs)


class EnrollmentGuardian(TimeStampedModel):
    """Responsable légal lié à un dossier d'inscription."""
    RELATION_CHOICES = [
        ('father', 'Père'),
        ('mother', 'Mère'),
        ('guardian', 'Tuteur'),
        ('other', 'Autre'),
    ]
    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.CASCADE, related_name='guardians')
    full_name = models.CharField(max_length=150)
    relation = models.CharField(max_length=15, choices=RELATION_CHOICES)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True, null=True)
    profession = models.CharField(max_length=100, blank=True, null=True)
    address = models.TextField(blank=True, null=True)
    is_primary = models.BooleanField(default=False)
    receives_invoice = models.BooleanField(default=True)

    class Meta:
        ordering = ['-is_primary', 'full_name']
        verbose_name = 'Responsable légal'
        verbose_name_plural = 'Responsables légaux'

    def __str__(self):
        return f'{self.full_name} ({self.get_relation_display()})'


class EnrollmentDocument(TimeStampedModel):
    """Pièce justificative téléversée pour un dossier d'inscription."""
    DOCUMENT_TYPE_CHOICES = [
        ('birth_certificate', 'Acte de naissance'),
        ('school_certificate', 'Certificat de scolarité'),
        ('report_card', 'Bulletin scolaire'),
        ('transfer_certificate', 'Attestation de transfert'),
        ('id_photo', 'Photo d\'identité'),
        ('medical_certificate', 'Certificat médical'),
        ('national_id', 'CNI / Attestation d\'identité'),
        ('family_book', 'Livret de famille'),
        ('other', 'Autre'),
    ]
    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.CASCADE, related_name='documents')
    document_type = models.CharField(max_length=30, choices=DOCUMENT_TYPE_CHOICES)
    file = models.FileField(upload_to='enrollments/documents/')
    is_verified = models.BooleanField(default=False)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    note = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['document_type']
        verbose_name = 'Pièce justificative'
        verbose_name_plural = 'Pièces justificatives'

    def __str__(self):
        return f'{self.get_document_type_display()} - {self.enrollment.matricule}'


class EnrollmentFee(TimeStampedModel):
    """Frais scolaires calculés pour un dossier d'inscription."""
    FEE_TYPE_CHOICES = [
        ('registration', 'Frais d\'inscription'),
        ('tuition', 'Scolarité'),
        ('canteen', 'Cantines'),
        ('transport', 'Transport'),
        ('uniform', 'Tenue'),
        ('other', 'Autre'),
    ]
    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.CASCADE, related_name='fees')
    fee_type = models.CharField(max_length=20, choices=FEE_TYPE_CHOICES)
    label = models.CharField(max_length=150)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    is_mandatory = models.BooleanField(default=True)
    academic_session = models.ForeignKey(
        AcademicSession, on_delete=models.CASCADE, null=True, blank=True)

    class Meta:
        verbose_name = 'Frais scolaire'
        verbose_name_plural = 'Frais scolaires'

    def __str__(self):
        return f'{self.label} - {self.amount} F'


class Installment(TimeStampedModel):
    """Échéancier de paiement des frais scolaires."""
    enrollment = models.ForeignKey(
        Enrollment, on_delete=models.CASCADE, related_name='installments')
    due_date = models.DateField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    is_paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        blank=True)
    receipt_number = models.CharField(max_length=50, blank=True, null=True)

    class Meta:
        ordering = ['due_date']
        verbose_name = 'Échéance'
        verbose_name_plural = 'Échéancier de paiement'

    def __str__(self):
        return f'Échéance {self.due_date} - {self.amount} F'


class PrivatePortrait(models.Model):
    """Contenu JPEG privé. La référence est portée par AdmissionStudent.photo."""
    name = models.CharField(primary_key=True, max_length=100)
    image = models.BinaryField()
    created = models.DateTimeField(auto_now_add=True)
