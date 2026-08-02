from rest_framework import serializers
from .models import Appointment, AvailableDay
from users.serializers import UserSerializer


class AppointmentSerializer(serializers.ModelSerializer):
    """Serializes appointments while keeping personal data away from non-staff callers.

    Everyone gets the scheduling facts (date, type, status). Staff additionally get
    the walk-in contact details and the nested user object; the owner of an
    appointment additionally gets the flag ``reason``.
    """

    status_display = serializers.CharField(source='get_status_display', read_only=True)
    day_type_display = serializers.CharField(source='get_day_type_display', read_only=True)

    class Meta:
        model = Appointment
        fields = [
            'id', 'date', 'day_type', 'day_type_display', 'status', 'status_display',
            'spots_left', 'reason', 'user',
            'walk_in_first_name', 'walk_in_last_name', 'walk_in_email', 'walk_in_phone',
        ]
        read_only_fields = fields

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        is_staff = bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))
        is_owner = bool(user and user.is_authenticated and instance.user_id == user.id)

        if is_staff:
            representation['user'] = (
                UserSerializer(instance.user).data if instance.user else None
            )
        else:
            # Strip personally identifiable information for non-staff callers.
            for field in ('walk_in_first_name', 'walk_in_last_name',
                          'walk_in_email', 'walk_in_phone', 'user'):
                representation.pop(field, None)
            if not is_owner:
                representation.pop('reason', None)

        return representation


class AvailableDaySerializer(serializers.ModelSerializer):
    class Meta:
        model = AvailableDay
        fields = '__all__'
