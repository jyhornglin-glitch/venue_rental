from django.db import models, transaction
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.utils import timezone
from reservations.models import Venue, Reservation


class CommunityEvent(models.Model):
    """社區行事曆活動模型（支援與道場場地預約原子化連動，或設定外部地點）"""

    class Category(models.TextChoices):
        PRACTICE = 'PRACTICE', '精進共修'
        CHARITY = 'CHARITY', '慈善訪視'
        MEDICAL = 'MEDICAL', '醫療義診'
        EDUCATION = 'EDUCATION', '教育人文'
        ECO = 'ECO', '環保實作'
        COMMUNITY = 'COMMUNITY', '社區活動'
        OTHER = 'OTHER', '其他'

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', '草稿'
        PENDING = 'PENDING', '待審核申請'
        PUBLISHED = 'PUBLISHED', '已發佈'
        CANCELLED = 'CANCELLED', '已取消'

    title = models.CharField(max_length=150, verbose_name="活動名稱")
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.COMMUNITY,
        db_index=True,
        verbose_name="活動類別"
    )
    description = models.TextField(blank=True, verbose_name="活動說明")
    start_time = models.DateTimeField(db_index=True, verbose_name="活動開始時間")
    end_time = models.DateTimeField(db_index=True, verbose_name="活動結束時間")

    is_external = models.BooleanField(default=False, verbose_name="是否為道場外地點")
    custom_location = models.CharField(max_length=200, blank=True, verbose_name="外部/自訂地點")

    venues = models.ManyToManyField(
        Venue,
        blank=True,
        related_name='community_events',
        verbose_name="使用道場場地"
    )
    linked_reservations = models.ManyToManyField(
        Reservation,
        blank=True,
        related_name='community_events',
        verbose_name="連動場地預約"
    )

    organizer = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='organized_events',
        verbose_name="主辦/承辦人"
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PUBLISHED,
        db_index=True,
        verbose_name="活動狀態"
    )
    is_public = models.BooleanField(default=True, db_index=True, verbose_name="公開於社區行事曆")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="建立時間")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="最後更新時間")

    class Meta:
        verbose_name = "社區活動"
        verbose_name_plural = "社區活動列表"
        ordering = ['start_time']

    def clean(self):
        super().clean()
        if not self.title or not self.title.strip():
            raise ValidationError({'title': "活動名稱不可為空白。"})
        if self.start_time and self.end_time:
            if self.start_time >= self.end_time:
                raise ValidationError({'end_time': "活動結束時間必須晚於開始時間。"})
        if self.is_external and (not self.custom_location or not self.custom_location.strip()):
            raise ValidationError({'custom_location': "道場外活動請填寫外部/自訂地點。"})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def location_display(self):
        if self.is_external:
            return self.custom_location or "外部地點"
        venue_names = [v.name for v in self.venues.all()]
        note = (self.custom_location or "").strip()
        if venue_names:
            joined = "、".join(venue_names)
            return f"{joined}（{note}）" if note else joined
        return note or "未指定場地"

    def sync_venue_reservations(self, acting_user=None):
        """
        依據活動狀態與選擇的道場場地，原子化同步產生/更新/取消對應的已核准場地預約。
        若任何一個場地衝堂或停用，將拋出 ValidationError 並回滾整筆交易。
        """
        with transaction.atomic():
            existing_links = list(self.linked_reservations.select_related('venue').all())

            if self.status != self.Status.PUBLISHED or self.is_external:
                for res in existing_links:
                    if res.status != Reservation.Status.CANCELLED:
                        res.status = Reservation.Status.CANCELLED
                        res.save()
                return

            target_venues = list(self.venues.all())
            target_venue_ids = {v.id for v in target_venues}
            existing_by_venue = {}

            for res in existing_links:
                if res.venue_id not in target_venue_ids:
                    if res.status != Reservation.Status.CANCELLED:
                        res.status = Reservation.Status.CANCELLED
                        res.save()
                    self.linked_reservations.remove(res)
                else:
                    existing_by_venue[res.venue_id] = res

            reason_text = f"[社區活動] {self.title}"
            owner = acting_user or self.organizer

            for venue in target_venues:
                res = existing_by_venue.get(venue.id)
                if res:
                    res.start_time = self.start_time
                    res.end_time = self.end_time
                    res.reason = reason_text
                    res.status = Reservation.Status.APPROVED
                    res.save()
                else:
                    res = Reservation.objects.create(
                        user=owner,
                        venue=venue,
                        start_time=self.start_time,
                        end_time=self.end_time,
                        reason=reason_text,
                        status=Reservation.Status.APPROVED
                    )
                    self.linked_reservations.add(res)

    def __str__(self):
        return f"{self.title} ({self.get_category_display()})"


