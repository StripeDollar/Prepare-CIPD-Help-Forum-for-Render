# CIPD Help Forum

Django platform for independent CIPD, CMI, and CIPS learner support, with client/writer/admin workspaces, order and payment workflows, protected document handling, and public portfolio, review, and blog pages.

This service is independent and is not affiliated with or endorsed by CIPD, CMI, CIPS, or any awarding body.

## Stack

- Django 5, Django REST Framework, Simple JWT, and Gunicorn
- PostgreSQL 18 for production; SQLite is available for local development
- Docker Compose for the web app, PostgreSQL, and Caddy reverse proxy with automatic HTTPS
- Stripe and Paystack hosted checkout with signed webhook verification
- WhiteNoise for fingerprinted static assets; a persistent volume for uploaded files

## Local development

1. Create and activate a Python virtual environment, then install `requirements.txt`.
2. Run the database migrations and seed the course catalogue:

```sh
python manage.py migrate
python manage.py seed_catalogue
python manage.py runserver
```

The development site is available at `http://127.0.0.1:8000/`. For local development, set `DJANGO_DEBUG=1` and use a unique local `DJANGO_SECRET_KEY`. The application uses SQLite unless `DB_ENGINE`, `DATABASE_URL`, or PostgreSQL `DB_*` settings are provided.

## OVHcloud VPS deployment

The VPS deployment uses Docker Compose. It keeps PostgreSQL and the Django service on a private Compose network, exposes only HTTP/HTTPS through Caddy, persists database and uploaded-file data, and includes systemd timers for order-deadline reminders every 15 minutes and daily application backups.

Follow [the OVHcloud VPS deployment and migration guide](docs/OVHCLOUD_VPS_DEPLOYMENT.md) for the VPS setup, firewall, DNS, environment variables, Render data migration, TLS, email and payment webhooks, backups, Search Console, and deployment updates.

Copy `.env.example` to `.env` on the server and replace all placeholders. `.env` is ignored by Git and Docker build context; never commit production credentials.

## Payments

Configure Stripe's webhook at `https://cipdhelpforum.com/payments/webhooks/stripe/` and Paystack's webhook at `https://cipdhelpforum.com/payments/webhooks/paystack/`. Subscribe the Stripe webhook to `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed` and `checkout.session.expired`. Payments are also confirmed on the learner's return page, so a late webhook never leaves an order unpaid. Run `python manage.py check --deploy` to catch a missing key or webhook secret. Stripe checkout supports GBP, EUR, and USD. Paystack checkout is configured for USD. Keep provider API keys and signing secrets in the server's `.env` file.

## SEO and discovery

The public site provides canonical URLs, page descriptions, Open Graph metadata, JSON-LD structured data, a crawlable `robots.txt`, a sitemap at `https://cipdhelpforum.com/sitemap.xml`, and a plain-text guide for AI answer engines at `https://cipdhelpforum.com/llms.txt` (pricing and links are generated live). Every public page carries a typed WebPage, BreadcrumbList and Open Graph preview; pages that do not set their own preview tags receive them from `config.seo.SocialMetaFallbackMiddleware`. The FAQ page always publishes FAQPage markup: admin-published FAQs replace the built-in answers on ordering, payment and refunds. Private account, dashboard, order, payment, and admin pages are marked noindex. The deployment guide includes post-launch Search Console steps. Search rankings depend on Google's systems and cannot be guaranteed by deployment settings alone.
