from django.urls import path

from .views import ClassificationFeedbackView, EventIngestionView


urlpatterns = [
    path("events/", EventIngestionView.as_view(), name="event-ingestion"),
    path(
        "events/<str:event_id>/feedback/",
        ClassificationFeedbackView.as_view(),
        name="classification-feedback",
    ),
]
