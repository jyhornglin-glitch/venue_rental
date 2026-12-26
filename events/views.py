import calendar
import csv
import io
import json
import re
import zipfile
from datetime import datetime, time, timedelta, timezone as dt_timezone
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_datetime, parse_date
from django.utils import timezone
from django.db import transaction

from reservations.views import get_authenticated_user, get_user_role_info
from reservations.models import Venue, Reservation
from .models import CommunityEvent, VolunteerRole, VolunteerRegistration, EventRegistration


def _parse_dt(val):
    if not val:
        return None
    dt = parse_datetime(val)
    if dt is not None:
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        return dt
    d = parse_date(val)
    if d is not None:
        dt = datetime.combine(d, time.min)
        return timezone.make_aware(dt, timezone.get_current_timezone())
    return None


def _parse_filter_end_dt(val):
    if not val:
        return None
    dt = parse_datetime(val)
    if dt is not None:
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        return dt
    d = parse_date(val)
    if d is not None:
        dt = datetime.combine(d, time.max)
        return timezone.make_aware(dt, timezone.get_current_timezone())
    return None


def _format_validation_error(err):
    if hasattr(err, 'message_dict'):
        msgs = []
        for field_errs in err.message_dict.values():
            msgs.extend(field_errs)
        return " ".join(msgs)
    if hasattr(err, 'messages'):
        return " ".join(err.messages)
    return str(err)


def _serialize_role(role, current_user=None, include_registrations=False):
    confirmed = role.confirmed_count
    waitlist = role.waitlist_count
    remaining = max(0, role.required_count - confirmed)

    my_reg = None
    if current_user and current_user.is_authenticated:
        reg = role.registrations.filter(
            user=current_user
        ).exclude(status=VolunteerRegistration.Status.CANCELLED).first()
        if reg:
            my_reg = {
                'id': reg.id,
                'status': reg.status,
                'status_display': reg.get_status_display(),
                'note': reg.note,
                'checked_in_at': reg.checked_in_at.isoformat() if reg.checked_in_at else None,
            }

    data = {
        'id': role.id,
        'event_id': role.event_id,
        'name': role.name,
        'description': role.description,
        'required_count': role.required_count,
        'confirmed_count': confirmed,
        'waitlist_count': waitlist,
        'remaining_count': remaining,
        'allow_waitlist': role.allow_waitlist,
        'shift_start': role.effective_start.isoformat() if role.effective_start else None,
        'shift_end': role.effective_end.isoformat() if role.effective_end else None,
        'has_custom_shift': bool(role.shift_start or role.shift_end),
        'my_registration': my_reg,
    }

    if include_registrations:
        regs = role.registrations.select_related('user', 'user__profile').exclude(
            status=VolunteerRegistration.Status.CANCELLED
        )
        data['registrations'] = [
            {
                'id': r.id,
                'user_id': r.user_id,
                'volunteer_name': r.volunteer_name,
                'volunteer_phone': r.volunteer_phone,
                'status': r.status,
                'status_display': r.get_status_display(),
                'note': r.note,
                'checked_in_at': r.checked_in_at.isoformat() if r.checked_in_at else None,
                'created_at': r.created_at.isoformat(),
            }
            for r in regs
        ]

    return data


def _serialize_event(event, current_user=None, include_registrations=False):
    roles = list(event.volunteer_roles.prefetch_related('registrations__user__profile').all())
    serialized_roles = [
        _serialize_role(r, current_user=current_user, include_registrations=include_registrations)
        for r in roles
    ]
    total_required = sum(r['required_count'] for r in serialized_roles)
    total_confirmed = sum(r['confirmed_count'] for r in serialized_roles)
    total_remaining = sum(r['remaining_count'] for r in serialized_roles)
    total_waitlist = sum(r['waitlist_count'] for r in serialized_roles)

    venues = [
        {'id': v.id, 'name': v.name, 'location': v.location, 'capacity': v.capacity}
        for v in event.venues.all()
    ]

    active_event_regs = [
        r for r in event.registrations.all()
        if r.status != EventRegistration.Status.CANCELLED
    ]
    my_event_reg = None
    if current_user and current_user.is_authenticated:
        for r in active_event_regs:
            if r.user_id == current_user.id:
                my_event_reg = {
                    'id': r.id,
                    'status': r.status,
                    'status_display': r.get_status_display(),
                    'note': r.note,
                    'checked_in_at': r.checked_in_at.isoformat() if r.checked_in_at else None,
                }
                break

    data = {
        'id': event.id,
        'title': event.title,
        'category': event.category,
        'category_display': event.get_category_display(),
        'description': event.description,
        'start_time': event.start_time.isoformat(),
        'end_time': event.end_time.isoformat(),
        'is_external': event.is_external,
        'custom_location': event.custom_location,
        'location_display': event.location_display,
        'venues': venues,
        'venue_ids': [v['id'] for v in venues],
        'status': event.status,
        'status_display': event.get_status_display(),
        'is_public': event.is_public,
        'organizer_id': event.organizer_id,
        'organizer_name': event.organizer.get_full_name() or event.organizer.username,
        'registration_summary': {
            'total_registered': len(active_event_regs),
        },
        'my_event_registration': my_event_reg,
        'volunteer_summary': {
            'total_required': total_required,
            'total_confirmed': total_confirmed,
            'total_remaining': total_remaining,
            'total_waitlist': total_waitlist,
            'role_count': len(serialized_roles),
        },
        'volunteer_roles': serialized_roles,
        'created_at': event.created_at.isoformat(),
    }

    if include_registrations:
        data['event_registrations'] = [
            {
                'id': r.id,
                'user_id': r.user_id,
                'participant_name': r.participant_name,
                'participant_phone': r.participant_phone,
                'status': r.status,
                'status_display': r.get_status_display(),
                'note': r.note,
                'checked_in_at': r.checked_in_at.isoformat() if r.checked_in_at else None,
                'created_at': r.created_at.isoformat(),
            }
            for r in active_event_regs
        ]

    return data


