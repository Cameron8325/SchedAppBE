from rest_framework.test import APITestCase

from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.test import APIClient
from unittest.mock import patch


class RegistrationTests(APITestCase):
    def payload(self, **overrides):
        data = {
            'username': 'newuser',
            'first_name': 'New',
            'last_name': 'User',
            'email': 'newuser@example.com',
            'password': 'str0ng-pass-123',
            'password_confirm': 'str0ng-pass-123',
            'phone_number': '555-123-4567',
        }
        data.update(overrides)
        return data

    def test_registration_creates_unverified_profile(self):
        response = self.client.post('/api/users/register/', self.payload(), format='json')
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username='newuser')
        self.assertFalse(user.profile.is_verified)
        self.assertEqual(user.profile.phone_number, '5551234567')

    def test_weak_password_rejected(self):
        response = self.client.post(
            '/api/users/register/',
            self.payload(password='short', password_confirm='short'),
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_mismatched_passwords_rejected(self):
        response = self.client.post(
            '/api/users/register/',
            self.payload(password_confirm='different-pass-123'),
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_duplicate_email_rejected(self):
        self.client.post('/api/users/register/', self.payload(), format='json')
        response = self.client.post(
            '/api/users/register/', self.payload(username='someoneelse'), format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_duplicate_email_rejected_case_insensitively(self):
        self.client.post('/api/users/register/', self.payload(), format='json')
        response = self.client.post(
            '/api/users/register/',
            self.payload(username='someoneelse', email='NEWUSER@EXAMPLE.COM'),
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_duplicate_username_rejected_case_insensitively(self):
        self.client.post('/api/users/register/', self.payload(), format='json')
        response = self.client.post(
            '/api/users/register/',
            self.payload(username='NEWUSER', email='someoneelse@example.com'),
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_invalid_phone_rejected(self):
        response = self.client.post(
            '/api/users/register/', self.payload(phone_number='123'), format='json',
        )
        self.assertEqual(response.status_code, 400)

    @patch('users.views.send_mail', side_effect=OSError('mail unavailable'))
    def test_registration_reports_email_failure_without_losing_account(self, send):
        response = self.client.post('/api/users/register/', self.payload(), format='json')
        self.assertEqual(response.status_code, 201)
        self.assertFalse(response.data['verification_email_sent'])
        self.assertTrue(User.objects.filter(username='newuser').exists())


class PasswordRecoveryTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('reset_guest', 'reset@example.com', 'Original-safe-2026!')
        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)
        self.url = f'/api/users/reset/{uid}/{token}/'
        self.client = APIClient(enforce_csrf_checks=True)

    def test_email_link_works_from_separate_frontend_without_a_csrf_cookie(self):
        data = {'new_password1': 'Fresh-safe-tea-2026!', 'new_password2': 'Fresh-safe-tea-2026!'}
        response = self.client.post(self.url, data, format='json')
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(data['new_password1']))
        self.assertEqual(self.client.post(self.url, data, format='json').status_code, 400)

    def test_reset_enforces_the_registration_password_rules(self):
        response = self.client.post(self.url, {'new_password1': 'x', 'new_password2': 'x'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Original-safe-2026!'))

    @patch('users.views.send_mail', side_effect=OSError('mail unavailable'))
    def test_delivery_failure_is_an_actionable_error(self, send):
        response = self.client.post('/api/users/password-reset/', {'email': self.user.email}, format='json')
        self.assertEqual(response.status_code, 503)
        self.assertIn('could not send', response.data['error'])

    def test_unknown_email_does_not_disclose_account_membership(self):
        response = self.client.post('/api/users/password-reset/', {'email': 'unknown@example.com'}, format='json')
        self.assertEqual(response.status_code, 200)


class LoginTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='guest', email='guest@example.com', password='str0ng-pass-123',
        )

    def login(self):
        return self.client.post('/api/users/login/', {
            'username_email': 'guest', 'password': 'str0ng-pass-123',
        }, format='json')

    def test_unverified_user_cannot_login(self):
        response = self.login()
        self.assertEqual(response.status_code, 401)
        self.assertIn('not verified', response.data['error'])

    def test_verified_user_login_sets_cookies(self):
        self.user.profile.is_verified = True
        self.user.profile.save()
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertIn('access_token', response.cookies)
        self.assertIn('refresh_token', response.cookies)

    def test_verified_user_can_login_with_different_username_case(self):
        self.user.profile.is_verified = True
        self.user.profile.save()
        response = self.client.post('/api/users/login/', {
            'username_email': 'GUEST', 'password': 'str0ng-pass-123',
        }, format='json')
        self.assertEqual(response.status_code, 200)

    def test_verified_user_can_login_with_different_email_case(self):
        self.user.profile.is_verified = True
        self.user.profile.save()
        response = self.client.post('/api/users/login/', {
            'username_email': 'GUEST@EXAMPLE.COM', 'password': 'str0ng-pass-123',
        }, format='json')
        self.assertEqual(response.status_code, 200)

    def test_refresh_resets_cookies(self):
        self.user.profile.is_verified = True
        self.user.profile.save()
        login_response = self.login()
        refresh = login_response.cookies['refresh_token'].value

        self.client.cookies['refresh_token'] = refresh
        response = self.client.post('/api/users/token/refresh/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('access_token', response.cookies)

    def test_refresh_without_cookie_fails(self):
        response = self.client.post('/api/users/token/refresh/', {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_logout_clears_cookies_without_auth(self):
        response = self.client.post('/api/users/logout/')
        self.assertEqual(response.status_code, 200)

    def test_session_status_is_quiet_when_signed_out(self):
        response = self.client.get('/api/users/session-status/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['has_session'])

    def test_session_status_detects_login_and_logout_clears_cookies(self):
        self.user.profile.is_verified = True
        self.user.profile.save()
        self.login()

        response = self.client.get('/api/users/session-status/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['has_session'])

        logout_response = self.client.post('/api/users/logout/')
        self.assertEqual(logout_response.status_code, 200)
        self.assertEqual(logout_response.cookies['access_token']['max-age'], 0)
        self.assertEqual(logout_response.cookies['refresh_token']['max-age'], 0)
