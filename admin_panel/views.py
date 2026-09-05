from datetime import datetime, timedelta

from django.contrib.auth.models import User
from django.db.models import Q
from django.db.models import F
from django.db import transaction
from users.models import Profile
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, IsAdminUser
from rest_framework.response import Response

from users.serializers import UserSerializer
from scheduling.models import Appointment, AvailableDay
from scheduling.serializers import AppointmentSerializer
from scheduling import services


def _locked_appointment(pk, **filters):
    # Match reservation lock order: date first, then appointment. This also
    # prevents two owner actions from locking different bookings on one date.
    date = Appointment.objects.values_list('date', flat=True).get(pk=pk, **filters)
    AvailableDay.objects.select_for_update().filter(date=date).first()
    return Appointment.objects.select_for_update().get(pk=pk, **filters)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def update_tokens(request, user_id):
    try:
        user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        return Response({'error': 'User not found'}, status=status.HTTP_404_NOT_FOUND)

    tokens = request.data.get('tokens')
    if not isinstance(tokens, int) or tokens < 0:
        return Response({'error': 'Tokens must be a non-negative integer.'},
                        status=status.HTTP_400_BAD_REQUEST)

    user.profile.tokens = tokens
    user.profile.save()
    return Response({'message': 'Tokens updated successfully'}, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAdminUser])
@transaction.atomic
def approve_appointment(request, pk):
    try:
        appointment = _locked_appointment(pk)
    except Appointment.DoesNotExist:
        return Response({'error': 'Appointment not found'}, status=status.HTTP_404_NOT_FOUND)

    if appointment.status in ('denied', 'to_completion'):
        return Response({'error': 'A denied or completed appointment cannot be approved. Create a new request if needed.'}, status=status.HTTP_400_BAD_REQUEST)

    appointment.status = 'confirmed'
    appointment.reason = ''
    appointment.save()
    services.sync_spots_left(appointment.date)

    services.notify(
        appointment,
        'Appointment Confirmed',
        f'Your appointment on {appointment.date} has been confirmed.',
    )
    serializer = AppointmentSerializer(appointment, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAdminUser])