def _add_months(dt, months):
    """將日期加上指定月數，並自動處理月底日期（如 1/31 -> 2/28）"""
    total_months = (dt.month - 1) + months
    year = dt.year + total_months // 12
    month = (total_months % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return dt.replace(year=year, month=month, day=min(dt.day, last_day))


def _build_occurrence_ranges(start_time, end_time, data):
    """依據重複設定產生各場次的 (start_time, end_time) 清單"""
    is_recurring = bool(data.get('is_recurring', False))
    if not is_recurring:
        return [(start_time, end_time)]

    rec_type = data.get('recurrence_type', 'WEEKLY')
    try:
        count = int(data.get('recurrence_count', 1))
    except (TypeError, ValueError):
        raise ValidationError("重複場次數必須為有效整數。")

    if count < 2 or count > 52:
        raise ValidationError("重複活動總場次數須介於 2 至 52 場之間。")
    if rec_type not in ('DAILY', 'WEEKLY', 'BIWEEKLY', 'MONTHLY'):
        raise ValidationError("不支援的重複頻率類型。")

    duration = end_time - start_time
    ranges = []
    for idx in range(count):
        if rec_type == 'DAILY':
            occ_start = start_time + timedelta(days=idx)
        elif rec_type == 'WEEKLY':
            occ_start = start_time + timedelta(weeks=idx)
        elif rec_type == 'BIWEEKLY':
            occ_start = start_time + timedelta(weeks=2 * idx)
        else:
            occ_start = _add_months(start_time, idx)
        ranges.append((occ_start, occ_start + duration))
    return ranges


def _create_events_from_payload(data, user, is_application=False):
    """建立單筆或重複場次的社區活動（供管理者直接建立與使用者申請共用）"""
    start_time = _parse_dt(data.get('start_time'))
    end_time = _parse_dt(data.get('end_time'))
    if not start_time or not end_time:
        raise ValidationError("請提供有效的活動開始與結束時間。")
    if start_time >= end_time:
        raise ValidationError("活動結束時間必須晚於開始時間。")

    ranges = _build_occurrence_ranges(start_time, end_time, data)
    is_external = bool(data.get('is_external', False))
    venue_ids = data.get('venue_ids') or []
    roles_payload = data.get('volunteer_roles') or []
    custom_location = data.get('custom_location', '')

    venues = []
    if not is_external and venue_ids:
        venues = list(Venue.objects.filter(id__in=venue_ids))
        if len(venues) != len(set(venue_ids)):
            raise ValidationError("部分指定的場地不存在。")
        if any(v.name in ("社區公園", "其他場地") for v in venues) and not (custom_location or "").strip():
            raise ValidationError("選擇「社區公園」或「其他場地」時，請於備註註明活動的地方。")

    target_status = CommunityEvent.Status.PENDING if is_application else data.get('status', CommunityEvent.Status.PUBLISHED)
    target_public = False if is_application else bool(data.get('is_public', True))

    created_events = []
    with transaction.atomic():
        for occ_start, occ_end in ranges:
            offset = occ_start - start_time
            event = CommunityEvent.objects.create(
                title=data.get('title', ''),
                category=data.get('category', CommunityEvent.Category.COMMUNITY),
                description=data.get('description', ''),
                start_time=occ_start,
                end_time=occ_end,
                is_external=is_external,
                custom_location=custom_location,
                organizer=user,
                status=target_status,
                is_public=target_public,
            )
            if venues:
                event.venues.set(venues)
            if not is_application:
                event.sync_venue_reservations(acting_user=user)

            for r in roles_payload:
                if not r.get('name'):
                    continue
                r_start = _parse_dt(r.get('shift_start'))
                r_end = _parse_dt(r.get('shift_end'))
                VolunteerRole.objects.create(
                    event=event,
                    name=r['name'],
                    description=r.get('description', ''),
                    required_count=int(r.get('required_count', 1)),
                    allow_waitlist=bool(r.get('allow_waitlist', True)),
                    shift_start=(r_start + offset) if r_start else None,
                    shift_end=(r_end + offset) if r_end else None,
                )
            created_events.append(event)

    first_payload = _serialize_event(created_events[0], current_user=user, include_registrations=not is_application)
    first_payload['created_count'] = len(created_events)
    first_payload['created_ids'] = [ev.id for ev in created_events]
    return first_payload


@csrf_exempt
@require_http_methods(["GET", "POST"])
def event_list_create_api(request):
    """GET /api/events/ 查詢社區行事曆；POST /api/events/ 建立社區活動並連動場地預約"""
    user = get_authenticated_user(request)
    role_info = get_user_role_info(user)

    if request.method == "GET":
        qs = CommunityEvent.objects.select_related('organizer').prefetch_related(
            'venues',
            'registrations__user__profile',
            'volunteer_roles__registrations__user__profile',
        )

        if not role_info['is_admin_or_superadmin']:
            qs = qs.filter(status=CommunityEvent.Status.PUBLISHED, is_public=True)
        else:
            status_filter = request.GET.get('status')
            if status_filter:
                qs = qs.filter(status=status_filter)

        start_param = _parse_dt(request.GET.get('start'))
        end_param = _parse_filter_end_dt(request.GET.get('end'))
        if start_param:
            qs = qs.filter(end_time__gt=start_param)
        if end_param:
            qs = qs.filter(start_time__lt=end_param)

        category = request.GET.get('category')
        if category:
            qs = qs.filter(category=category)

        venue_id = request.GET.get('venue_id')
        if venue_id:
            qs = qs.filter(venues__id=venue_id).distinct()

        need_volunteers = request.GET.get('need_volunteers', '').lower() in ('true', '1', 'yes')

        results = []
        for ev in qs.order_by('start_time'):
            item = _serialize_event(ev, current_user=user, include_registrations=False)
            if need_volunteers and item['volunteer_summary']['total_remaining'] <= 0:
                continue
            results.append(item)

        return JsonResponse({'events': results}, status=200)

    # POST: 僅管理者 / 最高管理者可建立社區活動
    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)
    if not role_info['is_admin_or_superadmin']:
        return JsonResponse({'error': '權限不足，僅管理者可建立社區活動。'}, status=403)

    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'error': '無效的 JSON 格式。'}, status=400)

    try:
        payload = _create_events_from_payload(data, user, is_application=False)
        return JsonResponse(payload, status=201)
    except ValidationError as e:
        return JsonResponse({'error': _format_validation_error(e)}, status=400)
    except Exception as e:
        return JsonResponse({'error': f'建立活動失敗：{str(e)}'}, status=400)


