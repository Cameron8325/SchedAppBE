from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from scheduling.models import Appointment, AvailableDay
from scheduling.tests import make_user


class AdminPanelTests(APITestCase):
    def setUp(self):
        self.user = make_user('guest')
        self.admin = make_user('admin', staff=True)
        self.tomorrow = timezone.localdate() + timedelta(days=1)
        AvailableDay.objects.create(date=self.tomorrow, type='tea_tasting')
        self.appointment = Appointment.objects.create(
            user=self.user, date=self.tomorrow, day_type='tea_tasting', status='pending',
        )
        self.client.force_authenticate(user=self.admin)

    def test_admin_endpoints_require_staff(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.post(f'/api/admin-panel/appointments/{self.appointment.pk}/approve/')
        self.assertEqual(response.status_code, 403)

    def test_approve_sets_confirmed(self):
        response = self.client.post(f'/api/admin-panel/appointments/{self.appointment.pk}/approve/')
        self.assertEqual(response.status_code, 200)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, 'confirmed')

    def test_deny_keeps_record_and_frees_spot(self):
        response = self.client.post(f'/api/admin-panel/appointments/{self.appointment.pk}/deny/')
        self.assertEqual(response.status_code, 200)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, 'denied')

    def test_mark_to_completion_awards_token_once(self):
        url = f'/api/admin-panel/appointments/{self.appointment.pk}/to_completion/'
        self.client.post(url)
        self.client.post(url)  # second click must not double-award
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.tokens, 1)

    def test_user_can_flag_own_appointment_only(self):
        other = make_user('other')
        self.client.force_authenticate(user=other)
        response = self.client.post(
            f'/api/admin-panel/appointments/{self.appointment.pk}/flag/',
            {'reason': 'not mine'}, format='json',
        )
        self.assertEqual(response.status_code, 404)

        self.client.force_authenticate(user=self.user)
        response = self.client.post(
            f'/api/admin-panel/appointments/{self.appointment.pk}/flag/',
            {'reason': 'need to reschedule'}, format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, 'flagged')
        self.assertEqual(self.appointment.reason, 'need to reschedule')

    def test_flag_requires_reason(self):
        response = self.client.post(
            f'/api/admin-panel/appointments/{self.appointment.pk}/flag/', {}, format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_set_availability_updates_existing_appointment_type(self):
        response = self.client.post('/api/admin-panel/set-availability/', {
            'start_date': self.tomorrow.isoformat(),
            'end_date': self.tomorrow.isoformat(),
            'type': 'guided_meditation',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.day_type, 'guided_meditation')

    def test_set_availability_rejects_bad_type(self):
        response = self.client.post('/api/admin-panel/set-availability/', {
            'start_date': self.tomorrow.isoformat(), 'type': 'nonsense',
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_remove_availability_blocked_by_active_appointments(self):
        date = self.tomorrow.isoformat()
        response = self.client.delete(
            f'/api/admin-panel/remove-availability/?start_date={date}&end_date={date}'
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(AvailableDay.objects.filter(date=self.tomorrow).exists())

        # After denying the appointment removal works.
        self.client.post(f'/api/admin-panel/appointments/{self.appointment.pk}/deny/')
        response = self.client.delete(
            f'/api/admin-panel/remove-availability/?start_date={date}&end_date={date}'
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AvailableDay.objects.filter(date=self.tomorrow).exists())

    def test_update_tokens_validates_input(self):
        response = self.client.post(
            f'/api/admin-panel/update-tokens/{self.user.pk}/', {'tokens': -3}, format='json',
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            f'/api/admin-panel/update-tokens/{self.user.pk}/', {'tokens': 5}, format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.tokens, 5)

    def test_search_users(self):
        response = self.client.get('/api/admin-panel/search/?username=gue')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data[0]['username'], 'guest')

        response = self.client.get('/api/admin-panel/search/')
        self.assertEqual(response.status_code, 400)

    def test_denied_booking_cannot_reenter_the_live_calendar_or_earn_tokens(self):
        """Real owner flow: Deny used to leave Flag and Complete active (2026-09-05)."""
        root = f'/api/admin-panel/appointments/{self.appointment.pk}/'
        self.client.post(root + 'deny/')
        for action in ('approve/', 'flag/', 'to_completion/'):
            with self.subTest(action=action):
                response = self.client.post(root + action, {'reason': 'reschedule'}, format='json')
                self.assertEqual(response.status_code, 400)
                self.appointment.refresh_from_db()
                self.assertEqual(self.appointment.status, 'denied')
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.tokens, 0)

    def test_completed_booking_cannot_be_reopened_and_rewarded_twice(self):
        root = f'/api/admin-panel/appointments/{self.appointment.pk}/'
        self.client.post(root + 'approve/')
        self.client.post(root + 'to_completion/')
        for action in ('approve/', 'deny/', 'flag/'):
            self.assertEqual(self.client.post(root + action, {'reason': 'retry'}, format='json').status_code, 400)
        self.assertEqual(self.client.post(root + 'to_completion/').status_code, 200)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.tokens, 1)

    def test_removing_completed_day_preserves_visit_and_loyalty(self):
        self.client.post(f'/api/admin-panel/appointments/{self.appointment.pk}/to_completion/')
        date = self.tomorrow.isoformat()
        response = self.client.delete(f'/api/admin-panel/remove-availability/?start_date={date}&end_date={date}')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AvailableDay.objects.filter(date=self.tomorrow).exists())
        self.appointment.refresh_from_db()
        self.assertEqual(self.appointment.status, 'to_completion')
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.tokens, 1)
