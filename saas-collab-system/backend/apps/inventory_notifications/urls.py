from django.urls import path
from .api import SettingsView,ReminderView,OptionsView,ReportView
urlpatterns=[path('settings/',SettingsView.as_view()),path('settings/reminders/',ReminderView.as_view()),path('settings/reminders/options/',OptionsView.as_view()),path('settings/reminders/<int:pk>/',ReminderView.as_view()),path('reminder-reports/<uuid:report_id>/',ReportView.as_view())]

from .followup import ReportIssuesView
urlpatterns += [path("reminder-reports/<uuid:report_id>/issues/",ReportIssuesView.as_view())]