@csrf_exempt
@require_http_methods(["POST"])
def event_apply_api(request):
    """POST /api/events/apply/ 已登入使用者送出活動申請（狀態為待審核，須管理者核准發佈）"""
    user = get_authenticated_user(request)
    if not user:
        return JsonResponse({'error': '請先登入系統後再申請舉辦活動。'}, status=401)

    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'error': '無效的 JSON 格式。'}, status=400)

    try:
        payload = _create_events_from_payload(data, user, is_application=True)
        return JsonResponse(payload, status=201)
    except ValidationError as e:
        return JsonResponse({'error': _format_validation_error(e)}, status=400)
    except Exception as e:
        return JsonResponse({'error': f'送出活動申請失敗：{str(e)}'}, status=400)


@csrf_exempt
@require_http_methods(["GET", "PATCH", "DELETE"])
def event_detail_api(request, pk):
    """GET / PATCH / DELETE /api/events/<pk>/"""
    user = get_authenticated_user(request)
    role_info = get_user_role_info(user)

    try:
        event = CommunityEvent.objects.select_related('organizer').prefetch_related(
            'venues',
            'registrations__user__profile',
            'volunteer_roles__registrations__user__profile',
        ).get(pk=pk)
    except CommunityEvent.DoesNotExist:
        return JsonResponse({'error': '找不到該社區活動。'}, status=404)

    if request.method == "GET":
        is_owner = bool(user and event.organizer_id == user.id)
        if (event.status != CommunityEvent.Status.PUBLISHED or not event.is_public) and not (role_info['is_admin_or_superadmin'] or is_owner):
            return JsonResponse({'error': '找不到該社區活動或無權限檢視。'}, status=404)
        return JsonResponse(
            _serialize_event(event, current_user=user, include_registrations=role_info['is_admin_or_superadmin']),
            status=200
        )

    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)
    if not role_info['is_admin_or_superadmin']:
        return JsonResponse({'error': '權限不足，僅管理者可異動社區活動。'}, status=403)

    if request.method == "DELETE":
        with transaction.atomic():
            if event.status == CommunityEvent.Status.DRAFT and not event.linked_reservations.exists():
                event.delete()
                return JsonResponse({'message': '草稿活動已刪除。'}, status=200)
            event.status = CommunityEvent.Status.CANCELLED
            event.save()
            event.sync_venue_reservations(acting_user=user)
        return JsonResponse({'message': '活動已取消，連動的場地預約已釋放。'}, status=200)

    # PATCH
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'error': '無效的 JSON 格式。'}, status=400)

    try:
        with transaction.atomic():
            for field in ('title', 'category', 'description', 'custom_location', 'status'):
                if field in data:
                    setattr(event, field, data[field])
            if 'is_external' in data:
                event.is_external = bool(data['is_external'])
            if 'is_public' in data:
                event.is_public = bool(data['is_public'])
            if 'start_time' in data:
                dt = _parse_dt(data['start_time'])
                if not dt:
                    raise ValidationError("開始時間格式無效。")
                event.start_time = dt
            if 'end_time' in data:
                dt = _parse_dt(data['end_time'])
                if not dt:
                    raise ValidationError("結束時間格式無效。")
                event.end_time = dt

            event.save()

            if 'venue_ids' in data:
                if event.is_external:
                    event.venues.clear()
                else:
                    venue_ids = data['venue_ids'] or []
                    venues = list(Venue.objects.filter(id__in=venue_ids))
                    if len(venues) != len(set(venue_ids)):
                        raise ValidationError("部分指定的場地不存在。")
                    if any(v.name in ("社區公園", "其他場地") for v in venues) and not (event.custom_location or "").strip():
                        raise ValidationError("選擇「社區公園」或「其他場地」時，請於備註註明活動的地方。")
                    event.venues.set(venues)

            event.sync_venue_reservations(acting_user=user)

        return JsonResponse(_serialize_event(event, current_user=user, include_registrations=True), status=200)
    except ValidationError as e:
        return JsonResponse({'error': _format_validation_error(e)}, status=400)