class VolunteerRole(models.Model):
    """活動志工需求崗位模型"""
    event = models.ForeignKey(
        CommunityEvent,
        on_delete=models.CASCADE,
        related_name='volunteer_roles',
        verbose_name="所屬活動"
    )
    name = models.CharField(max_length=100, verbose_name="志工崗位名稱")
    description = models.TextField(blank=True, verbose_name="執勤內容說明")
    required_count = models.PositiveIntegerField(
        validators=[MinValueValidator(1, message="志工需求人數至少為 1 人")],
        verbose_name="需求人數"
    )
    allow_waitlist = models.BooleanField(default=True, verbose_name="額滿時開放候補")
    shift_start = models.DateTimeField(null=True, blank=True, verbose_name="執勤開始時間")
    shift_end = models.DateTimeField(null=True, blank=True, verbose_name="執勤結束時間")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="建立時間")

    class Meta:
        verbose_name = "志工崗位"
        verbose_name_plural = "志工崗位列表"
        ordering = ['id']

    def clean(self):
        super().clean()
        if not self.name or not self.name.strip():
            raise ValidationError({'name': "志工崗位名稱不可為空白。"})
        if self.required_count is None or self.required_count < 1:
            raise ValidationError({'required_count': "需求人數必須大於 0。"})
        if self.shift_start and self.shift_end and self.shift_start >= self.shift_end:
            raise ValidationError({'shift_end': "執勤結束時間必須晚於開始時間。"})

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def effective_start(self):
        return self.shift_start or self.event.start_time

    @property
    def effective_end(self):
        return self.shift_end or self.event.end_time

    @property
    def confirmed_count(self):
        return self.registrations.filter(
            status__in=[
                VolunteerRegistration.Status.CONFIRMED,
                VolunteerRegistration.Status.CHECKED_IN,
            ]
        ).count()

    @property
    def waitlist_count(self):
        return self.registrations.filter(
            status=VolunteerRegistration.Status.WAITLIST
        ).count()

    @property
    def remaining_count(self):
        return max(0, self.required_count - self.confirmed_count)

    def __str__(self):
        return f"{self.event.title} - {self.name} (需求 {self.required_count} 人)"


class VolunteerRegistration(models.Model):
    """活動志工登記紀錄模型"""

    class Status(models.TextChoices):
        CONFIRMED = 'CONFIRMED', '已報名(正取)'
        WAITLIST = 'WAITLIST', '候補中'
        CHECKED_IN = 'CHECKED_IN', '已報到'
        CANCELLED = 'CANCELLED', '已取消'

    role = models.ForeignKey(
        VolunteerRole,
        on_delete=models.CASCADE,
        related_name='registrations',
        verbose_name="報名崗位"
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='volunteer_registrations',
        verbose_name="志工帳號"
    )
    guest_name = models.CharField(max_length=80, blank=True, verbose_name="訪客姓名")
    guest_phone = models.CharField(max_length=30, blank=True, verbose_name="訪客電話")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.CONFIRMED,
        db_index=True,
        verbose_name="報名狀態"
    )
    note = models.CharField(max_length=255, blank=True, verbose_name="備註/專長")
    checked_in_at = models.DateTimeField(null=True, blank=True, verbose_name="報到時間")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="登記時間")

    class Meta:
        verbose_name = "志工登記紀錄"
        verbose_name_plural = "志工登記紀錄列表"
        ordering = ['created_at', 'id']

    def clean(self):
        super().clean()
        if not self.user_id and (not self.guest_name or not self.guest_name.strip()):
            raise ValidationError("請指定志工帳號或填寫訪客姓名。")
        if self.user_id and self.status != self.Status.CANCELLED:
            dup = VolunteerRegistration.objects.filter(
                role_id=self.role_id,
                user_id=self.user_id
            ).exclude(status=self.Status.CANCELLED)
            if self.pk:
                dup = dup.exclude(pk=self.pk)
            if dup.exists():
                raise ValidationError("您已登記過此志工崗位，請勿重複報名。")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def volunteer_name(self):
        if self.user_id:
            return self.user.get_full_name() or self.user.username
        return self.guest_name

    @property
    def volunteer_phone(self):
        if self.user_id and hasattr(self.user, 'profile'):
            return self.user.profile.phone or self.guest_phone
        return self.guest_phone

    @classmethod
    def register_volunteer(cls, role_id, user=None, guest_name='', guest_phone='', note=''):
        """原子鎖定崗位名額並完成志工報名（支援正取與自動候補）"""
        with transaction.atomic():
            role = VolunteerRole.objects.select_for_update().select_related('event').get(pk=role_id)

            if role.event.status != CommunityEvent.Status.PUBLISHED:
                raise ValidationError("該活動目前未開放報名（草稿或已取消）。")

            if user and user.is_authenticated:
                existing = cls.objects.filter(
                    role=role,
                    user=user
                ).exclude(status=cls.Status.CANCELLED).first()
                if existing:
                    raise ValidationError("您已登記過此志工崗位，請勿重複報名。")
                reg_user = user
            else:
                reg_user = None
                if not guest_name or not guest_name.strip():
                    raise ValidationError("請填寫志工姓名。")

            if role.confirmed_count < role.required_count:
                assigned_status = cls.Status.CONFIRMED
            elif role.allow_waitlist:
                assigned_status = cls.Status.WAITLIST
            else:
                raise ValidationError("該志工崗位名額已滿。")

            return cls.objects.create(
                role=role,
                user=reg_user,
                guest_name=guest_name.strip() if guest_name else '',
                guest_phone=guest_phone.strip() if guest_phone else '',
                note=note.strip() if note else '',
                status=assigned_status
            )

    def cancel_and_promote(self):
        """取消報名，若釋出正取名額則自動遞補最早的候補志工"""
        with transaction.atomic():
            role = VolunteerRole.objects.select_for_update().get(pk=self.role_id)
            if self.status == self.Status.CANCELLED:
                return None

            was_confirmed = self.status in (self.Status.CONFIRMED, self.Status.CHECKED_IN)
            self.status = self.Status.CANCELLED
            self.save()

            promoted = None
            if was_confirmed and role.confirmed_count < role.required_count:
                next_waitlist = VolunteerRegistration.objects.filter(
                    role=role,
                    status=self.Status.WAITLIST
                ).order_by('created_at', 'id').first()
                if next_waitlist:
                    next_waitlist.status = self.Status.CONFIRMED
                    next_waitlist.save()
                    promoted = next_waitlist
            return promoted

    def mark_checked_in(self):
        """標記志工現場報到"""
        if self.status == self.Status.CANCELLED:
            raise ValidationError("已取消的報名無法報到。")
        self.status = self.Status.CHECKED_IN
        self.checked_in_at = timezone.now()
        self.save()

    def __str__(self):
        return f"{self.role.event.title} - {self.role.name} - {self.volunteer_name} ({self.get_status_display()})"


