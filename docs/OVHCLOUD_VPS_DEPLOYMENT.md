# Deploy CIPD Help Forum on an OVHcloud VPS

This guide moves the Django application, PostgreSQL database, and uploaded files to one OVHcloud VPS-1 while keeping `cipdhelpforum.com` as the public domain. The deployment is managed by Docker Compose: Django and PostgreSQL stay on a private Docker network, Caddy serves the public site and obtains HTTPS certificates, and named volumes persist database and upload data.

OVHcloud's current worldwide VPS page lists VPS-1 as 2 vCores, 4 GB RAM, 40 GB NVMe storage, and a daily backup. Check the configuration shown for your region and order before purchase because product models and availability change. The 40 GB disk holds Ubuntu, Docker images, PostgreSQL, and uploads, so check free space regularly and move up a tier if file storage or traffic outgrows it. [OVHcloud VPS plans](https://www.ovhcloud.com/en/vps/)

## 1. Order and prepare the VPS

1. In OVHcloud, order **VPS-1** and install **Ubuntu 24.04 LTS**. Choose a datacentre near your main customers. Add an SSH public key during setup if the order flow offers it. The login name is supplied in the OVHcloud delivery email; the first account is not necessarily `root`. [OVHcloud: get started with a VPS](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/virtual-private-servers/starting-with-a-vps)
2. Record the VPS IPv4 address (and IPv6 address only if you plan to use IPv6). Connect from your computer using the username from the delivery email:

   ```sh
   ssh <ovh-username>@<vps-ipv4>
   ```