@csrf_exempt
@require_http_methods(["POST"])
def event_role_create_api(request, event_id):
    """POST /api/events/<event_id>/roles/ 新增志工崗位 (管理者)"""
    user = get_authenticated_user(request)
    role_info = get_user_role_info(user)
    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)
    if not role_info['is_admin_or_superadmin']:
        return JsonResponse({'error': '權限不足。'}, status=403)

    try:
        event = CommunityEvent.objects.get(pk=event_id)
    except CommunityEvent.DoesNotExist:
        return JsonResponse({'error': '找不到該社區活動。'}, status=404)

    try:
        data = json.loads(request.body or '{}')
        role = VolunteerRole.objects.create(
            event=event,
            name=data.get('name', ''),
            description=data.get('description', ''),
            required_count=int(data.get('required_count', 1)),
            allow_waitlist=bool(data.get('allow_waitlist', True)),
            shift_start=_parse_dt(data.get('shift_start')),
            shift_end=_parse_dt(data.get('shift_end')),
        )
        return JsonResponse(_serialize_role(role, current_user=user, include_registrations=True), status=201)
    except (ValidationError, ValueError, json.JSONDecodeError) as e:
        msg = _format_validation_error(e) if isinstance(e, ValidationError) else '輸入資料格式有誤。'
        return JsonResponse({'error': msg}, status=400)


@csrf_exempt
@require_http_methods(["PATCH", "DELETE"])
def role_detail_api(request, role_id):
    """PATCH / DELETE /api/roles/<role_id>/ 管理志工崗位 (管理者)"""
    user = get_authenticated_user(request)
    role_info = get_user_role_info(user)
    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)
    if not role_info['is_admin_or_superadmin']:
        return JsonResponse({'error': '權限不足。'}, status=403)

    try:
        role = VolunteerRole.objects.get(pk=role_id)
    except VolunteerRole.DoesNotExist:
        return JsonResponse({'error': '找不到該勤務組別。'}, status=404)

    if request.method == "DELETE":
        role.delete()
        return JsonResponse({'message': '志工勤務組別已刪除。'}, status=200)

    try:
        data = json.loads(request.body or '{}')
        if 'name' in data:
            role.name = data['name']
        if 'description' in data:
            role.description = data['description']
        if 'required_count' in data:
            role.required_count = int(data['required_count'])
        if 'allow_waitlist' in data:
            role.allow_waitlist = bool(data['allow_waitlist'])
        role.save()
        return JsonResponse(_serialize_role(role, current_user=user, include_registrations=True), status=200)
    except (ValidationError, ValueError, json.JSONDecodeError) as e:
        msg = _format_validation_error(e) if isinstance(e, ValidationError) else '輸入資料格式有誤。'
        return JsonResponse({'error': msg}, status=400)