class EventRegistration(models.Model):
    """活動自由報名紀錄模型（不限志工崗位，所有已發佈活動皆可自由報名）"""

    class Status(models.TextChoices):
        REGISTERED = 'REGISTERED', '已報名'
        CHECKED_IN = 'CHECKED_IN', '已報到'
        CANCELLED = 'CANCELLED', '已取消'

    event = models.ForeignKey(
        CommunityEvent,
        on_delete=models.CASCADE,
        related_name='registrations',
        verbose_name="報名活動"
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='event_registrations',
        verbose_name="報名帳號"
    )
    guest_name = models.CharField(max_length=80, blank=True, verbose_name="訪客姓名")
    guest_phone = models.CharField(max_length=30, blank=True, verbose_name="訪客電話")
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.REGISTERED,
        db_index=True,
        verbose_name="報名狀態"
    )
    note = models.CharField(max_length=255, blank=True, verbose_name="備註")
    checked_in_at = models.DateTimeField(null=True, blank=True, verbose_name="報到時間")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="報名時間")

    class Meta:
        verbose_name = "活動報名紀錄"
        verbose_name_plural = "活動報名紀錄列表"
        ordering = ['created_at', 'id']

    def clean(self):
        super().clean()
        if not self.user_id and (not self.guest_name or not self.guest_name.strip()):
            raise ValidationError("請指定報名帳號或填寫訪客姓名。")
        if self.user_id and self.status != self.Status.CANCELLED:
            dup = EventRegistration.objects.filter(
                event_id=self.event_id,
                user_id=self.user_id
            ).exclude(status=self.Status.CANCELLED)
            if self.pk:
                dup = dup.exclude(pk=self.pk)
            if dup.exists():
                raise ValidationError("您已報名過此活動，請勿重複報名。")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def participant_name(self):
        if self.user_id:
            return self.user.get_full_name() or self.user.username
        return self.guest_name

    @property
    def participant_phone(self):
        if self.user_id and hasattr(self.user, 'profile'):
            return self.user.profile.phone or self.guest_phone
        return self.guest_phone

    @classmethod
    def register_participant(cls, event_id, user=None, guest_name='', guest_phone='', note=''):
        """為已發佈活動進行自由報名（不限名額，支援登入帳號或訪客）"""
        with transaction.atomic():
            event = CommunityEvent.objects.select_for_update().get(pk=event_id)

            if event.status != CommunityEvent.Status.PUBLISHED:
                raise ValidationError("該活動目前未開放報名（草稿或已取消）。")

            if user and user.is_authenticated:
                existing = cls.objects.filter(
                    event=event,
                    user=user
                ).exclude(status=cls.Status.CANCELLED).first()
                if existing:
                    raise ValidationError("您已報名過此活動，請勿重複報名。")
                reg_user = user
            else:
                reg_user = None
                if not guest_name or not guest_name.strip():
                    raise ValidationError("請填寫報名姓名。")

            return cls.objects.create(
                event=event,
                user=reg_user,
                guest_name=guest_name.strip() if guest_name else '',
                guest_phone=guest_phone.strip() if guest_phone else '',
                note=note.strip() if note else '',
                status=cls.Status.REGISTERED
            )

    def cancel(self):
        """取消活動報名"""
        if self.status == self.Status.CANCELLED:
            return
        self.status = self.Status.CANCELLED
        self.save()

    def mark_checked_in(self):
        """標記現場報到"""
        if self.status == self.Status.CANCELLED:
            raise ValidationError("已取消的報名無法報到。")
        self.status = self.Status.CHECKED_IN
        self.checked_in_at = timezone.now()
        self.save()

    def __str__(self):
        return f"{self.event.title} - {self.participant_name} ({self.get_status_display()})"
