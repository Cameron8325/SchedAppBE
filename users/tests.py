from rest_framework.test import APITestCase

from django.contrib.auth.models import User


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
