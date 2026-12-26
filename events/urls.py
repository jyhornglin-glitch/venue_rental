from django.urls import path
from . import views

urlpatterns = [
    path('api/events/', views.event_list_create_api, name='api_events'),
    path('api/events/apply/', views.event_apply_api, name='api_event_apply'),
    path('api/events/export-ics/', views.event_export_ics_api, name='api_event_export_ics'),
    path('api/events/calendar.ics', views.event_export_ics_api, name='api_event_calendar_ics'),
    path('api/events/<int:pk>/', views.event_detail_api, name='api_event_detail'),
    path('api/events/<int:event_id>/register/', views.event_register_api, name='api_event_register'),
    path('api/events/<int:event_id>/roles/', views.event_role_create_api, name='api_event_roles'),
    path('api/events/<int:event_id>/volunteers/export/', views.event_volunteers_export_csv, name='api_event_volunteers_export'),
    path('api/events/<int:event_id>/export-excel/', views.event_registrations_export_excel, name='api_event_export_excel'),
    path('api/event-registrations/<int:pk>/', views.event_registration_action_api, name='api_event_registration_action'),
    path('api/roles/<int:role_id>/register/', views.volunteer_register_api, name='api_volunteer_register'),
    path('api/roles/<int:role_id>/', views.role_detail_api, name='api_role_detail'),
    path('api/registrations/<int:pk>/', views.registration_action_api, name='api_registration_action'),
    path('api/my-schedule/', views.my_schedule_api, name='api_my_schedule'),
]