@csrf_exempt
@require_http_methods(["POST"])
def volunteer_register_api(request, role_id):
    """POST /api/roles/<role_id>/register/ 志工一鍵報名（支援登入帳號或免登入填寫姓名電話）"""
    user = get_authenticated_user(request)
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'error': '無效的 JSON 格式。'}, status=400)

    guest_name = (data.get('guest_name') or '').strip()
    guest_phone = (data.get('guest_phone') or '').strip()
    note = (data.get('note') or '').strip()

    try:
        if not user or not user.is_authenticated:
            if not guest_name or not guest_phone:
                return JsonResponse({'error': '免登入快速登記請填寫「姓名」與「聯絡電話」。'}, status=400)
            reg = VolunteerRegistration.register_volunteer(
                role_id=role_id,
                user=None,
                guest_name=guest_name,
                guest_phone=guest_phone,
                note=note
            )
        elif guest_name:
            reg = VolunteerRegistration.register_volunteer(
                role_id=role_id,
                user=None,
                guest_name=guest_name,
                guest_phone=guest_phone,
                note=note
            )
        else:
            reg = VolunteerRegistration.register_volunteer(
                role_id=role_id,
                user=user,
                note=note
            )

        return JsonResponse({
            'id': reg.id,
            'role_id': reg.role_id,
            'status': reg.status,
            'status_display': reg.get_status_display(),
            'volunteer_name': reg.volunteer_name,
            'note': reg.note,
            'message': f"已完成登記（{reg.get_status_display()}）"
        }, status=201)
    except VolunteerRole.DoesNotExist:
        return JsonResponse({'error': '找不到該勤務組別。'}, status=404)
    except ValidationError as e:
        return JsonResponse({'error': _format_validation_error(e)}, status=400)


@csrf_exempt
@require_http_methods(["PATCH"])
def registration_action_api(request, pk):
    """PATCH /api/registrations/<pk>/ 取消報名(自動遞補候補)或現場簽到"""
    user = get_authenticated_user(request)
    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)

    role_info = get_user_role_info(user)
    try:
        reg = VolunteerRegistration.objects.select_related('role', 'role__event').get(pk=pk)
    except VolunteerRegistration.DoesNotExist:
        return JsonResponse({'error': '找不到該筆志工登記紀錄。'}, status=404)

    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'error': '無效的 JSON 格式。'}, status=400)

    action = data.get('action')

    if action == 'cancel':
        if reg.user_id != user.id and not role_info['is_admin_or_superadmin']:
            return JsonResponse({'error': '您無權取消他人的志工登記。'}, status=403)
        promoted = reg.cancel_and_promote()
        return JsonResponse({
            'id': reg.id,
            'status': reg.status,
            'status_display': reg.get_status_display(),
            'promoted_registration_id': promoted.id if promoted else None,
            'message': '已取消志工登記' + ('，並已自動遞補一位候補志工。' if promoted else '。')
        }, status=200)

    if action == 'check_in':
        if not role_info['is_admin_or_superadmin']:
            return JsonResponse({'error': '權限不足，僅管理者可執行志工報到。'}, status=403)
        try:
            reg.mark_checked_in()
        except ValidationError as e:
            return JsonResponse({'error': _format_validation_error(e)}, status=400)
        return JsonResponse({
            'id': reg.id,
            'status': reg.status,
            'status_display': reg.get_status_display(),
            'checked_in_at': reg.checked_in_at.isoformat(),
            'message': '已完成現場報到。'
        }, status=200)

    return JsonResponse({'error': '不支援的操作類型 (action 須為 cancel 或 check_in)。'}, status=400)


@csrf_exempt
@require_http_methods(["POST"])
def event_register_api(request, event_id):
    """POST /api/events/<event_id>/register/ 活動自由報名（支援登入帳號或免登入填寫姓名電話）"""
    user = get_authenticated_user(request)
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'error': '無效的 JSON 格式。'}, status=400)

    guest_name = (data.get('guest_name') or '').strip()
    guest_phone = (data.get('guest_phone') or '').strip()
    note = (data.get('note') or '').strip()

    try:
        if not user or not user.is_authenticated:
            if not guest_name or not guest_phone:
                return JsonResponse({'error': '免登入自由報名請填寫「姓名」與「聯絡電話」。'}, status=400)
            reg = EventRegistration.register_participant(
                event_id=event_id,
                user=None,
                guest_name=guest_name,
                guest_phone=guest_phone,
                note=note
            )
        elif guest_name:
            reg = EventRegistration.register_participant(
                event_id=event_id,
                user=None,
                guest_name=guest_name,
                guest_phone=guest_phone,
                note=note
            )
        else:
            reg = EventRegistration.register_participant(
                event_id=event_id,
                user=user,
                note=note
            )

        return JsonResponse({
            'id': reg.id,
            'event_id': reg.event_id,
            'status': reg.status,
            'status_display': reg.get_status_display(),
            'participant_name': reg.participant_name,
            'note': reg.note,
            'message': f"已完成活動報名（{reg.get_status_display()}）"
        }, status=201)
    except CommunityEvent.DoesNotExist:
        return JsonResponse({'error': '找不到該社區活動。'}, status=404)
    except ValidationError as e:
        return JsonResponse({'error': _format_validation_error(e)}, status=400)


