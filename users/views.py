from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError
from django.contrib.auth.models import User
from django.db.models import Q
from django.core.mail import send_mail
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
import json
from django.contrib.sessions.models import Session
from django.utils import timezone
from rest_framework.permissions import AllowAny
from django.db import transaction

from .serializers import UserSerializer, RegisterSerializer
from scheduling.serializers import AppointmentSerializer
from scheduling.models import Appointment
from scheduling.permissions import IsAdminOrReadOnly
from rest_framework_simplejwt.views import TokenRefreshView
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from .tokens import email_verification_token
from .models import Profile  # Ensure Profile is imported

class RegisterView(generics.CreateAPIView):
    """
    API view to handle user registration.
    """
    queryset = User.objects.all()
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]

    def create(self, request, *args, **kwargs):
        response = super().create(request, *args, **kwargs)
        response.data['verification_email_sent'] = self.verification_email_sent
        return response

    def perform_create(self, serializer):
        user = serializer.save()
        self.verification_email_sent = True
        try:
            send_verification_email(user)
        except Exception:
            # Account creation must not fail because SMTP is down; the user can
            # use "Resend verification email" from the login page.
            self.verification_email_sent = False

def send_verification_email(user):
    """
    Function to send email verification to the user.
    """
    token = email_verification_token.make_token(user)
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    
    verification_link = f"{settings.FRONTEND_URL}/verify-email/{uid}/{token}/"

    subject = "Verify your email address"
    message = f"Hi {user.username},\n\nPlease verify your email by clicking the link below:\n{verification_link}\n\nIf you did not sign up for this account, please ignore this email."

    send_mail(
        subject,
        message,
        settings.EMAIL_HOST_USER,
        [user.email],
        fail_silently=False,
    )

