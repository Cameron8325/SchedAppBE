"""Business rules for appointment scheduling, shared by the public API and the admin panel."""
import logging

from django.core.mail import send_mail
from django.db import connection, transaction

from .models import Appointment

logger = logging.getLogger(__name__)

# Maximum number of guests that can be booked on a single available day.
MAX_SPOTS_PER_DAY = 4


def active_appointments(date):
    """Appointments that occupy a spot on the given date (denied ones do not)."""
    return Appointment.objects.filter(date=date).exclude(status='denied')


def spots_left(date):
    return max(MAX_SPOTS_PER_DAY - active_appointments(date).count(), 0)


def sync_spots_left(date):
    """Keep the denormalized ``spots_left`` column in step with the active bookings."""
    remaining = spots_left(date)
    Appointment.objects.filter(date=date).update(spots_left=remaining)
    return remaining


def appointment_recipient(appointment):
    if appointment.walk_in_email:
        return appointment.walk_in_email
    if appointment.user:
        return appointment.user.email
    return None


def notify(appointment, subject, message):
    """Send a notification email for an appointment without ever failing the request."""
    if connection.in_atomic_block:
        # Email must not hold reservation/status locks during a slow SMTP call.
        transaction.on_commit(lambda: notify(appointment, subject, message))
        return
    recipient = appointment_recipient(appointment)
    if not recipient:
        return
    try:
        send_mail(subject, message, None, [recipient], fail_silently=True)
    except Exception:  # pragma: no cover - defensive: SMTP config issues must not 500
        logger.exception("Failed to send appointment email to %s", recipient)
