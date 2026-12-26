import json
from datetime import datetime, timedelta
from django.test import TestCase, Client
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.utils import timezone
from reservations.models import Venue, Reservation, UserProfile
from .models import CommunityEvent, VolunteerRole, VolunteerRegistration, EventRegistration


class EventAndVolunteerModelTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='event_admin',
            password='adminpassword',
            is_staff=True
        )
        self.admin.profile.role = UserProfile.Role.ADMIN
        self.admin.profile.save()

        self.user1 = User.objects.create_user(username='vol1', password='password123')
        self.user2 = User.objects.create_user(username='vol2', password='password123')
        self.user3 = User.objects.create_user(username='vol3', password='password123')

        self.venue_a = Venue.objects.create(name='感恩廳', capacity=100, location='1F', is_active=True)
        self.venue_b = Venue.objects.create(name='講堂', capacity=200, location='2F', is_active=True)

        self.now = timezone.now().replace(minute=0, second=0, microsecond=0)

    def test_event_multi_venue_sync_and_conflict_prevention(self):
        start = self.now + timedelta(days=2, hours=9)
        end = start + timedelta(hours=3)

        event = CommunityEvent.objects.create(
            title='社區浴佛大典',
            category=CommunityEvent.Category.CULTURE if hasattr(CommunityEvent.Category, 'CULTURE') else CommunityEvent.Category.EDUCATION,
            start_time=start,
            end_time=end,
            organizer=self.admin,
            status=CommunityEvent.Status.PUBLISHED
        )
        event.venues.add(self.venue_a, self.venue_b)
        event.sync_venue_reservations(acting_user=self.admin)

        self.assertEqual(event.linked_reservations.count(), 2)
        self.assertTrue(
            Reservation.objects.filter(
                venue=self.venue_a,
                status=Reservation.Status.APPROVED,
                start_time=start,
                end_time=end
            ).exists()
        )

        # 一般場地預約嘗試重疊同時段應被擋下
        with self.assertRaises(ValidationError):
            Reservation.objects.create(
                user=self.user1,
                venue=self.venue_b,
                start_time=start + timedelta(minutes=30),
                end_time=end + timedelta(hours=1),
                status=Reservation.Status.APPROVED
            )

        # 取消活動後，連動預約應自動釋放 (CANCELLED)
        event.status = CommunityEvent.Status.CANCELLED
        event.save()
        event.sync_venue_reservations(acting_user=self.admin)

        for res in event.linked_reservations.all():
            self.assertEqual(res.status, Reservation.Status.CANCELLED)

        # 釋放後同一場地應可正常預約
        res_new = Reservation.objects.create(
            user=self.user1,
            venue=self.venue_b,
            start_time=start,
            end_time=end,
            status=Reservation.Status.APPROVED
        )
        self.assertEqual(res_new.status, Reservation.Status.APPROVED)

    def test_volunteer_registration_waitlist_and_auto_promotion(self):
        start = self.now + timedelta(days=3, hours=8)
        end = start + timedelta(hours=4)

        event = CommunityEvent.objects.create(
            title='環保實作日',
            category=CommunityEvent.Category.ECO,
            start_time=start,
            end_time=end,
            is_external=True,
            custom_location='松山公園環保站',
            organizer=self.admin,
            status=CommunityEvent.Status.PUBLISHED
        )
        role = VolunteerRole.objects.create(
            event=event,
            name='分類引導組',
            required_count=1,
            allow_waitlist=True
        )

        # 第一位報名 -> 正取
        reg1 = VolunteerRegistration.register_volunteer(role.id, user=self.user1, note='有經驗')
        self.assertEqual(reg1.status, VolunteerRegistration.Status.CONFIRMED)
        self.assertEqual(role.confirmed_count, 1)
        self.assertEqual(role.remaining_count, 0)

        # 重複報名應失敗
        with self.assertRaises(ValidationError):
            VolunteerRegistration.register_volunteer(role.id, user=self.user1)

        # 第二位報名 -> 候補
        reg2 = VolunteerRegistration.register_volunteer(role.id, user=self.user2)
        self.assertEqual(reg2.status, VolunteerRegistration.Status.WAITLIST)
        self.assertEqual(role.waitlist_count, 1)

        # 第一位取消 -> 第二位自動遞補為正取
        promoted = reg1.cancel_and_promote()
        reg1.refresh_from_db()
        reg2.refresh_from_db()
        self.assertEqual(reg1.status, VolunteerRegistration.Status.CANCELLED)
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.id, reg2.id)
        self.assertEqual(reg2.status, VolunteerRegistration.Status.CONFIRMED)

        # 現場報到
        reg2.mark_checked_in()
        reg2.refresh_from_db()
        self.assertEqual(reg2.status, VolunteerRegistration.Status.CHECKED_IN)
        self.assertIsNotNone(reg2.checked_in_at)