@api_view(['POST'])
@permission_classes([AllowAny])
def resend_verification_email(request):
    """
    API view to resend verification email using the email or username from the request.
    """
    identifier = (request.data.get('email') or request.data.get('username') or '').strip()
    
    if not identifier:
        return Response({'error': 'Email or username is required.'}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        user = User.objects.filter(
            Q(email__iexact=identifier) | Q(username__iexact=identifier)
        ).first()
        if not user:
            return Response(
                {'message': 'If an account with that identifier exists, a verification email has been sent.'},
                status=status.HTTP_200_OK,
            )

        if user.profile.is_verified:
            return Response({'message': 'Your email is already verified.'}, status=status.HTTP_400_BAD_REQUEST)
        
        # Resend the verification email
        send_verification_email(user)
        return Response({'message': 'Verification email resent.'}, status=status.HTTP_200_OK)
    
    except Exception:
        return Response({'error': 'An error occurred while processing your request.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

@api_view(['GET'])
@permission_classes([AllowAny])
def verify_email(request, uidb64, token):
    """
    View to verify user's email using a token sent in the email.
    """
    try:
        uid = urlsafe_base64_decode(uidb64).decode()
        user = get_object_or_404(User, pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        return JsonResponse({'error': 'Invalid link'}, status=400)

    if email_verification_token.check_token(user, token):
        # Ensure the Profile exists
        profile, created = Profile.objects.get_or_create(user=user)
        profile.is_verified = True  # Set is_verified to True
        profile.save()
        return JsonResponse({'message': 'Email verified successfully'}, status=200)
    else:
        return JsonResponse({'error': 'Invalid or expired token'}, status=400)

@method_decorator(csrf_exempt, name='dispatch')
class CookieTokenRefreshView(TokenRefreshView):
    """Refreshes the JWT pair using the HttpOnly refresh cookie.

    The tokens live in HttpOnly cookies, so the new access (and rotated refresh)
    token must be re-set as cookies here — returning them in the body would be
    invisible to the frontend.
    """

    def post(self, request, *args, **kwargs):
        refresh_token = request.data.get('refresh') or request.COOKIES.get('refresh_token')
        if not refresh_token:
            return Response({'error': 'No refresh token found'}, status=status.HTTP_400_BAD_REQUEST)

        serializer = self.get_serializer(data={'refresh': refresh_token})
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError:
            return Response({'error': 'Invalid or expired refresh token'},
                            status=status.HTTP_401_UNAUTHORIZED)

        data = serializer.validated_data
        response = Response({'message': 'Token refreshed'}, status=status.HTTP_200_OK)
        cookie_kwargs = {
            'httponly': True,
            'secure': settings.AUTH_COOKIE_SECURE,
            'samesite': settings.AUTH_COOKIE_SAMESITE,
            'path': '/',
        }
        response.set_cookie('access_token', data['access'], **cookie_kwargs)
        if 'refresh' in data:  # present when ROTATE_REFRESH_TOKENS is enabled
            response.set_cookie('refresh_token', data['refresh'], **cookie_kwargs)
        return response

@api_view(['POST'])
@permission_classes([AllowAny])
def login_view(request):
    """
    API view to handle user login.
    """
    username_email = (request.data.get('username_email') or '').strip()
    password = request.data.get('password')
    user = User.objects.filter(
        Q(username__iexact=username_email) | Q(email__iexact=username_email)
    ).first()

    if user and user.check_password(password):
        if not user.profile.is_verified:
            return Response({'error': 'Email is not verified.'}, status=status.HTTP_401_UNAUTHORIZED)

        refresh = RefreshToken.for_user(user)
        access_token = str(refresh.access_token)
        refresh_token = str(refresh)
        user_data = UserSerializer(user).data

        response = Response({
            'user': user_data,
            'message': 'Login successful'
        }, status=status.HTTP_200_OK)

        # Set the access and refresh tokens in HttpOnly cookies
        response.set_cookie(
            key='access_token',
            value=access_token,
            httponly=True,
            secure=settings.AUTH_COOKIE_SECURE,
            samesite=settings.AUTH_COOKIE_SAMESITE,
            path='/'
        )
        response.set_cookie(
            key='refresh_token',
            value=refresh_token,
            httponly=True,
            secure=settings.AUTH_COOKIE_SECURE,
            samesite=settings.AUTH_COOKIE_SAMESITE,
            path='/'
        )

        return response

    return Response({'error': 'Invalid credentials'}, status=status.HTTP_401_UNAUTHORIZED)

@api_view(['POST'])
@permission_classes([AllowAny])
def logout_view(request):
    """Clears auth cookies and blacklists the refresh token.

    AllowAny so a user with an expired access token can still log out cleanly.
    """
    refresh_token = request.COOKIES.get('refresh_token')
    if refresh_token:
        try:
            RefreshToken(refresh_token).blacklist()
        except TokenError:
            pass  # Already expired/blacklisted — cookies still get cleared below.

    response = Response({'message': 'Logged out successfully'}, status=status.HTTP_200_OK)
    response.delete_cookie(
        'access_token', path='/', samesite=settings.AUTH_COOKIE_SAMESITE,
    )
    response.delete_cookie(
        'refresh_token', path='/', samesite=settings.AUTH_COOKIE_SAMESITE,
    )
    return response


@api_view(['GET'])
@authentication_classes([])
@permission_classes([AllowAny])
def session_status(request):
    """Report whether auth cookies exist without turning anonymous state into a 401."""
    return Response({
        'has_session': bool(
            request.COOKIES.get('access_token') or
            request.COOKIES.get('refresh_token')
        )
    })

@api_view(['GET'])
@permission_classes([AllowAny])
def set_csrf(request):
    """
    Simple view to set the CSRF token cookie.
    """
    return Response({'message': 'CSRF cookie set'})

@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def check_user(request):
    """
    API view to get the authenticated user's profile.
    """
    user = request.user
    user_data = UserSerializer(user).data
    return Response(user_data, status=status.HTTP_200_OK)

@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def check_superuser(request):
    is_superuser = request.user.is_superuser
    return Response({'is_superuser': is_superuser})

@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def user_appointments(request):
    """
    API view to get authenticated user's appointments.
    """
    user = request.user
    appointments = Appointment.objects.filter(user=user).order_by('-date')
    serializer = AppointmentSerializer(appointments, many=True, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)

@api_view(['POST'])
@permission_classes([AllowAny])
def password_reset_request(request):
    """
    API view to handle password reset request. Sends a reset email.
    """
    email = (request.data.get('email') or '').strip()
    if email:
        associated_users = User.objects.filter(email__iexact=email)
        if associated_users.exists():
            for user in associated_users:
                subject = "Password Reset Requested"
                reset_link = f"{settings.FRONTEND_URL}/reset/{urlsafe_base64_encode(force_bytes(user.pk))}/{default_token_generator.make_token(user)}"

                email_content = f"Hi {user.username},\nClick the link below to reset your password:\n{reset_link}\nIf you did not request this, please ignore this email."

                try:
                    send_mail(subject, email_content, settings.EMAIL_HOST_USER, [user.email], fail_silently=False)
                except Exception:
                    return Response({'error': 'We could not send a password reset email. Please try again later.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
            return Response({'message': 'Password reset email sent'}, status=status.HTTP_200_OK)
        return Response({'message': 'If an account uses that email, a reset link has been sent.'}, status=status.HTTP_200_OK)
    return Response({'error': 'Email is required'}, status=status.HTTP_400_BAD_REQUEST)

@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def custom_password_reset_confirm(request, uidb64, token):
    """
    Custom view to confirm password reset from the link in the email.
    """
    if request.method == 'POST':
        try:
            uid = urlsafe_base64_decode(uidb64).decode()
            user = get_object_or_404(User, pk=uid)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return JsonResponse({'error': 'Invalid user or token'}, status=400)

        if default_token_generator.check_token(user, token):
            try:
                data = json.loads(request.body)
                new_password = data.get('new_password1')
                confirm_password = data.get('new_password2')
            except json.JSONDecodeError:
                return JsonResponse({'error': 'Invalid JSON'}, status=400)

            if new_password and confirm_password and new_password == confirm_password:
                try:
                    validate_password(new_password, user)
                except ValidationError as error:
                    return JsonResponse({'error': ' '.join(error.messages)}, status=400)
                user.set_password(new_password)
                user.save()

                # Invalidate all sessions for the user
                sessions = Session.objects.filter(expire_date__gte=timezone.now())
                for session in sessions:
                    try:
                        data = session.get_decoded()
                        if data.get('_auth_user_id') == str(user.id):
                            session.delete()
                    except Exception as e:
                        # Optionally log the error
                        pass

                return JsonResponse({'message': 'Password reset successful'}, status=200)
            else:
                return JsonResponse({'error': 'Passwords do not match'}, status=400)
        else:
            return JsonResponse({'error': 'Invalid token or user'}, status=400)
    return JsonResponse({'error': 'POST request required'}, status=400)

@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def account_deletion_request(request):
    """
    API view to handle account deletion request. Sends a confirmation email.
    """
    password = request.data.get('password')
    user = request.user

    # Verify password
    if not user.check_password(password):
        return Response({'error': 'Incorrect password'}, status=status.HTTP_400_BAD_REQUEST)

    # Generate deletion token
    uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)

    # Build deletion link
    deletion_link = f"{settings.FRONTEND_URL}/users/delete-account-confirm/{uidb64}/{token}"

    # Send email
    subject = "Account Deletion Requested"
    email_content = f"Hi {user.username},\n\nClick the link below to permanently delete your account:\n{deletion_link}\n\nIf you did not request this, please ignore this email."

    send_mail(
        subject,
        email_content,
        settings.EMAIL_HOST_USER,
        [user.email],
        fail_silently=False,
    )

    return Response({'message': 'Account deletion email sent'}, status=status.HTTP_200_OK)

@api_view(['POST'])
@permission_classes([AllowAny])
def account_deletion_confirm(request, uidb64, token):
    try:
        uid = urlsafe_base64_decode(uidb64).decode()
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        return Response({'error': 'Invalid link'}, status=status.HTTP_400_BAD_REQUEST)

    # Verify token
    if not default_token_generator.check_token(user, token):
        return Response({'error': 'Invalid or expired token'}, status=status.HTTP_400_BAD_REQUEST)

    # Delete related profile explicitly
    Profile.objects.filter(user=user).delete()

    # Delete user account
    user.delete()

    return Response({'message': 'Account deleted successfully'}, status=status.HTTP_200_OK)


@api_view(['PUT'])
@permission_classes([permissions.IsAuthenticated])
def update_user(request):
    user = request.user
    data = request.data

    # Uniqueness checks up front so the user gets a clear message instead of a 500.
    new_username = data.get('username')
    if new_username and new_username.casefold() != user.username.casefold() and \
            User.objects.filter(username__iexact=new_username).exclude(pk=user.pk).exists():
        return Response({'error': 'That username is already taken.'}, status=status.HTTP_400_BAD_REQUEST)

    new_email = data.get('email')
    if new_email and new_email.casefold() != user.email.casefold() and \
            User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
        return Response({'error': 'An account with that email already exists.'}, status=status.HTTP_400_BAD_REQUEST)

    with transaction.atomic():
        try:
            updated_fields = {}

            # Update basic user fields
            if 'first_name' in data and data['first_name'] != user.first_name:
                user.first_name = data['first_name']
                updated_fields['first_name'] = data['first_name']
            
            if 'last_name' in data and data['last_name'] != user.last_name:
                user.last_name = data['last_name']
                updated_fields['last_name'] = data['last_name']

            if 'email' in data and data['email'] != user.email:
                user.email = data['email']
                updated_fields['email'] = data['email']

            if 'username' in data and data['username'] != user.username:
                user.username = data['username']
                updated_fields['username'] = data['username']

            # Handle Profile updates (e.g., phone number)
            if 'profile' in data and 'phone_number' in data['profile']:
                profile, _ = Profile.objects.get_or_create(user=user)
                if data['profile']['phone_number'] != profile.phone_number:
                    profile.phone_number = data['profile']['phone_number']
                    updated_fields['profile_phone_number'] = data['profile']['phone_number']
                    profile.save()  # Save profile changes

            # Save user changes and serialize response
            user.save()
            serializer = UserSerializer(user)
            return Response({'user': serializer.data, 'updated_fields': updated_fields}, status=status.HTTP_200_OK)

        except Exception as e:
            return Response({'error': 'Failed to update profile.', 'details': str(e)}, status=status.HTTP_400_BAD_REQUEST)