@transaction.atomic
def deny_appointment(request, pk):
    try:
        appointment = _locked_appointment(pk)
    except Appointment.DoesNotExist:
        return Response({'error': 'Appointment not found'}, status=status.HTTP_404_NOT_FOUND)

    if appointment.status == 'to_completion':
        return Response({'error': 'A completed appointment cannot be denied.'}, status=status.HTTP_400_BAD_REQUEST)

    # Keep the record (with status "denied") so it shows in Processed Requests;
    # denied appointments no longer occupy a spot for the day.
    appointment.status = 'denied'
    appointment.save()
    services.sync_spots_left(appointment.date)

    services.notify(
        appointment,
        'Appointment Denied',
        f'Your appointment request for {appointment.date} has been denied.',
    )
    serializer = AppointmentSerializer(appointment, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@transaction.atomic
def flag_appointment(request, pk):
    reason = (request.data.get('reason') or '').strip()
    if not reason:
        return Response({'error': 'Reason for flagging is required'},
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        if request.user.is_staff or request.user.is_superuser:
            appointment = _locked_appointment(pk)
        else:
            # Regular users can only flag their own appointments.
            appointment = _locked_appointment(pk, user=request.user)
    except Appointment.DoesNotExist:
        return Response({'error': 'Appointment not found'}, status=status.HTTP_404_NOT_FOUND)

    if appointment.status in ('denied', 'to_completion'):
        return Response({'error': 'Only an active appointment can be flagged.'}, status=status.HTTP_400_BAD_REQUEST)

    appointment.status = 'flagged'
    appointment.reason = reason
    appointment.save()

    services.notify(
        appointment,
        'Appointment Flagged',
        f'Your appointment on {appointment.date} has been flagged. Reason: {reason}',
    )
    serializer = AppointmentSerializer(appointment, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAdminUser])
@transaction.atomic
def mark_to_completion(request, pk):
    try:
        appointment = _locked_appointment(pk)
    except Appointment.DoesNotExist:
        return Response({'error': 'Appointment not found'}, status=status.HTTP_404_NOT_FOUND)

    if appointment.status == 'to_completion':
        # Idempotent: never award loyalty tokens twice for the same appointment.
        serializer = AppointmentSerializer(appointment, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    if appointment.status == 'denied':
        return Response({'error': 'A denied appointment cannot be marked completed.'}, status=status.HTTP_400_BAD_REQUEST)

    appointment.status = 'to_completion'
    appointment.save()

    if appointment.user:
        Profile.objects.filter(user_id=appointment.user_id).update(tokens=F('tokens') + 1)

    services.notify(
        appointment,
        'Appointment Completed',
        f'Your appointment on {appointment.date} has been marked as completed. Thank you for visiting!',
    )
    serializer = AppointmentSerializer(appointment, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)


VALID_DAY_TYPES = {choice[0] for choice in AvailableDay.DAY_TYPES}


def _parse_range(start_str, end_str):
    start_date = datetime.strptime(start_str, '%Y-%m-%d').date()
    end_date = datetime.strptime(end_str, '%Y-%m-%d').date() if end_str else start_date
    return start_date, end_date


@api_view(['POST'])
@permission_classes([IsAdminUser])
def set_availability(request):
    start_date_str = request.data.get('start_date')
    end_date_str = request.data.get('end_date')
    day_type = request.data.get('type')

    if not start_date_str or not day_type:
        return Response({'error': 'Start date and type are required'},
                        status=status.HTTP_400_BAD_REQUEST)
    if day_type not in VALID_DAY_TYPES:
        return Response({'error': 'Invalid day type.'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        start_date, end_date = _parse_range(start_date_str, end_date_str)
    except ValueError:
        return Response({'error': 'Invalid date format. Use YYYY-MM-DD.'},
                        status=status.HTTP_400_BAD_REQUEST)

    if start_date > end_date:
        return Response({'error': 'Start date must be before end date'},
                        status=status.HTTP_400_BAD_REQUEST)

    current_date = start_date
    while current_date <= end_date:
        AvailableDay.objects.update_or_create(
            date=current_date,
            defaults={'type': day_type},
        )
        # Keep already-booked appointments in step with the day's (possibly new) type.
        Appointment.objects.filter(date=current_date).exclude(day_type=day_type).update(day_type=day_type)
        current_date += timedelta(days=1)

    return Response(
        {'message': f'Availability set for {start_date_str} - {end_date_str or start_date_str}'},
        status=status.HTTP_200_OK,
    )


@api_view(['DELETE'])
@permission_classes([IsAdminUser])
def remove_available_days(request):
    start_date_str = request.query_params.get('start_date')
    end_date_str = request.query_params.get('end_date')

    if not start_date_str or not end_date_str:
        return Response({'error': 'Start date and end date are required'},
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        start_date, end_date = _parse_range(start_date_str, end_date_str)
    except ValueError:
        return Response({'error': 'Invalid date format. Use YYYY-MM-DD.'},
                        status=status.HTTP_400_BAD_REQUEST)

    if start_date > end_date:
        return Response({'error': 'Start date must be before end date'},
                        status=status.HTTP_400_BAD_REQUEST)

    # Days with active (pending/confirmed/flagged) bookings must be
    # resolved first; silently deleting them would strand booked customers.
    booked_dates = sorted(set(
        Appointment.objects
        .filter(date__gte=start_date, date__lte=end_date)
        .filter(status__in=('pending', 'confirmed', 'flagged'))
        .values_list('date', flat=True)
    ))
    if booked_dates:
        formatted = ', '.join(d.strftime('%m/%d/%Y') for d in booked_dates)
        return Response(
            {'error': f'Cannot remove days with existing appointments: {formatted}. '
                      'Deny or complete those appointments first.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    AvailableDay.objects.filter(date__gte=start_date, date__lte=end_date).delete()
    return Response(
        {'message': f'Available days removed for {start_date_str} - {end_date_str}'},
        status=status.HTTP_200_OK,
    )


@api_view(['GET'])
@permission_classes([IsAdminUser])
def search_users(request):
    username = request.query_params.get('username')
    first_name = request.query_params.get('first_name')
    last_name = request.query_params.get('last_name')

    filters = Q()
    if username:
        filters &= Q(username__icontains=username)
    if first_name:
        filters &= Q(first_name__icontains=first_name)
    if last_name:
        filters &= Q(last_name__icontains=last_name)

    if not filters:
        return Response({'error': 'Please provide a search term.'},
                        status=status.HTTP_400_BAD_REQUEST)

    users = User.objects.filter(filters).order_by('username')[:25]
    if not users:
        return Response({'error': 'No users found.'}, status=status.HTTP_404_NOT_FOUND)

    serializer = UserSerializer(users, many=True)
    return Response(serializer.data)
