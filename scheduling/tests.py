from datetime import timedelta

from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import Appointment, AvailableDay
from . import services


def make_user(username, *, staff=False, verified=True):
    user = User.objects.create_user(
        username=username, email=f'{username}@example.com', password='str0ng-pass-123',
        is_staff=staff, is_superuser=staff,
    )
    user.profile.is_verified = verified
    user.profile.save()
    return user


class AppointmentBookingTests(APITestCase):
    def setUp(self):
        self.user = make_user('guest')
        self.admin = make_user('admin', staff=True)
        self.tomorrow = timezone.localdate() + timedelta(days=1)
        AvailableDay.objects.create(date=self.tomorrow, type='tea_tasting')

    def book(self, user=None, date=None, **extra):
        if user:
            self.client.force_authenticate(user=user)
        payload = {'date': (date or self.tomorrow).isoformat(), **extra}
        return self.client.post('/api/appointments/', payload, format='json')

    def test_booking_available_day_succeeds(self):
        response = self.book(self.user)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Appointment.objects.count(), 1)
        self.assertEqual(Appointment.objects.get().status, 'pending')

    def test_booking_requires_authentication(self):
        response = self.book()
        self.assertEqual(response.status_code, 401)

    def test_booking_unavailable_day_fails(self):
        response = self.book(self.user, date=self.tomorrow + timedelta(days=1))
        self.assertEqual(response.status_code, 400)

    def test_booking_past_or_today_fails(self):
        response = self.book(self.user, date=timezone.localdate())
        self.assertEqual(response.status_code, 400)

    def test_duplicate_booking_same_day_fails(self):
        self.book(self.user)
        response = self.book(self.user)
        self.assertEqual(response.status_code, 400)
        self.assertIn('already have an appointment', response.data['error'])

    def test_capacity_enforced_and_denied_frees_spot(self):
        for i in range(services.MAX_SPOTS_PER_DAY):
            self.book(make_user(f'guest{i}'))
        response = self.book(self.user)
        self.assertEqual(response.status_code, 400)
        self.assertIn('No spots left', response.data['error'])

        # Denying an appointment frees the spot.
        appointment = Appointment.objects.first()
        appointment.status = 'denied'
        appointment.save()
        response = self.book(self.user)
        self.assertEqual(response.status_code, 201)

    def test_walk_in_requires_staff(self):
        walk_in = {
            'walk_in_first_name': 'Walk', 'walk_in_last_name': 'In',
            'walk_in_email': 'walkin@example.com', 'walk_in_phone': '5551234567',
        }
        response = self.book(self.user, **walk_in)
        self.assertEqual(response.status_code, 403)

        response = self.book(self.admin, **walk_in)
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(Appointment.objects.get(walk_in_email='walkin@example.com').user)

    def test_walk_in_requires_all_fields(self):
        response = self.book(self.admin, walk_in_first_name='OnlyFirst')
        self.assertEqual(response.status_code, 400)


class AppointmentPrivacyTests(APITestCase):
    def setUp(self):
        self.user = make_user('guest')
        self.admin = make_user('admin', staff=True)
        self.tomorrow = timezone.localdate() + timedelta(days=1)
        AvailableDay.objects.create(date=self.tomorrow, type='tea_tasting')
        Appointment.objects.create(
            user=None, date=self.tomorrow, day_type='tea_tasting', status='pending',
            walk_in_first_name='Walk', walk_in_last_name='In',
            walk_in_email='walkin@example.com', walk_in_phone='5551234567',
        )
        Appointment.objects.create(
            user=self.user, date=self.tomorrow, day_type='tea_tasting',
            status='flagged', reason='double booked',
        )

    def test_anonymous_list_has_no_pii(self):
        response = self.client.get('/api/appointments/')
        self.assertEqual(response.status_code, 200)
        for item in response.data:
            self.assertNotIn('walk_in_email', item)
            self.assertNotIn('walk_in_phone', item)
            self.assertNotIn('user', item)
            self.assertNotIn('reason', item)

    def test_owner_sees_reason_but_not_walk_in_pii(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get('/api/users/appointments/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['reason'], 'double booked')

    def test_staff_list_includes_details(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get('/api/appointments/')
        self.assertEqual(response.status_code, 200)
        walk_in = next(a for a in response.data if a.get('walk_in_email'))
        self.assertEqual(walk_in['walk_in_email'], 'walkin@example.com')
        registered = next(a for a in response.data if a.get('user'))
        self.assertEqual(registered['user']['username'], 'guest')

    def test_available_days_public_shape(self):
        response = self.client.get('/api/available-days/')
        self.assertEqual(response.status_code, 200)
        day = response.data[0]
        self.assertEqual(day['spots_left'], services.MAX_SPOTS_PER_DAY - 2)
        self.assertNotIn('appointments', day)

    def test_available_days_staff_includes_appointments(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get('/api/available-days/')
        self.assertIn('appointments', response.data[0])
        self.assertEqual(len(response.data[0]['appointments']), 2)
