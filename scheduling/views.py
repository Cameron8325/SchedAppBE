from datetime import datetime

from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.db import transaction
from rest_framework import generics, status, permissions
from rest_framework.response import Response

from .models import Appointment, AvailableDay
from .serializers import AppointmentSerializer, AvailableDaySerializer
from .permissions import IsAdminOrReadOnly
from . import services


class AppointmentListCreate(generics.ListCreateAPIView):
    queryset = Appointment.objects.all().order_by('date')
    serializer_class = AppointmentSerializer

    def get_permissions(self):
        if self.request.method == 'GET':
            # Anyone may list appointments; the serializer strips PII for non-staff.
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated()]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        date_str = request.data.get('date')
        if not date_str:
            return Response({'error': 'Date is required'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            parsed_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except (TypeError, ValueError):
            return Response({'error': 'Invalid date format. Use YYYY-MM-DD.'},
                            status=status.HTTP_400_BAD_REQUEST)

        if parsed_date <= timezone.localdate():
            return Response({'error': 'Appointments must be booked at least one day in advance.'},
                            status=status.HTTP_400_BAD_REQUEST)

        try:
            # Lock this date before checking the last seat or duplicate bookings.
            available_day = AvailableDay.objects.select_for_update().get(date=parsed_date)
        except AvailableDay.DoesNotExist:
            return Response({'error': 'This day is not available for appointments'},
                            status=status.HTTP_400_BAD_REQUEST)

        active = services.active_appointments(parsed_date)
        if active.count() >= services.MAX_SPOTS_PER_DAY:
            return Response({'error': 'No spots left for this day'},
                            status=status.HTTP_400_BAD_REQUEST)

        walk_in_fields = {
            'walk_in_first_name': (request.data.get('walk_in_first_name') or '').strip(),
            'walk_in_last_name': (request.data.get('walk_in_last_name') or '').strip(),
            'walk_in_email': (request.data.get('walk_in_email') or '').strip(),
            'walk_in_phone': (request.data.get('walk_in_phone') or '').strip(),
        }
        is_walk_in = any(walk_in_fields.values())

        if is_walk_in:
            if not (request.user.is_staff or request.user.is_superuser):
                return Response({'error': 'Unauthorized to create walk-in appointments'},
                                status=status.HTTP_403_FORBIDDEN)
            if not all(walk_in_fields.values()):
                return Response({'error': 'All walk-in details (first name, last name, email, phone) are required.'},
                                status=status.HTTP_400_BAD_REQUEST)
            try:
                validate_email(walk_in_fields['walk_in_email'])
            except ValidationError:
                return Response({'error': 'Please provide a valid walk-in email address.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if len(walk_in_fields['walk_in_phone']) > 15:
                return Response({'error': 'Walk-in phone number must be 15 characters or fewer.'},
                                status=status.HTTP_400_BAD_REQUEST)

            appointment = Appointment.objects.create(
                user=None,
                date=parsed_date,
                day_type=available_day.type,
                status='pending',
                **walk_in_fields,
            )
        else:
            if active.filter(user=request.user).exists():
                return Response({'error': 'You already have an appointment requested for this day.'},
                                status=status.HTTP_400_BAD_REQUEST)
            appointment = Appointment.objects.create(
                user=request.user,
                date=parsed_date,
                day_type=available_day.type,
                status='pending',
            )

        services.sync_spots_left(parsed_date)
        services.notify(
            appointment,
            'Appointment Request Received',
            f'Your appointment request for {appointment.date} '
            f'({appointment.get_day_type_display()}) has been received and is pending approval.',
        )

        serializer = self.get_serializer(appointment)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class AvailableDayListCreate(generics.ListCreateAPIView):
    queryset = AvailableDay.objects.all().order_by('date')
    serializer_class = AvailableDaySerializer
    permission_classes = [IsAdminOrReadOnly]

    def get(self, request, *args, **kwargs):
        is_staff = bool(request.user and request.user.is_authenticated
                        and (request.user.is_staff or request.user.is_superuser))
        days = []
        for available_day in self.get_queryset():
            appointments = services.active_appointments(available_day.date)
            day_data = {
                'date': available_day.date,
                'type': available_day.type,
                'spots_left': max(services.MAX_SPOTS_PER_DAY - appointments.count(), 0),
            }
            if is_staff:
                # Full appointment details are only exposed to staff (admin agenda view).
                day_data['appointments'] = AppointmentSerializer(
                    appointments, many=True, context={'request': request}
                ).data
            days.append(day_data)
        return Response(days)
