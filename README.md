# CIPD Help Forum

Production-ready Django platform for independent CIPD, CMI, and CIPS learning support. It provides a public marketing site, role-aware client/writer/administrator workspaces, quote and order workflows, secure file handling, conversations, and hosted payment hand-offs.

This is an independent support service. It is not affiliated with or endorsed by CIPD, CMI, CIPS, or any awarding body.

## Stack

- Django 5, Django REST Framework, and Simple JWT
- Render PostgreSQL in production, Docker Compose PostgreSQL for local container development, and SQLite for native local development when `DB_ENGINE` is unset
- Stripe and Paystack hosted Checkout with signed webhook verification
- Gunicorn, Docker Compose, and environment-only secrets

## Local setup

1. Create and activate a virtual environment, then install `requirements.txt`.
2. For native development, run without `DB_ENGINE` to use the default local SQLite database. Export a unique `DJANGO_SECRET_KEY` and any other variables needed by your environment. Copy `.env.example` to `.env` when using Docker Compose; Compose supplies that file to its containers.
3. Run migrations and seed the course catalogue:

```powershell
python manage.py migrate
python manage.py seed_catalogue
python manage.py runserver
```

The app is available at `http://127.0.0.1:8000/`. Use the Django admin at `/django-admin/` only for platform administration.

## Initial administrator

Set `ADMIN_EMAIL` and `ADMIN_INITIAL_PASSWORD` in the environment, then run the idempotent bootstrap command:

```powershell
python manage.py bootstrap_admin
```

The command intentionally refuses to place an administrator password in source control.

## Docker deployment

Set production values in `.env`, especially `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, `DB_PASSWORD`, mail credentials, and payment credentials. Then start the application:

```powershell
docker compose up --build -d
```

The web container applies migrations, initializes the idempotent course catalogue, and collects static assets before Gunicorn starts. Persistent named volumes hold PostgreSQL data, media uploads, and collected static files. Terminate TLS at a reverse proxy and set `DJANGO_SECURE_SSL_REDIRECT=1` in production.

## Render deployment

This repository includes [`render.yaml`](render.yaml), which creates a paid Docker web service, a Render PostgreSQL database in Frankfurt, a health check at `/healthz/`, and a persistent disk at `/app/media` for uploaded work. Render builds the root [`Dockerfile`](Dockerfile), which installs the application Python dependencies and collects static assets. Render then runs database migrations and course-catalogue seeding before deployment. At service startup, the Docker entrypoint grants the non-root application user ownership of the attached media disk before Gunicorn starts.

1. Push this project to a private GitHub or GitLab repository, then in Render select **New +** > **Blueprint** and choose that repository.
2. Review the generated web service and PostgreSQL database. Keep both in the same region, then apply the Blueprint.
3. In the web service's **Environment** page, add the values marked as secrets in `render.yaml`: mail credentials, `DEFAULT_FROM_EMAIL`, `SERVER_EMAIL`, `ADMIN_EMAIL`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, and `PAYSTACK_SECRET_KEY`. Do not place those values in Git or `.env.example`. Before the Blueprint is applied, create the Stripe endpoint for `https://cipdhelpforum.com/payments/webhooks/stripe/` in Stripe test mode and enter its endpoint-specific `whsec_...` signing secret, not the Stripe API secret key.
4. Deploy once, then add `cipdhelpforum.com` and `www.cipdhelpforum.com` in Render's **Settings** > **Custom Domains**. Create the DNS records in Cloudflare using the exact target Render displays. The Blueprint configures `PUBLIC_SITE_URL=https://cipdhelpforum.com`, `DJANGO_ALLOWED_HOSTS`, and `DJANGO_CSRF_TRUSTED_ORIGINS` for both host names. If the Render service already exists, add the same three values in its **Environment** page before redeploying. Keep `cipdhelpforum.com` as the canonical public address and redirect `www` to it at Cloudflare or Render.
5. Configure the payment providers with the deployed webhook URLs:

```text
https://cipdhelpforum.com/payments/webhooks/stripe/
https://cipdhelpforum.com/payments/webhooks/paystack/
```

   After creating the Stripe endpoint, copy its signing secret into `STRIPE_WEBHOOK_SECRET` on Render and redeploy the web service.

6. Create the first administrator through a one-time Render Shell session: set `ADMIN_EMAIL` and `ADMIN_INITIAL_PASSWORD` as temporary environment values, run `python manage.py bootstrap_admin`, then remove `ADMIN_INITIAL_PASSWORD` immediately.

### Switching an existing Render service from Python to Docker

The Blueprint defines the Docker runtime. After this revision is pushed to the connected branch, open the Render **Blueprint** page and select **Manual sync**. Review the change from Python to Docker and apply it. Do not create a replacement database or disk: retain `cipd-help-forum-db` and the existing `cipd-help-media` disk, moving its mount path to `/app/media` as part of the sync so existing uploads remain available. The Docker entrypoint repairs media-disk ownership at runtime, which avoids a non-root container user being blocked by a disk mounted after image build.

Monitor the deploy log for the Docker image build, static collection, migrations, catalogue seeding, and Gunicorn startup. Confirm `https://cipdhelpforum.com/healthz/` returns `200` after the deploy, then log in and test an existing upload. If the Docker deployment fails, revert this Blueprint change and sync again to return to Python; the database and disk are unaffected by the runtime selection.

The attached Render disk is appropriate for a single-instance launch. It preserves current file-upload behavior but does not support horizontal scaling or zero-downtime deploys. Before adding more web instances, move uploads to private S3-compatible object storage and retain the existing role-aware download endpoints.

### Resend SMTP values

After verifying the sending domain in Resend and creating an API key, use these values in Render's Environment page:

```text
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.resend.com
EMAIL_PORT=587
EMAIL_HOST_USER=resend
EMAIL_HOST_PASSWORD=your-resend-api-key
EMAIL_USE_TLS=1
DEFAULT_FROM_EMAIL=CIPD Help Forum <no-reply@cipdhelpforum.com>
SERVER_EMAIL=CIPD Help Forum <no-reply@cipdhelpforum.com>
```

`EMAIL_HOST_PASSWORD` is the Resend API key and must remain a Render secret. `DEFAULT_FROM_EMAIL` must use the domain verified in Resend.

## Payment configuration

Stripe is ready when `STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET` are set. Configure the provider webhook to `https://cipdhelpforum.com/payments/webhooks/stripe/` and subscribe to Checkout completion events. Stripe supports GBP, EUR, and USD checkout for this application. The webhook verifies Stripe's signature, payment amount, and currency before fulfilling an order.

Paystack is ready when `PAYSTACK_SECRET_KEY` is set. Configure its webhook URL as `https://cipdhelpforum.com/payments/webhooks/paystack/`. Paystack signs webhook payloads with an HMAC-SHA512 signature derived from the secret key; the application verifies that signature and then verifies the transaction with Paystack before fulfilling an order. This application offers Paystack for USD checkout only.

## Verification

```powershell
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

## Security notes

- Passwords require upper- and lower-case letters, a number, and a symbol; Django's standard password checks remain enabled.
- Email verification is required before protected account actions and JWT issuance.
- Email and phone changes are staged: the existing value remains active until the account holder confirms a short-lived, single-use code with their current password. Email-change codes go to the proposed address and notify both addresses after completion; phone-change codes and notices go to the existing verified email address.
- Login, registration, reset, verification resend, admin login, and quote requests are cache-throttled.
- Uploaded files are size/type validated, protected by role-aware download views, and stored outside static assets.
- Production cookie, HSTS, clickjacking, MIME-sniffing, referrer, and HTTPS settings are environment-driven.
