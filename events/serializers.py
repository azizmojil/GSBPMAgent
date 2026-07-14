from rest_framework import serializers


class ActorSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=255)
    role = serializers.CharField(max_length=128, required=False, allow_blank=True)


class CorrelationSerializer(serializers.Serializer):
    correlation_id = serializers.CharField(max_length=128, required=False, allow_blank=True)
    causation_id = serializers.CharField(max_length=128, required=False, allow_blank=True)
    trace_id = serializers.CharField(max_length=128, required=False, allow_blank=True)


class SaaSEventSerializer(serializers.Serializer):
    event_id = serializers.CharField(max_length=128)
    action = serializers.CharField(max_length=255)
    payload = serializers.JSONField()
    actor = ActorSerializer()
    tenant_id = serializers.CharField(max_length=128)
    timestamp = serializers.DateTimeField()
    correlation = CorrelationSerializer(required=False, default=dict)

    def validate(self, attrs):
        request = self.context["request"]
        if attrs["tenant_id"] != request.user.tenant_id:
            raise serializers.ValidationError({"tenant_id": "Tenant does not match credentials."})
        if not isinstance(attrs["payload"], dict):
            raise serializers.ValidationError({"payload": "Must be a JSON object."})
        return attrs


class ClassificationFeedbackSerializer(serializers.Serializer):
    correct = serializers.BooleanField()
    expected_phase_id = serializers.IntegerField(min_value=1, max_value=8, required=False)
    expected_subprocess_id = serializers.CharField(max_length=16, required=False, allow_blank=True)
    expected_activity_id = serializers.CharField(max_length=16, required=False, allow_blank=True)

    def validate(self, attrs):
        if not attrs["correct"] and not attrs.get("expected_phase_id"):
            raise serializers.ValidationError(
                {"expected_phase_id": "Required when the classification is incorrect."}
            )
        return attrs
