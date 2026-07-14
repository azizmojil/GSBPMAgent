import logging
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.status import HTTP_200_OK, HTTP_202_ACCEPTED
from rest_framework.views import APIView

from .models import ClassificationFeedback, EventRecord
from .privacy import redact
from .serializers import ClassificationFeedbackSerializer, SaaSEventSerializer
from .workflow import GSBPMSwarm


logger = logging.getLogger("gsbpm.api")


class EventIngestionView(APIView):
    swarm_class = GSBPMSwarm

    def post(self, request):
        serializer = SaaSEventSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        event = serializer.validated_data
        tenant_id = request.user.tenant_id

        EventRecord.objects.filter(expires_at__lt=timezone.now()).delete()
        existing = EventRecord.objects.filter(
            tenant_id=tenant_id, event_id=event["event_id"]
        ).first()
        if existing:
            return Response(self._acknowledgement(existing, duplicate=True), status=HTTP_200_OK)

        correlation_id = event.get("correlation", {}).get("correlation_id", "")
        try:
            with transaction.atomic():
                record = EventRecord.objects.create(
                    tenant_id=tenant_id,
                    event_id=event["event_id"],
                    action=event["action"],
                    actor_id=event["actor"]["id"],
                    event_timestamp=event["timestamp"],
                    correlation_id=correlation_id,
                    redacted_payload=redact(event["payload"]),
                    expires_at=timezone.now() + timedelta(days=settings.GSBPM_EVENT_RETENTION_DAYS),
                )
        except IntegrityError:
            record = EventRecord.objects.get(tenant_id=tenant_id, event_id=event["event_id"])
            return Response(self._acknowledgement(record, duplicate=True), status=HTTP_200_OK)

        try:
            result = self.swarm_class().invoke(event)
            record.result = result
            record.review_required = result["review_required"]
            record.status = (
                EventRecord.Status.REVIEW if record.review_required else EventRecord.Status.COMPLETED
            )
            record.save(update_fields=("result", "review_required", "status", "updated_at"))
        except Exception:
            record.status = EventRecord.Status.FAILED
            record.save(update_fields=("status", "updated_at"))
            logger.exception(
                "event_processing_failed tenant_id=%s event_id=%s correlation_id=%s",
                tenant_id, event["event_id"], correlation_id,
            )
            raise

        return Response(self._acknowledgement(record), status=HTTP_202_ACCEPTED)

    @staticmethod
    def _acknowledgement(record, duplicate=False):
        return {
            "event_id": record.event_id,
            "correlation_id": record.correlation_id,
            "status": record.status,
            "duplicate": duplicate,
            "result": record.result or None,
        }


class ClassificationFeedbackView(APIView):
    def post(self, request, event_id):
        serializer = ClassificationFeedbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        event = EventRecord.objects.filter(
            tenant_id=request.user.tenant_id, event_id=event_id
        ).first()
        if event is None:
            raise NotFound("Event not found.")
        feedback, _ = ClassificationFeedback.objects.update_or_create(
            event=event, defaults=serializer.validated_data
        )
        totals = ClassificationFeedback.objects.filter(
            event__tenant_id=request.user.tenant_id
        )
        total_count = totals.count()
        accuracy = totals.filter(correct=True).count() / total_count if total_count else 0.0
        logger.info(
            "classification_feedback tenant_id=%s event_id=%s correct=%s accuracy=%.3f",
            request.user.tenant_id, event_id, feedback.correct, accuracy,
        )
        return Response(
            {"event_id": event_id, "recorded": True, "observed_accuracy": round(accuracy, 3)}
        )