@csrf_exempt
@require_http_methods(["PATCH"])
def event_registration_action_api(request, pk):
    """PATCH /api/event-registrations/<pk>/ 取消活動報名或現場報到"""
    user = get_authenticated_user(request)
    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)

    role_info = get_user_role_info(user)
    try:
        reg = EventRegistration.objects.select_related('event').get(pk=pk)
    except EventRegistration.DoesNotExist:
        return JsonResponse({'error': '找不到該筆活動報名紀錄。'}, status=404)

    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'error': '無效的 JSON 格式。'}, status=400)

    action = data.get('action')

    if action == 'cancel':
        if reg.user_id != user.id and not role_info['is_admin_or_superadmin']:
            return JsonResponse({'error': '您無權取消他人的活動報名。'}, status=403)
        reg.cancel()
        return JsonResponse({
            'id': reg.id,
            'status': reg.status,
            'status_display': reg.get_status_display(),
            'message': '已取消活動報名。'
        }, status=200)

    if action == 'check_in':
        if not role_info['is_admin_or_superadmin']:
            return JsonResponse({'error': '權限不足，僅管理者可執行現場報到。'}, status=403)
        try:
            reg.mark_checked_in()
        except ValidationError as e:
            return JsonResponse({'error': _format_validation_error(e)}, status=400)
        return JsonResponse({
            'id': reg.id,
            'status': reg.status,
            'status_display': reg.get_status_display(),
            'checked_in_at': reg.checked_in_at.isoformat(),
            'message': '已完成現場報到。'
        }, status=200)

    return JsonResponse({'error': '不支援的操作類型 (action 須為 cancel 或 check_in)。'}, status=400)


@require_http_methods(["GET"])
def my_schedule_api(request):
    """GET /api/my-schedule/ 取得登入者的個人場地預約、活動報名與志工班表"""
    user = get_authenticated_user(request)
    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)

    reservations = Reservation.objects.filter(user=user).select_related('venue').order_by('-start_time')[:50]
    event_regs = EventRegistration.objects.filter(user=user).select_related(
        'event'
    ).prefetch_related('event__venues').order_by('-event__start_time')[:50]
    vol_regs = VolunteerRegistration.objects.filter(user=user).select_related(
        'role', 'role__event'
    ).prefetch_related('role__event__venues').order_by('-role__event__start_time')[:50]
    my_apps = CommunityEvent.objects.filter(organizer=user).prefetch_related('venues').order_by('-created_at')[:50]

    return JsonResponse({
        'my_applications': [
            {
                'id': ev.id,
                'title': ev.title,
                'category_display': ev.get_category_display(),
                'location_display': ev.location_display,
                'start_time': ev.start_time.isoformat(),
                'end_time': ev.end_time.isoformat(),
                'status': ev.status,
                'status_display': ev.get_status_display(),
            }
            for ev in my_apps
        ],
        'reservations': [
            {
                'id': r.id,
                'venue_id': r.venue_id,
                'venue_name': r.venue.name,
                'start_time': r.start_time.isoformat(),
                'end_time': r.end_time.isoformat(),
                'reason': r.reason,
                'status': r.status,
                'status_display': r.get_status_display(),
            }
            for r in reservations
        ],
        'event_registrations': [
            {
                'id': reg.id,
                'event_id': reg.event_id,
                'event_title': reg.event.title,
                'event_category_display': reg.event.get_category_display(),
                'location_display': reg.event.location_display,
                'start_time': reg.event.start_time.isoformat(),
                'end_time': reg.event.end_time.isoformat(),
                'status': reg.status,
                'status_display': reg.get_status_display(),
                'note': reg.note,
            }
            for reg in event_regs
        ],
        'volunteer_registrations': [
            {
                'id': reg.id,
                'role_id': reg.role_id,
                'role_name': reg.role.name,
                'event_id': reg.role.event_id,
                'event_title': reg.role.event.title,
                'event_category_display': reg.role.event.get_category_display(),
                'location_display': reg.role.event.location_display,
                'shift_start': reg.role.effective_start.isoformat(),
                'shift_end': reg.role.effective_end.isoformat(),
                'status': reg.status,
                'status_display': reg.get_status_display(),
                'note': reg.note,
            }
            for reg in vol_regs
        ]
    }, status=200)


