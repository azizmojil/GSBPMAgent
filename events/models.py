from django.db import models


class EventRecord(models.Model):
    class Status(models.TextChoices):
        PROCESSING = "processing"
        COMPLETED = "completed"
        REVIEW = "review"
        FAILED = "failed"

    tenant_id = models.CharField(max_length=128)
    event_id = models.CharField(max_length=128)
    action = models.CharField(max_length=255)
    actor_id = models.CharField(max_length=255)
    event_timestamp = models.DateTimeField()
    correlation_id = models.CharField(max_length=128, blank=True)
    redacted_payload = models.JSONField(default=dict)
    result = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PROCESSING)
    review_required = models.BooleanField(default=False)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("tenant_id", "event_id"), name="unique_event_per_tenant"
            )
        ]
        indexes = [
            models.Index(fields=("tenant_id", "created_at")),
            models.Index(fields=("expires_at",)),
        ]


class ClassificationFeedback(models.Model):
    event = models.OneToOneField(EventRecord, on_delete=models.CASCADE, related_name="feedback")
    correct = models.BooleanField()
    expected_phase_id = models.PositiveSmallIntegerField(null=True, blank=True)
    expected_subprocess_id = models.CharField(max_length=16, blank=True)
    expected_activity_id = models.CharField(max_length=16, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