class EventAndVolunteerAPITests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_user(username='api_admin', password='pw', is_staff=True)
        self.admin.profile.role = UserProfile.Role.ADMIN
        self.admin.profile.save()

        self.user1 = User.objects.create_user(username='api_user1', password='pw')
        self.user2 = User.objects.create_user(username='api_user2', password='pw')

        self.venue = Venue.objects.create(name='大愛廳', capacity=150, location='2F', is_active=True)
        self.now = timezone.now().replace(minute=0, second=0, microsecond=0)

    def test_event_api_crud_venue_linkage_and_volunteer_flow(self):
        start = (self.now + timedelta(days=5, hours=9)).isoformat()
        end = (self.now + timedelta(days=5, hours=12)).isoformat()

        payload = {
            'title': '社區讀書會暨茶會',
            'category': 'EDUCATION',
            'description': '歡迎社區大德參加',
            'start_time': start,
            'end_time': end,
            'is_external': False,
            'venue_ids': [self.venue.id],
            'volunteer_roles': [
                {'name': '音控組', 'required_count': 1, 'allow_waitlist': True},
                {'name': '茶水組', 'required_count': 2, 'allow_waitlist': False},
            ]
        }

        # 一般使用者不可建立活動
        self.client.force_login(self.user1)
        res_forbid = self.client.post('/api/events/', data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res_forbid.status_code, 403)

        # 管理者建立活動 + 連動場地預約
        self.client.force_login(self.admin)
        res_create = self.client.post('/api/events/', data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res_create.status_code, 201)
        ev_data = res_create.json()
        event_id = ev_data['id']
        self.assertEqual(len(ev_data['volunteer_roles']), 2)
        self.assertEqual(ev_data['volunteer_summary']['total_required'], 3)
        self.assertTrue(Reservation.objects.filter(venue=self.venue, status=Reservation.Status.APPROVED).exists())

        # 同時段建立第二場活動使用同一場地 -> 衝堂 400
        res_conflict = self.client.post('/api/events/', data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res_conflict.status_code, 400)

        # user1 報名音控組 -> 正取
        sound_role_id = ev_data['volunteer_roles'][0]['id']
        self.client.force_login(self.user1)
        res_reg1 = self.client.post(
            f'/api/roles/{sound_role_id}/register/',
            data=json.dumps({'note': '熟悉混音器'}),
            content_type='application/json'
        )
        self.assertEqual(res_reg1.status_code, 201)
        self.assertEqual(res_reg1.json()['status'], 'CONFIRMED')
        reg1_id = res_reg1.json()['id']

        # user2 報名音控組 -> 候補
        self.client.force_login(self.user2)
        res_reg2 = self.client.post(
            f'/api/roles/{sound_role_id}/register/',
            data=json.dumps({}),
            content_type='application/json'
        )
        self.assertEqual(res_reg2.status_code, 201)
        self.assertEqual(res_reg2.json()['status'], 'WAITLIST')
        reg2_id = res_reg2.json()['id']

        # user1 取消報名 -> user2 自動遞補
        self.client.force_login(self.user1)
        res_cancel = self.client.patch(
            f'/api/registrations/{reg1_id}/',
            data=json.dumps({'action': 'cancel'}),
            content_type='application/json'
        )
        self.assertEqual(res_cancel.status_code, 200)
        self.assertEqual(res_cancel.json()['promoted_registration_id'], reg2_id)

        # user2 查詢個人班表
        self.client.force_login(self.user2)
        res_sched = self.client.get('/api/my-schedule/')
        self.assertEqual(res_sched.status_code, 200)
        self.assertEqual(len(res_sched.json()['volunteer_registrations']), 1)
        self.assertEqual(res_sched.json()['volunteer_registrations'][0]['status'], 'CONFIRMED')

        # 管理者現場報到 & 匯出 CSV
        self.client.force_login(self.admin)
        res_checkin = self.client.patch(
            f'/api/registrations/{reg2_id}/',
            data=json.dumps({'action': 'check_in'}),
            content_type='application/json'
        )
        self.assertEqual(res_checkin.status_code, 200)
        self.assertEqual(res_checkin.json()['status'], 'CHECKED_IN')

        res_csv = self.client.get(f'/api/events/{event_id}/volunteers/export/')
        self.assertEqual(res_csv.status_code, 200)
        self.assertIn('text/csv', res_csv['Content-Type'])
        csv_text = res_csv.content.decode('utf-8-sig')
        self.assertIn('社區讀書會暨茶會', csv_text)
        self.assertIn('api_user2', csv_text)

        # 管理者取消活動 -> 連動場地釋放
        res_del = self.client.delete(f'/api/events/{event_id}/')
        self.assertEqual(res_del.status_code, 200)
        self.assertFalse(Reservation.objects.filter(venue=self.venue, status=Reservation.Status.APPROVED).exists())

    def test_guest_volunteer_registration_without_login(self):
        start = (self.now + timedelta(days=6, hours=9)).isoformat()
        end = (self.now + timedelta(days=6, hours=11)).isoformat()
        event = CommunityEvent.objects.create(
            title='社區掃街環保日',
            category=CommunityEvent.Category.ECO,
            start_time=start,
            end_time=end,
            is_external=True,
            custom_location='松山捷運站出口',
            organizer=self.admin,
            status=CommunityEvent.Status.PUBLISHED
        )
        role = VolunteerRole.objects.create(event=event, name='環保志工', required_count=2, allow_waitlist=True)

        # 未登入訪客缺少電話 -> 400
        self.client.logout()
        res_bad = self.client.post(
            f'/api/roles/{role.id}/register/',
            data=json.dumps({'guest_name': '王大明'}),
            content_type='application/json'
        )
        self.assertEqual(res_bad.status_code, 400)

        # 未登入訪客填寫姓名與電話 -> 201 成功報名
        res_ok = self.client.post(
            f'/api/roles/{role.id}/register/',
            data=json.dumps({'guest_name': '王大明', 'guest_phone': '0912345678', 'note': '自備手套'}),
            content_type='application/json'
        )
        self.assertEqual(res_ok.status_code, 201)
        self.assertEqual(res_ok.json()['status'], 'CONFIRMED')
        self.assertEqual(res_ok.json()['volunteer_name'], '王大明')

    def test_open_event_registration_for_events_without_roles(self):
        start = self.now + timedelta(days=7, hours=9)
        end = start + timedelta(hours=2)
        event = CommunityEvent.objects.create(
            title='藥師經連線共修',
            category=CommunityEvent.Category.PRACTICE,
            start_time=start,
            end_time=end,
            is_external=True,
            custom_location='大愛廳',
            organizer=self.admin,
            status=CommunityEvent.Status.PUBLISHED
        )

        # 未設定志工崗位仍可由訪客免登入自由報名
        self.client.logout()
        res_guest_bad = self.client.post(
            f'/api/events/{event.id}/register/',
            data=json.dumps({'guest_name': '陳小華'}),
            content_type='application/json'
        )
        self.assertEqual(res_guest_bad.status_code, 400)

        res_guest_ok = self.client.post(
            f'/api/events/{event.id}/register/',
            data=json.dumps({'guest_name': '陳小華', 'guest_phone': '0987654321', 'note': '素食'}),
            content_type='application/json'
        )
        self.assertEqual(res_guest_ok.status_code, 201)
        self.assertEqual(res_guest_ok.json()['status'], 'REGISTERED')
        self.assertEqual(res_guest_ok.json()['participant_name'], '陳小華')

        # 登入使用者自由報名 + 重複阻擋 + 我的行程查詢
        self.client.force_login(self.user1)
        res_user_ok = self.client.post(
            f'/api/events/{event.id}/register/',
            data=json.dumps({'note': '準時參加'}),
            content_type='application/json'
        )
        self.assertEqual(res_user_ok.status_code, 201)
        reg_id = res_user_ok.json()['id']

        res_dup = self.client.post(
            f'/api/events/{event.id}/register/',
            data=json.dumps({}),
            content_type='application/json'
        )
        self.assertEqual(res_dup.status_code, 400)

        res_detail = self.client.get(f'/api/events/{event.id}/')
        self.assertEqual(res_detail.status_code, 200)
        detail_data = res_detail.json()
        self.assertEqual(detail_data['registration_summary']['total_registered'], 2)
        self.assertEqual(detail_data['my_event_registration']['id'], reg_id)

        res_sched = self.client.get('/api/my-schedule/')
        self.assertEqual(res_sched.status_code, 200)
        self.assertEqual(len(res_sched.json()['event_registrations']), 1)

        # 管理者現場報到與 CSV 匯出
        self.client.force_login(self.admin)
        res_checkin = self.client.patch(
            f'/api/event-registrations/{reg_id}/',
            data=json.dumps({'action': 'check_in'}),
            content_type='application/json'
        )
        self.assertEqual(res_checkin.status_code, 200)
        self.assertEqual(res_checkin.json()['status'], 'CHECKED_IN')

        res_csv = self.client.get(f'/api/events/{event.id}/volunteers/export/')
        self.assertEqual(res_csv.status_code, 200)
        csv_text = res_csv.content.decode('utf-8-sig')
        self.assertIn('活動自由報名', csv_text)
        self.assertIn('陳小華', csv_text)
        self.assertIn('api_user1', csv_text)

        # 取消報名
        self.client.force_login(self.user1)
        res_cancel = self.client.patch(
            f'/api/event-registrations/{reg_id}/',
            data=json.dumps({'action': 'cancel'}),
            content_type='application/json'
        )
        self.assertEqual(res_cancel.status_code, 200)
        self.assertEqual(res_cancel.json()['status'], 'CANCELLED')

        # 草稿或已取消活動不可報名
        event.status = CommunityEvent.Status.CANCELLED
        event.save()
        res_closed = self.client.post(
            f'/api/events/{event.id}/register/',
            data=json.dumps({'note': '嘗試報名'}),
            content_type='application/json'
        )
        self.assertEqual(res_closed.status_code, 400)

    def test_event_excel_export_permissions_and_filename(self):
        """管理者與活動登記者皆可下載 Excel (.xlsx)，檔名為活動名稱"""
        import io
        import zipfile
        from urllib.parse import quote

        event = CommunityEvent.objects.create(
            title='歲末祝福感恩會',
            category=CommunityEvent.Category.COMMUNITY,
            start_time=self.now + timedelta(days=8, hours=9),
            end_time=self.now + timedelta(days=8, hours=12),
            is_external=True,
            custom_location='大愛廣場',
            organizer=self.user1,
            status=CommunityEvent.Status.PUBLISHED,
        )
        role = VolunteerRole.objects.create(event=event, name='接待志工', required_count=2)
        EventRegistration.register_participant(event.id, guest_name='林大德', guest_phone='0912345678', note='素食')
        VolunteerRegistration.register_volunteer(role.id, user=self.user2, note='全日協助')

        url = f'/api/events/{event.id}/export-excel/'

        # 未登入 -> 401
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 401)

        # 非管理者且非活動登記者 -> 403
        self.client.force_login(self.user2)
        self.assertEqual(self.client.get(url).status_code, 403)

        # 活動登記者 (organizer=user1) -> 200
        self.client.force_login(self.user1)
        res_org = self.client.get(url)
        self.assertEqual(res_org.status_code, 200)
        self.assertIn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', res_org['Content-Type'])
        self.assertIn(quote('歲末祝福感恩會.xlsx'), res_org['Content-Disposition'])

        with zipfile.ZipFile(io.BytesIO(res_org.content), 'r') as zf:
            sheet_xml = zf.read('xl/worksheets/sheet1.xml').decode('utf-8')
            self.assertIn('歲末祝福感恩會', sheet_xml)
            self.assertIn('林大德', sheet_xml)
            self.assertIn('接待志工', sheet_xml)
            self.assertIn('api_user2', sheet_xml)

        # 管理者 -> 200
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_event_application_requires_login_and_admin_approval(self):
        start_dt = timezone.now() + timedelta(days=20)
        end_dt = start_dt + timedelta(hours=3)
        payload = {
            'title': '社區讀書會申請',
            'category': 'EDUCATION',
            'start_time': start_dt.isoformat(),
            'end_time': end_dt.isoformat(),
            'is_external': False,
            'venue_ids': [self.venue.id],
            'description': '需要場地與志工協助',
            'volunteer_roles': [{'name': '場控志工', 'required_count': 2}],
        }

        # 未登入不可申請 -> 401
        self.client.logout()
        res_unauth = self.client.post('/api/events/apply/', data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res_unauth.status_code, 401)

        # 已登入一般使用者可申請 -> 201，狀態為 PENDING 且尚未公開
        self.client.force_login(self.user1)
        res_apply = self.client.post('/api/events/apply/', data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res_apply.status_code, 201)
        app_data = res_apply.json()
        self.assertEqual(app_data['status'], CommunityEvent.Status.PENDING)
        self.assertFalse(app_data['is_public'])
        event_id = app_data['id']

        # 申請人可在我的行程看見此申請
        res_sched = self.client.get('/api/my-schedule/')
        self.assertEqual(res_sched.status_code, 200)
        apps = res_sched.json()['my_applications']
        self.assertTrue(any(a['id'] == event_id and a['status'] == 'PENDING' for a in apps))

        # 管理者核准發佈後，狀態變為 PUBLISHED 並鎖定場地預約
        self.client.force_login(self.admin)
        res_approve = self.client.patch(
            f'/api/events/{event_id}/',
            data=json.dumps({'status': 'PUBLISHED', 'is_public': True}),
            content_type='application/json',
        )
        self.assertEqual(res_approve.status_code, 200)
        self.assertEqual(res_approve.json()['status'], CommunityEvent.Status.PUBLISHED)
        self.assertTrue(
            Reservation.objects.filter(venue=self.venue, start_time=start_dt, status=Reservation.Status.APPROVED).exists()
        )

    def test_recurring_event_application_and_creation(self):
        start_dt = timezone.now() + timedelta(days=30)
        end_dt = start_dt + timedelta(hours=2)
        payload = {
            'title': '每週靜思讀書會',
            'category': 'PRACTICE',
            'start_time': start_dt.isoformat(),
            'end_time': end_dt.isoformat(),
            'is_recurring': True,
            'recurrence_type': 'WEEKLY',
            'recurrence_count': 3,
            'is_external': False,
            'venue_ids': [self.venue.id],
            'volunteer_roles': [{'name': '音控志工', 'required_count': 1}],
        }

        self.client.force_login(self.user1)
        res = self.client.post('/api/events/apply/', data=json.dumps(payload), content_type='application/json')
        self.assertEqual(res.status_code, 201)
        data = res.json()
        self.assertEqual(data['created_count'], 3)
        self.assertEqual(len(data['created_ids']), 3)

        events = list(CommunityEvent.objects.filter(id__in=data['created_ids']).order_by('start_time'))
        self.assertEqual(len(events), 3)
        self.assertEqual(events[1].start_time - events[0].start_time, timedelta(weeks=1))
        self.assertEqual(events[2].start_time - events[0].start_time, timedelta(weeks=2))
        self.assertTrue(all(ev.status == CommunityEvent.Status.PENDING for ev in events))
        self.assertTrue(all(ev.volunteer_roles.count() == 1 for ev in events))

    def test_export_ics_month_and_year(self):
        tz = timezone.get_current_timezone()
        ev1 = CommunityEvent.objects.create(
            title='1月新春祈福',
            category='PRACTICE',
            start_time=timezone.make_aware(datetime(2027, 1, 15, 9, 0), tz),
            end_time=timezone.make_aware(datetime(2027, 1, 15, 11, 0), tz),
            is_external=True,
            custom_location='松山聯絡處',
            organizer=self.admin,
            status=CommunityEvent.Status.PUBLISHED,
            is_public=True,
        )
        ev2 = CommunityEvent.objects.create(
            title='6月環保實作',
            category='ECO',
            start_time=timezone.make_aware(datetime(2027, 6, 10, 8, 0), tz),
            end_time=timezone.make_aware(datetime(2027, 6, 10, 12, 0), tz),
            is_external=True,
            custom_location='社區環保站',
            organizer=self.admin,
            status=CommunityEvent.Status.PUBLISHED,
            is_public=True,
        )

        # 指定月份：僅含 1 月活動
        res_month = self.client.get('/api/events/export-ics/?scope=month&year=2027&month=1')
        self.assertEqual(res_month.status_code, 200)
        self.assertIn('text/calendar', res_month['Content-Type'])
        body_month = res_month.content.decode('utf-8')
        self.assertIn('BEGIN:VCALENDAR', body_month)
        self.assertIn(ev1.title, body_month)
        self.assertNotIn(ev2.title, body_month)

        # 全年：同時包含 1 月與 6 月活動
        res_year = self.client.get('/api/events/export-ics/?scope=year&year=2027')
        self.assertEqual(res_year.status_code, 200)
        body_year = res_year.content.decode('utf-8')
        self.assertIn(ev1.title, body_year)
        self.assertIn(ev2.title, body_year)