def _collect_event_registration_rows(event):
    """彙整活動自由報名與志工崗位報名明細列（不含已取消）"""
    headers = ['活動名稱', '報名類別/勤務組別', '姓名', '聯絡電話', '報名狀態', '備註', '登記時間', '報到時間']
    rows = []
    tz = timezone.get_current_timezone()

    for reg in event.registrations.exclude(status=EventRegistration.Status.CANCELLED):
        created_str = reg.created_at.astimezone(tz).strftime('%Y-%m-%d %H:%M')
        checked_str = reg.checked_in_at.astimezone(tz).strftime('%Y-%m-%d %H:%M') if reg.checked_in_at else ''
        rows.append([
            event.title,
            '活動自由報名',
            reg.participant_name,
            reg.participant_phone,
            reg.get_status_display(),
            reg.note,
            created_str,
            checked_str,
        ])

    for role in event.volunteer_roles.all():
        for reg in role.registrations.exclude(status=VolunteerRegistration.Status.CANCELLED):
            created_str = reg.created_at.astimezone(tz).strftime('%Y-%m-%d %H:%M')
            checked_str = reg.checked_in_at.astimezone(tz).strftime('%Y-%m-%d %H:%M') if reg.checked_in_at else ''
            rows.append([
                event.title,
                role.name,
                reg.volunteer_name,
                reg.volunteer_phone,
                reg.get_status_display(),
                reg.note,
                created_str,
                checked_str,
            ])

    return headers, rows


def _col_letter(idx):
    """將 1-based 欄位索引轉為 Excel 欄位代號 (A, B, ..., AA)"""
    letters = []
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        letters.append(chr(65 + rem))
    return ''.join(reversed(letters))


def _sanitize_xml_text(val):
    """移除 XML 1.0 不允許的控制字元並跳脫特殊字元"""
    text = '' if val is None else str(val)
    cleaned = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)
    return xml_escape(cleaned)


def _build_xlsx_bytes(sheet_title, headers, rows):
    """使用標準函式庫產生相容 Excel / Numbers / LibreOffice 的 .xlsx 二進位內容"""
    safe_sheet = re.sub(r'[\\/*?:\[\]]+', '_', (sheet_title or 'Sheet1').strip())[:31] or 'Sheet1'
    all_rows = [headers] + rows

    # 計算各欄建議寬度（中文依字元寬度加權）
    col_widths = [max(10, len(str(h)) * 2 + 4) for h in headers]
    for r in rows:
        for i, val in enumerate(r):
            if i < len(col_widths):
                w = sum(2 if ord(ch) > 127 else 1 for ch in str(val or '')) + 4
                if w > col_widths[i]:
                    col_widths[i] = min(w, 48)

    cols_xml = ''.join(
        f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(col_widths)
    )

    row_xml_parts = []
    for r_idx, row in enumerate(all_rows, start=1):
        style_attr = ' s="1"' if r_idx == 1 else ''
        cells = []
        for c_idx, val in enumerate(row, start=1):
            ref = f'{_col_letter(c_idx)}{r_idx}'
            cells.append(f'<c r="{ref}" t="inlineStr"{style_attr}><is><t>{_sanitize_xml_text(val)}</t></is></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<cols>{cols_xml}</cols>'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
        '</worksheet>'
    )

    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>'
    )

    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{_sanitize_xml_text(safe_sheet)}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )

    workbook_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><color rgb="FF0F4C81"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFEEF5FC"/></patternFill></fill>'
        '</fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
        '</cellXfs>'
        '</styleSheet>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', content_types_xml)
        zf.writestr('_rels/.rels', rels_xml)
        zf.writestr('xl/workbook.xml', workbook_xml)
        zf.writestr('xl/_rels/workbook.xml.rels', workbook_rels_xml)
        zf.writestr('xl/styles.xml', styles_xml)
        zf.writestr('xl/worksheets/sheet1.xml', sheet_xml)
    return buf.getvalue()


@require_http_methods(["GET"])
def event_volunteers_export_csv(request, event_id):
    """GET /api/events/<event_id>/volunteers/export/ 匯出活動志工名單 CSV (管理者或活動登記者)"""
    user = get_authenticated_user(request)
    role_info = get_user_role_info(user)
    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)

    try:
        event = CommunityEvent.objects.prefetch_related(
            'registrations__user__profile',
            'volunteer_roles__registrations__user__profile',
        ).get(pk=event_id)
    except CommunityEvent.DoesNotExist:
        return JsonResponse({'error': '找不到該社區活動。'}, status=404)

    if not (role_info['is_admin_or_superadmin'] or event.organizer_id == user.id):
        return JsonResponse({'error': '權限不足，僅管理者或活動登記者可匯出名單。'}, status=403)

    response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
    response['Content-Disposition'] = f'attachment; filename="volunteers_event_{event.id}.csv"'

    headers, rows = _collect_event_registration_rows(event)
    writer = csv.writer(response)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)

    return response