3. Update Ubuntu and allow SSH, HTTP, HTTPS, and optional HTTP/3 in the host firewall. If your SSH connection uses a nonstandard port, allow that port instead of `OpenSSH` before enabling the firewall.

   ```sh
   sudo apt update && sudo apt full-upgrade -y
   sudo apt install -y ca-certificates curl git ufw
   sudo ufw default deny incoming
   sudo ufw default allow outgoing
   sudo ufw allow OpenSSH
   sudo ufw allow 80/tcp
   sudo ufw allow 443/tcp
   sudo ufw allow 443/udp
   sudo ufw enable
   sudo ufw status verbose
   ```

   Keep PostgreSQL port `5432` and Django port `8000` closed to the public. Docker-published ports can bypass some UFW rules; this Compose setup publishes only Caddy's web ports. If you also enable the OVHcloud network firewall, allow inbound SSH, TCP 80/443, and UDP 443 only. Docker's installation guide documents the interaction with UFW. [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
4. Keep SSH key access working before disabling password login or changing SSH settings. OVHcloud recommends key-based SSH access and regular OS updates. [OVHcloud: secure a VPS](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/virtual-private-servers/secure-your-vps)

## 2. Install Docker Engine and Compose

Run the following commands on the VPS. They install Docker from Docker's Ubuntu apt repository and install the Compose plugin.

```sh
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF

sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker run hello-world
docker compose version
```

These are Docker's repository installation steps; the convenience installer is intended for testing and development rather than production. [Docker: install Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

## 3. Put the application on the VPS

Use the Git clone URL for this repository. For a private GitHub repository, first configure a read-only deploy key on the VPS or use your existing secure Git access method.

```sh
sudo mkdir -p /opt/cipdhelpforum
sudo chown "$USER":"$USER" /opt/cipdhelpforum
git clone <your-repository-clone-url> /opt/cipdhelpforum
cd /opt/cipdhelpforum
cp .env.example .env
chmod 600 .env
```

Keep the project at `/opt/cipdhelpforum`; the included systemd units use that path. The `.env` file is excluded from Git and Docker build context.

## 4. Set production environment variables

Generate two different strong secrets on the VPS:

```sh
openssl rand -hex 32
openssl rand -hex 32
```

Edit `.env` with `nano .env`. Replace both generated-value placeholders and all service-specific placeholders. The first generated value is `DJANGO_SECRET_KEY`; the second is `DB_PASSWORD`. Do not reuse passwords or commit `.env`.

| Variable(s) | What to set |
| --- | --- |
| `DJANGO_SECRET_KEY` | A unique random 64-character hex value. Django uses it for signing sessions, password-reset tokens, and other security features. |
| `DJANGO_DEBUG` | `0` in production. |
| `PUBLIC_SITE_URL` | `https://cipdhelpforum.com`; this determines canonical links and sitemap URLs. |
| `DJANGO_ALLOWED_HOSTS` | Include `cipdhelpforum.com` and `www.cipdhelpforum.com`. The example also includes localhost for container health checks. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `https://cipdhelpforum.com,https://www.cipdhelpforum.com`. |
| `DJANGO_TIME_ZONE` | `Europe/London` for the current application behaviour. |
| `DJANGO_SECURE_SSL_REDIRECT` | `1`; Caddy terminates HTTPS and the proxy setting below lets Django recognize it. |
| `DJANGO_TRUST_PROXY_SSL` | `1` behind the included Caddy proxy. |
| `DJANGO_HSTS_SECONDS` | `31536000`. `DJANGO_HSTS_INCLUDE_SUBDOMAINS=0` and `DJANGO_HSTS_PRELOAD=0` avoid imposing HTTPS on every possible subdomain or browser preload list. Change these only after confirming all subdomains support HTTPS. |
| `DJANGO_MEDIA_ROOT` | Keep `/app/media`; it is mounted to the persistent `media_data` volume. |
| `DJANGO_CACHE_BACKEND`, `DJANGO_CACHE_LOCATION` | The defaults use a per-process local-memory cache. This works for a single VPS; cache entries are not shared between Gunicorn workers. |
| `TRUST_X_FORWARDED_FOR` | `1`; only the Caddy proxy is published, so Django can use its forwarded client IP for throttling. |
| `WEB_CONCURRENCY`, `GUNICORN_TIMEOUT` | Start with `2` workers and `120` seconds on VPS-1. Adjust after reviewing RAM, CPU, and response-time metrics. |
| `DB_ENGINE`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `DB_CONN_MAX_AGE` | Keep `django.db.backends.postgresql`, `cipd_help_forum`, `cipd_help_forum`, your generated DB password, `db`, `5432`, and `60` respectively, unless you intentionally change the Compose database name/user. PostgreSQL is not published to the Internet. |
| `DATABASE_URL` | Leave empty when using the `DB_*` values above. It is an optional PostgreSQL URL override; do not populate both configurations inconsistently. |
| `EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL` | Configure an SMTP provider. The example uses Resend SMTP on port 587; verify your sender domain and use its API key for `EMAIL_HOST_PASSWORD`. Do not run a public mail server on the VPS. |
| `DEFAULT_FROM_EMAIL`, `SERVER_EMAIL`, `ADMIN_EMAIL` | Set a verified sender address and the address that receives site notifications. |
| `ADMIN_INITIAL_PASSWORD` | Leave blank except while creating the first administrator, then remove it from `.env` immediately. |
| `EMAIL_VERIFICATION_TTL_HOURS`, `EMAIL_CHANGE_CODE_TTL_MINUTES`, `EMAIL_CHANGE_CODE_MAX_ATTEMPTS`, `PHONE_CHANGE_CODE_TTL_MINUTES`, `PHONE_CHANGE_CODE_MAX_ATTEMPTS`, `WRITER_TWO_FACTOR_CODE_TTL_MINUTES`, `WRITER_TWO_FACTOR_CODE_MAX_ATTEMPTS`, `USER_PRESENCE_TIMEOUT_SECONDS`, `USER_PRESENCE_UPDATE_INTERVAL_SECONDS` | Keep the sample defaults unless you have a product reason to change verification, presence, or retry behaviour. |
| `JWT_ACCESS_MINUTES`, `JWT_REFRESH_DAYS` | Keep `15` minutes and `7` days unless the API authentication policy is deliberately changed. |
| `MAX_UPLOAD_SIZE`, `FILE_UPLOAD_MAX_MEMORY_SIZE`, `DATA_UPLOAD_MAX_MEMORY_SIZE` | Byte limits for published and order uploads/request parsing; the example defaults are 25 MB, 10 MB, and 12 MB. |
| `PUBLIC_DOCUMENT_PREVIEW_MAX_PAGES`, `PUBLIC_DOCUMENT_PREVIEW_MAX_CHARACTERS`, `PUBLIC_DOCUMENT_PREVIEW_MAX_WIDTH`, `PUBLIC_DOCUMENT_PREVIEW_CACHE_SECONDS` | Limits and cache duration for public PDF/DOCX previews. |
| `PUBLIC_ORDER_UPLOAD_MAX_FILES`, `PUBLIC_ORDER_UPLOAD_MAX_TOTAL_SIZE`, `PUBLIC_ORDER_UPLOAD_TTL_HOURS` | Public quote-form upload count, combined bytes, and temporary-upload expiry. Defaults are 20 files, 100 MB, and 72 hours. |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Stripe API secret and the endpoint-specific webhook signing secret. |
| `PAYSTACK_SECRET_KEY`, `PAYSTACK_API_BASE_URL`, `PAYSTACK_API_TIMEOUT_SECONDS` | Paystack API secret and API settings; the example base URL and timeout are the application defaults. |
| `BACKUP_DIR` | Optional override for `deploy/backup.sh`; defaults to `/var/backups/cipdhelpforum` on the VPS. |
| `BACKUP_MEDIA` | Set to `1` only for the weekly media-backup systemd service. The daily service leaves it unset and saves database dumps only. |

The complete sample is in [.env.example](../.env.example). It contains placeholders only, not credentials. The Compose file supplies `DB_HOST=db`, the PostgreSQL engine, proxy trust, and media path to the app container. Docker also sets `PYTHONDONTWRITEBYTECODE`, `PYTHONUNBUFFERED`, and `PIP_NO_CACHE_DIR` internally; they do not need values in `.env`.

## 5. Copy the current site data before changing DNS

Do this before cancelling the Render web service, database, or persistent media disk. Take a final database and media copy during a brief quiet period so new orders, payments, reviews, or uploads are not split between the old and new servers. Keep the Render service and its disk available until the new site is confirmed.

### PostgreSQL

The current Render blueprint uses PostgreSQL 18, and this deployment uses the PostgreSQL 18 Docker image so a version-18 dump can be restored with the matching `pg_restore` client. From a trusted computer with PostgreSQL 18 client tools, use the external PostgreSQL connection details shown in Render. Do not put the database URL in shell history, Git, a ticket, or chat.

PowerShell example after setting `$env:RENDER_DATABASE_URL` from a secure prompt or password manager:

```powershell
pg_dump --version
pg_dump --format=custom --no-owner --no-acl --dbname="$env:RENDER_DATABASE_URL" --file=cipdhelpforum.dump
scp .\cipdhelpforum.dump <ovh-username>@<vps-ipv4>:/opt/cipdhelpforum/cipdhelpforum.dump
```

If Render only provides an internal database address, use its external connection address or run the dump from a machine that can reach that database. Do not expose the PostgreSQL port on the new VPS.

On the VPS, start only PostgreSQL, then restore into its empty database:

```sh
cd /opt/cipdhelpforum
docker compose up -d db
docker compose ps
docker compose exec -T db sh -ec 'pg_restore --exit-on-error --clean --if-exists --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < ./cipdhelpforum.dump
```

### Uploaded files

The Render database does not contain the uploaded files themselves; they are on the Render persistent disk. Archive `/app/media` while the old service is available, then transfer that archive over an encrypted channel or through a private, temporary object-storage bucket. Do not make the archive public: it may contain customer or order files. Remove temporary transfer credentials and delete the temporary object after confirming the copy.

In the old service's shell, create the archive with:

```sh
tar -C /app/media -czf /tmp/media.tar.gz .
```

Then use a private transfer location you control to move `/tmp/media.tar.gz` to the VPS. A short-lived private object-storage bucket is one option if the two servers cannot connect directly; the upload/download command depends on that storage provider. Verify the archive size and contents before deleting the temporary copy.

After securely placing `media.tar.gz` in `/opt/cipdhelpforum`, extract it into the new persistent volume before the normal web service starts:

```sh
cd /opt/cipdhelpforum
docker compose build web
docker compose run --rm --no-deps web tar -C /app/media -xzf - < ./media.tar.gz
```

If there are no existing customer records or uploaded files to retain, skip the corresponding import. Keep the original Render database and media until you have checked user accounts, orders, invoices, portfolio/blog documents, and payment records on the new VPS.

The account passwords and payment/order rows are in the database and are retained by the dump. Because you will generate a new `DJANGO_SECRET_KEY`, existing browser sessions and outstanding password-reset links will expire and users may need to sign in again.

## 6. Point the domain at the VPS

At the DNS provider authoritative for `cipdhelpforum.com`, change the existing web records to:

| Type | Name/Host | Value |
| --- | --- | --- |
| A | `@` | The VPS IPv4 address |
| A | `www` | The same VPS IPv4 address |
| AAAA | `@` and `www` | Add only if the VPS has working IPv6 and the firewall and Docker host are configured for it; otherwise remove old AAAA records that point elsewhere. |

Keep existing MX, SPF, DKIM, DMARC, Google Search Console verification TXT, and other email records unchanged. If the site uses Cloudflare proxying, set SSL/TLS mode to **Full (strict)**; alternatively leave the A records DNS-only while Caddy obtains its certificates. OVHcloud documents A/AAAA and other DNS record types in its [DNS records guide](https://docs.ovhcloud.com/en/guides/web-cloud/domains/dns-zone-records).

With a DNS-only record, the included Caddy setup sees visitor IPs directly. If you keep Cloudflare's proxy enabled, Caddy will treat Cloudflare as the connecting IP unless its current proxy ranges are configured as trusted; configure trusted proxy ranges and strict forwarded-IP parsing before depending on per-client rate limits. Do not trust arbitrary `X-Forwarded-For` values. [Caddy reverse proxy header behavior](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

## 7. Start the full application

After restoring the database and files and updating DNS, start the stack:

```sh
cd /opt/cipdhelpforum
docker compose up -d --build
docker compose ps
docker compose logs -f web caddy
```

The first web startup applies migrations, seeds the catalogue, collects fingerprinted static files, and starts Gunicorn. Caddy listens on ports 80/443, redirects `www` to the canonical non-`www` domain, and automatically requests and renews HTTPS certificates. Only Caddy publishes ports; PostgreSQL and Django remain private. Docker Compose waits for PostgreSQL and Django health checks before starting dependent services. [Caddy Automatic HTTPS](https://caddyserver.com/docs/automatic-https) · [Docker Compose startup order](https://docs.docker.com/compose/how-tos/startup-order)

Check the public site and application health endpoint:

```sh
curl -I https://cipdhelpforum.com/
curl -i https://cipdhelpforum.com/healthz/
curl -i https://cipdhelpforum.com/robots.txt
curl -I https://cipdhelpforum.com/sitemap.xml
```

The health endpoint should return `200`, and `robots.txt` should name `https://cipdhelpforum.com/sitemap.xml`. Log in to `/django-admin/` and verify a client account, existing order, uploaded order file, portfolio/blog document, email delivery, and payment status before closing Render.

### Create the first administrator

Set `ADMIN_EMAIL` and a temporary strong `ADMIN_INITIAL_PASSWORD` in `.env`, then run:

```sh
docker compose run --rm --no-deps web python manage.py bootstrap_admin
```

Clear `ADMIN_INITIAL_PASSWORD` from `.env` after the command succeeds. Keep the admin email configured if the application uses it for notifications.

## 8. Enable the scheduled order reminders and backups

The old Render setup included an hourly `send_order_deadline_warnings` job. Install the supplied systemd units so that behaviour continues and the app-aware backup runs daily:

```sh
cd /opt/cipdhelpforum
sudo install -d -m 700 -o root -g root /var/backups/cipdhelpforum
sudo cp deploy/systemd/cipd-help-forum-deadline-warnings.service /etc/systemd/system/
sudo cp deploy/systemd/cipd-help-forum-deadline-warnings.timer /etc/systemd/system/
sudo cp deploy/systemd/cipd-help-forum-backup.service /etc/systemd/system/
sudo cp deploy/systemd/cipd-help-forum-backup.timer /etc/systemd/system/
sudo cp deploy/systemd/cipd-help-forum-media-backup.service /etc/systemd/system/
sudo cp deploy/systemd/cipd-help-forum-media-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cipd-help-forum-deadline-warnings.timer
sudo systemctl enable --now cipd-help-forum-backup.timer
sudo systemctl enable --now cipd-help-forum-media-backup.timer
sudo systemctl list-timers --all | grep cipd-help-forum
```

The app-aware jobs store compressed PostgreSQL dumps daily (14 days retained) and one weekly uploaded-files archive under `/var/backups/cipdhelpforum`. A new weekly media archive replaces the previous one after it is written. Check free disk space before the first archive; a weekly archive temporarily requires space for the previous archive and the new one. Also copy backups to encrypted off-server storage and retain a protected copy of `.env`; local backups alone do not protect against VPS loss. OVHcloud provides its own VPS backup and restore option, but that is a machine-level safety net and does not replace independent database/media backups. Check whether automated backup is included for the selected region and whether it excludes any additional disk. [OVHcloud: VPS automated backups](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/virtual-private-servers/using-automated-backups-on-a-vps)

Never run `docker compose down -v` on this server: `-v` removes the named PostgreSQL, media, static, and Caddy certificate volumes.

## 9. Configure email and payment callbacks

1. Verify `cipdhelpforum.com` with the SMTP/email provider and publish the provider's required SPF/DKIM/DMARC DNS records. Keep using SMTP on port 587 or the provider's documented TLS port; do not try to send customer mail directly from the VPS IP.
2. In Stripe, confirm the webhook endpoint is `https://cipdhelpforum.com/payments/webhooks/stripe/` and store its endpoint signing secret in `STRIPE_WEBHOOK_SECRET`. In Paystack, confirm `https://cipdhelpforum.com/payments/webhooks/paystack/` and store its API secret in `PAYSTACK_SECRET_KEY`. The URLs stay the same because the public domain is unchanged, but verify delivery from each provider after DNS cutover.
3. Use payment test mode first. Confirm checkout, successful webhook fulfilment, and failed/cancelled payment behaviour before relying on live charges.

After `.env` changes, recreate the app so it receives the new values:

```sh
docker compose up -d --force-recreate web
docker compose logs --tail=100 web
```

## 10. Submit and monitor SEO in Google Search Console

The app's public SEO files and metadata are served from the canonical domain: page-level canonical URLs, descriptions, Open Graph tags, Organization/WebSite and relevant page JSON-LD, a crawlable `robots.txt`, and a sitemap that excludes private routes and unpublished content. The FAQ page now exposes FAQ JSON-LD from the same published questions and answers visible to visitors. Login, dashboard, payment, order, and administration routes carry noindex response headers.

1. Open [Google Search Console](https://search.google.com/search-console/). Keep using the existing **Domain** property for `cipdhelpforum.com`; the hosting provider changed, but the domain and canonical URL did not. If you have not verified the property, add its DNS TXT verification record and keep it in DNS.
2. In **Sitemaps**, submit `https://cipdhelpforum.com/sitemap.xml` and check the reported fetch status.
3. Use **URL Inspection** for the homepage, key course support pages, the portfolio/blog indexes, and newly published public items. Request indexing for the important pages after confirming they load with status `200`, render their actual text, and have the expected canonical URL.
4. Review **Page indexing**, **Core Web Vitals**, and sitemap reports over the following weeks. Fix specific crawl, noindex, canonical, mobile, or performance findings rather than submitting repeated indexing requests.
5. For structured-data diagnostics, you can check public URLs in Google's [Rich Results Test](https://search.google.com/test/rich-results). Structured data must match visible page content, and valid markup does not guarantee a search enhancement.

Technical SEO, structured data, and Search Console submission improve crawlability and machine understanding; they do not guarantee ranking position. Sustainable SEO/AEO/GEO also depends on accurate, original answers, useful current course-specific content, accessible pages, fast media, reputable external references, and real reviews. Add geographic service-area details, a business address, or social profiles only when they are accurate and publicly supported; no physical business address was supplied for this deployment, so none has been invented. Google's own guide says a sitemap can help discovery but does not guarantee indexing. [Google Search Console guide](https://developers.google.com/search/docs/monitor-debug/search-console-start/) · [Google sitemap guidance](https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap)

## 11. Routine updates and monitoring

Deploy a code update from the VPS:

```sh
cd /opt/cipdhelpforum
git pull --ff-only
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 web caddy
```

Before a database major-version change or a risky application migration, take and verify an independent backup. The Compose database is pinned to PostgreSQL major version 18; do not change the image major tag without planning and testing a PostgreSQL upgrade. Never remove persistent volumes during an update.

Check available disk and container usage regularly:

```sh
df -h
docker system df
docker compose ps
```

Keep Ubuntu and Docker patched, check Caddy and web logs, test restores from off-server backups, monitor storage for uploaded documents, and review the OVHcloud console's backup status. Retain the Render services until the new deployment has passed these checks and the migration is complete. Then cancel the old web service, database, and media disk so they no longer incur charges.
