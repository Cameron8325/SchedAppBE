# Gong Fu Tea Scheduler — Backend

Django 5 + Django REST Framework API for the Gong Fu Tea appointment
scheduler. Authentication uses SimpleJWT with the tokens stored in HttpOnly
cookies. Data lives in PostgreSQL.

## Apps

| App           | Responsibility                                                        |
| ------------- | --------------------------------------------------------------------- |
| `users`       | Registration, email verification, login/logout, token refresh, profile updates, password reset, account deletion |
| `scheduling`  | Available days, appointment booking (capacity, duplicates, walk-ins), business rules in `scheduling/services.py` |
| `admin_panel` | Staff actions: approve/deny/flag/complete appointments, manage availability, user search, loyalty tokens |

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env   # then fill in real values
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

The API listens on `http://localhost:8000`. The React frontend
(`../SchedAppFE`) expects that address by default.

## Business rules

- Each available day hosts at most **4** active appointments
  (`scheduling.services.MAX_SPOTS_PER_DAY`); denied appointments don't count.
- Appointments must be booked at least one day in advance.
- A user can hold only one active appointment per day.
- Walk-in appointments (no user account) can only be created by staff.
- Denying an appointment keeps the record with status `denied`.
- Marking an appointment completed awards the user one loyalty token, once.
- Available days with active appointments cannot be removed until those
  appointments are denied or completed.
- Appointment listings strip personal data (emails, phones, user objects) for
  non-staff callers; owners additionally see the flag `reason` on their own
  appointments.

## Tests

```bash
python manage.py test
```

The test suite runs against a throwaway local SQLite database (configured in
`settings.py`), so it never touches your PostgreSQL data.

## Deploy to Render + Neon

Create a Render Web Service from this repository (or use `render.yaml`) with:

- Build command: `bash build.sh`
- Start command: `gunicorn gongfu_tea_scheduler.wsgi:application`
- Health check path: `/health/`

Set the Render environment variables listed in `.env.example`. In production,
use `DEBUG=False`, HTTPS frontend origins, secure cookies with SameSite `None`,
and the Neon pooler connection fields with SSL and channel binding set to
`require`. Render's hostname is automatically accepted; add any custom API
domain to `ALLOWED_HOSTS` without an `https://` prefix.