@require_http_methods(["GET"])
def event_registrations_export_excel(request, event_id):
    """GET /api/events/<event_id>/export-excel/ 下載活動報名資料 Excel (.xlsx)，檔名為活動名稱"""
    user = get_authenticated_user(request)
    role_info = get_user_role_info(user)
    if not user:
        return JsonResponse({'error': '請先登入系統。'}, status=401)

    try:
        event = CommunityEvent.objects.prefetch_related(
            'registrations__user__profile',
            'volunteer_roles__registrations__user__profile',
        ).get(pk=event_id)
    except CommunityEvent.DoesNotExist:
        return JsonResponse({'error': '找不到該社區活動。'}, status=404)

    if not (role_info['is_admin_or_superadmin'] or event.organizer_id == user.id):
        return JsonResponse({'error': '權限不足，僅管理者或活動登記者可下載報名資料。'}, status=403)

    headers, rows = _collect_event_registration_rows(event)
    xlsx_bytes = _build_xlsx_bytes('報名名單', headers, rows)

    safe_title = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', (event.title or '').strip()).strip(' .')
    if not safe_title:
        safe_title = f'event_{event.id}'
    encoded_filename = quote(f'{safe_title}.xlsx')

    response = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = (
        f'attachment; filename="event_{event.id}.xlsx"; filename*=UTF-8\'\'{encoded_filename}'
    )
    return response


def _escape_ics_text(val):
    """依 RFC 5545 跳脫 iCalendar 文字欄位"""
    text = str(val or '')
    text = text.replace('\\', '\\\\').replace('\r\n', '\\n').replace('\n', '\\n').replace(';', '\\;').replace(',', '\\,')
    return text


def _format_ics_utc(dt):
    """將 aware datetime 轉為 UTC iCalendar 格式 (YYYYMMDDTHHMMSSZ)"""
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt.astimezone(dt_timezone.utc).strftime('%Y%m%dT%H%M%SZ')


@require_http_methods(["GET"])
def event_export_ics_api(request):
    """GET /api/events/export-ics/ 匯出指定月份或全年的公開社區活動為 .ics（支援 Google 日曆匯入）"""
    scope = request.GET.get('scope', 'month').lower()
    now_local = timezone.localtime(timezone.now())

    try:
        year = int(request.GET.get('year') or now_local.year)
    except (TypeError, ValueError):
        return JsonResponse({'error': '年份格式無效。'}, status=400)

    if year < 2000 or year > 2100:
        return JsonResponse({'error': '年份超出有效範圍。'}, status=400)

    tz = timezone.get_current_timezone()
    if scope == 'year':
        range_start = timezone.make_aware(datetime(year, 1, 1, 0, 0, 0), tz)
        range_end = timezone.make_aware(datetime(year + 1, 1, 1, 0, 0, 0), tz)
        filename = f"songshan_calendar_{year}.ics"
        cal_name = f"慈濟松山聯絡處 {year}年行事曆"
    else:
        try:
            month = int(request.GET.get('month') or now_local.month)
        except (TypeError, ValueError):
            return JsonResponse({'error': '月份格式無效。'}, status=400)
        if month < 1 or month > 12:
            return JsonResponse({'error': '月份須介於 1 至 12 之間。'}, status=400)

        last_day = calendar.monthrange(year, month)[1]
        range_start = timezone.make_aware(datetime(year, month, 1, 0, 0, 0), tz)
        range_end = timezone.make_aware(datetime(year, month, last_day, 23, 59, 59), tz)
        filename = f"songshan_calendar_{year}_{month:02d}.ics"
        cal_name = f"慈濟松山聯絡處 {year}年{month}月行事曆"

    qs = CommunityEvent.objects.filter(
        status=CommunityEvent.Status.PUBLISHED,
        is_public=True,
        end_time__gt=range_start,
        start_time__lt=range_end,
    ).prefetch_related('venues').order_by('start_time')

    category = request.GET.get('category')
    if category:
        qs = qs.filter(category=category)

    dtstamp = _format_ics_utc(timezone.now())
    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//TzuChi Songshan//Venue & Event Calendar//ZH',
        'CALSCALE:GREGORIAN',
        'METHOD:PUBLISH',
        f'X-WR-CALNAME:{_escape_ics_text(cal_name)}',
        'X-WR-TIMEZONE:Asia/Taipei',
    ]

    for ev in qs:
        desc_parts = [f"類別：{ev.get_category_display()}"]
        if ev.description:
            desc_parts.append(ev.description.strip())
        desc_text = '\n'.join(desc_parts)

        lines.extend([
            'BEGIN:VEVENT',
            f'UID:songshan-event-{ev.id}@venue.linfrank.synology.me',
            f'DTSTAMP:{dtstamp}',
            f'DTSTART:{_format_ics_utc(ev.start_time)}',
            f'DTEND:{_format_ics_utc(ev.end_time)}',
            f'SUMMARY:{_escape_ics_text(ev.title)}',
            f'LOCATION:{_escape_ics_text(ev.location_display)}',
            f'DESCRIPTION:{_escape_ics_text(desc_text)}',
            'STATUS:CONFIRMED',
            'END:VEVENT',
        ])

    lines.append('END:VCALENDAR')
    ics_content = '\r\n'.join(lines) + '\r\n'

    disposition = 'attachment' if request.GET.get('download') == '1' else 'inline'
    response = HttpResponse(ics_content.encode('utf-8'), content_type='text/calendar; charset=utf-8')
    response['Content-Disposition'] = f'{disposition}; filename="{filename}"'
    return response
