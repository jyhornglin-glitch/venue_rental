from django.contrib import admin
from .models import CommunityEvent, VolunteerRole, VolunteerRegistration, EventRegistration


class VolunteerRoleInline(admin.TabularInline):
    model = VolunteerRole
    extra = 1


@admin.register(CommunityEvent)
class CommunityEventAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'start_time', 'end_time', 'status', 'is_external', 'is_public')
    list_filter = ('category', 'status', 'is_external', 'is_public')
    search_fields = ('title', 'description', 'custom_location')
    inlines = [VolunteerRoleInline]


@admin.register(VolunteerRole)
class VolunteerRoleAdmin(admin.ModelAdmin):
    list_display = ('name', 'event', 'required_count', 'allow_waitlist')
    search_fields = ('name', 'event__title')


@admin.register(VolunteerRegistration)
class VolunteerRegistrationAdmin(admin.ModelAdmin):
    list_display = ('role', 'user', 'guest_name', 'status', 'created_at', 'checked_in_at')
    list_filter = ('status',)
    search_fields = ('guest_name', 'user__username', 'role__name', 'role__event__title')


@admin.register(EventRegistration)
class EventRegistrationAdmin(admin.ModelAdmin):
    list_display = ('event', 'user', 'guest_name', 'status', 'created_at', 'checked_in_at')
    list_filter = ('status',)
    search_fields = ('guest_name', 'user__username', 'event__title')
