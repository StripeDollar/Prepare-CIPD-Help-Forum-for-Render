# Deploy CIPD Help Forum on an OVHcloud VPS with Ubuntu 26.04

This guide deploys the Django application afresh on one OVHcloud VPS-1 while keeping `cipdhelpforum.com` as the public domain. Docker Compose runs Django and a new PostgreSQL database on a private network; Caddy serves the public site and obtains HTTPS certificates. The new database and media volume start empty. No Render data or uploaded files are imported.

The domain is registered at Cloudflare. Keep the registration and DNS zone there; OVHcloud is only the server provider. The app's canonical URL and Caddy host are already configured for `cipdhelpforum.com`.

## How to use this runbook

- Each step has a **Where** note for the screen or shell to use. PowerShell examples run on your Windows computer. Shell examples under VPS steps run in the VPS SSH session. Dashboard actions are done in the named provider's website.
- Follow the steps in order. The key cutover order is: initialize the empty database and administrator on OVH without Caddy, point Cloudflare's website records to the VPS, start Caddy to obtain HTTPS, then publish IPv6 DNS only if the optional IPv6 checks pass.
- The VPS details below are the values supplied for your order. Placeholders remain only for private information such as your Git clone URL, passwords, API keys, and test email address. Never paste secrets or private files into chat or Git.
- No Render database or media is imported. Keep the old Render site only until the clean VPS deployment has been verified; after cutover, the two databases will be separate.

### Your VPS details

| Item | Value |
| --- | --- |
| OVHcloud VPS name | `vps-6ca80084.vps.ovh.ca` |
| Operating system | Ubuntu 26.04 LTS |
| Operating system login | `ubuntu` |
| IPv4 address | `139.99.47.177` |
| Assigned IPv6 address | `2402:1f00:8000:800::58c7` |

Use the IPv4 address for the initial SSH connection and website DNS setup. The IPv6 address is assigned, but verify that Ubuntu has configured it and that inbound IPv6 web traffic reaches Caddy before publishing an AAAA record. OVHcloud notes IPv6 may need network configuration depending on the VPS image; the assigned gateway and prefix are shown in the OVHcloud Control Panel and must not be guessed. [OVHcloud IPv6 setup](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/virtual-private-servers/configure-ipv6)

Check the exact CPU, memory, disk, and backup options for this VPS in the OVHcloud Control Panel because available configurations vary. Ubuntu, Docker images, PostgreSQL, backups, and published uploads all use the VPS disk, so monitor free space and expand the plan if storage or traffic outgrows it. [OVHcloud VPS plans](https://www.ovhcloud.com/en/vps/)

## 1. Confirm access to your ordered VPS

**Where:** In the OVHcloud Control Panel, open **Bare Metal Cloud → VPS → `vps-6ca80084.vps.ovh.ca`**. On your Windows computer, open PowerShell or Windows Terminal.

**Why:** Your VPS-1 order is complete. The VPS is self-managed, so you will install and maintain the application stack yourself. The values below are the access details you supplied; use the control panel if you need to confirm status, networking, rescue mode, or console access.

Before connecting, open the password-generation link in the OVHcloud delivery email or authenticated OVHcloud account and set the initial Ubuntu password. The link is time-limited and grants access to set that password, so treat it like a credential: use it privately and do not copy it into this guide, a terminal command, or a chat. If it may have been exposed, request/generate a fresh link through OVHcloud before using it. At first SSH login, set a new, unique password and store it in a password manager.

Connect using the supplied Ubuntu username and IPv4 address:

```powershell
ssh ubuntu@139.99.47.177
```

On the first connection, accept the SSH host key only if this is your first connection to this new VPS. Enter the password you set through OVHcloud; OVHcloud may require you to change it at first login. Don’t put it in a command or share it. If SSH fails, check the VPS status and access details in OVHcloud, or use its KVM console for recovery. [OVHcloud's first-connection instructions](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/virtual-private-servers/starting-with-a-vps) explain the temporary password and forced first-login change.

Once connected, verify the image and network addresses:

```sh
cat /etc/os-release
ip -4 address
ip -6 address show scope global
ip -6 route show default
```

Confirm `PRETTY_NAME` reports Ubuntu 26.04. OVHcloud says recent Linux images may have IPv6 configured already, so check the address and route before changing network files. If IPv6 is missing, use OVHcloud's IPv6 guide and the exact prefix/gateway shown in the control panel. Do not invent a gateway or edit cloud-init/network configuration based only on the address.

Update Ubuntu and allow SSH, HTTP, HTTPS, and optional HTTP/3 in the host firewall. If your SSH connection uses a nonstandard port, allow that port instead of `OpenSSH` before enabling the firewall.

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

Keep PostgreSQL port `5432` and Django port `8000` closed to the public. Docker-published ports can bypass some UFW rules; this Compose setup publishes only Caddy's web ports. If you also enable the OVHcloud network firewall, allow inbound SSH, TCP 80/443, and UDP 443 only. Docker documents the interaction with UFW in its [Ubuntu installation guide](https://docs.docker.com/engine/install/ubuntu/).

**Check before continuing:** Confirm `sudo` works and that IPv4 address `139.99.47.177` is assigned. Keep this SSH session open while enabling UFW; open a second PowerShell window and verify you can establish a second SSH connection before closing the first. This avoids locking yourself out due to a firewall mistake. [OVHcloud's VPS guide](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/virtual-private-servers/starting-with-a-vps) confirms Ubuntu VPS connections use the `ubuntu` account.

## 2. Install Docker Engine and Compose

**Where:** In the VPS SSH session. The commands add Docker's official apt repository and install the Compose plugin used by this project's `docker-compose.yml`.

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

These are Docker's signed apt-repository installation steps; the codename is read from `/etc/os-release`, so do not replace it with the codename for Ubuntu 24.04. Docker's current Ubuntu guide lists Ubuntu 26.04 LTS as supported. The convenience installer is intended for testing and development rather than production. [Docker: install Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

**Why:** The website stack and supplied backup jobs are packaged for Docker Compose. Installing Docker from its signed repository makes the server use the project's Compose configuration consistently.

The remaining commands in this guide use `docker` without `sudo`. To do that, add your Ubuntu login user to the Docker group, then disconnect and reconnect over SSH so the new group takes effect:

```sh
sudo usermod -aG docker "$USER"
```

Docker group access is effectively administrator access to the server; only add a trusted account. After reconnecting, run `docker run hello-world` and `docker compose version` again. If you prefer not to add the user to this group, run Docker commands with `sudo` throughout the guide.

## 3. Put the application on the VPS

**Where:** In the VPS SSH session. The repository lives at `/opt/cipdhelpforum` because the supplied systemd services and timers use that fixed path.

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

**Why:** Cloning the same source on the VPS lets you build the release there, and the fixed path is required by the provided backup and reminder service units.

If the GitHub repository is private, use a read-only deploy key or another approved Git access method. Do not copy your personal GitHub private key to the VPS. After cloning, run `git status --short --branch` and confirm the expected branch and a clean working tree before creating production configuration.

## 4. Set production environment variables

**Where:** On the VPS, in `/opt/cipdhelpforum/.env`. Use `nano .env` in the SSH session. This file supplies the web and database containers with production configuration; it must remain on the VPS and must not be committed.

**Why:** Django, PostgreSQL, email, and payment integrations need production-specific settings. Keeping these secrets in the untracked `.env` file avoids baking them into the image or source repository.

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
| `EMAIL_BACKEND` | Keep `django.core.mail.backends.smtp.EmailBackend` to use Django's SMTP backend with Resend. |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL` | Resend SMTP settings: `smtp.resend.com`, `587`, `resend`, your Resend API key, `1`, and `0`, respectively. Port 587 uses STARTTLS. Use the API key only as `EMAIL_HOST_PASSWORD`; keep it secret. |
| `DEFAULT_FROM_EMAIL`, `SERVER_EMAIL`, `ADMIN_EMAIL` | Use a sender address on the domain verified in Resend, such as `CIPD Help Forum <no-reply@cipdhelpforum.com>`. Set `ADMIN_EMAIL` to the address that receives site notifications. |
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

Set `DJANGO_TIME_ZONE=Europe/London` to preserve the application's current time behaviour. Keep `DJANGO_DEBUG=0`. The sample values for security-code lifetimes, JWT lifetimes, upload sizes, and document preview limits can stay as supplied unless you intentionally want different product limits. Set verified SMTP credentials before relying on account verification or notifications. Payment provider keys can be added after HTTPS is working, but checkout must not be enabled for customers until keys and webhooks have been tested.

Before starting the stack, check for remaining sample placeholders without printing the `.env` file or secrets, then validate the Compose configuration from `/opt/cipdhelpforum`:

```sh
if grep -Eq 'replace-|your-admin-email@example\.com' .env; then
  echo "Replace the remaining sample values in .env before continuing."
  exit 1
else
  echo ".env placeholder check passed."
fi
docker compose config --quiet
```

The quiet option checks Compose configuration without displaying interpolated secrets. The web startup script also refuses a placeholder Django key or `DEBUG` enabled. It is okay for optional payment keys to remain empty until you configure and test the payment providers.

## 5. Initialize a fresh VPS database and administrator

**Where:** On the VPS over SSH, in /opt/cipdhelpforum, after creating the production environment file and installing Docker.

**Why:** This is a clean deployment. On the newly provisioned VPS, the first Compose database volume starts empty; Django migrations create the schema and the startup script seeds the course catalogue. No Render database, user accounts, orders, invoices, reviews, blog or portfolio records, or uploaded files are copied.

Start PostgreSQL and Django without Caddy so the application can initialize privately before DNS points at the server:

    cd /opt/cipdhelpforum
    docker compose up -d --build db web
    docker compose ps
    docker compose logs --tail=100 db web

Wait for both db and web to show as healthy. Django startup applies migrations, seeds the catalogue, collects static files, and starts Gunicorn. If either service is unhealthy, inspect the logs and correct the configuration before continuing. These services have no public host ports at this stage.

### Create the first administrator

Open `/opt/cipdhelpforum/.env` with `nano`. Set `ADMIN_EMAIL` to the administrator's address and set a temporary, unique, strong `ADMIN_INITIAL_PASSWORD`. Do not share or commit this password. Run the one-time bootstrap command:

    cd /opt/cipdhelpforum
    docker compose run --rm --no-deps web python manage.py bootstrap_admin

After it succeeds, clear ADMIN_INITIAL_PASSWORD from the environment file and recreate the web container so the temporary password is no longer in its environment:

    docker compose up -d --force-recreate web
    docker compose logs --tail=100 web

Keep ADMIN_EMAIL set if the app uses it for notifications. The first administrator will be the first account in this fresh database; there will be no existing customer or staff accounts.

The new VPS will have no Render uploads or published portfolio/blog records. Add any documents and content you want on the VPS after deployment. Do not create or restore a database dump or media archive from Render. After the new site is live and verified, cancel the unused Render web service, database, and persistent disk if you no longer need them.

## 6. Point the Cloudflare domain at the VPS

**Where:** In the Cloudflare dashboard, under the `cipdhelpforum.com` site → **DNS** → **Records**. Use IPv4 `139.99.47.177` for the initial cutover. Your assigned IPv6 is `2402:1f00:8000:800::58c7`; add it only after the checks below pass.

**Why:** Cloudflare remains the registrar and authoritative DNS provider. Editing only the web records routes site traffic to OVH without transferring the domain or disrupting email and verification records. Cloudflare Registrar domains already use Cloudflare nameservers and must remain on them. [Cloudflare nameservers](https://developers.cloudflare.com/dns/nameservers/)

### Find the DNS records in Cloudflare

Sign in at [Cloudflare](https://dash.cloudflare.com/), choose the `cipdhelpforum.com` site, then open **DNS** → **Records**. This is where you point the domain at the new server. Cloudflare's DNS instructions use this page to add or edit records. [Cloudflare: Manage DNS records](https://developers.cloudflare.com/dns/manage-dns-records/how-to/create-dns-records/)

Before editing, save a screenshot or export/copy the current DNS records. Find the existing records for the root domain (`@`) and `www`. If you can change the TTL before the cutover, set the web-record TTL to a short value such as 300 seconds the day before. This can help updates spread sooner, though some DNS resolvers may keep cached answers longer.

### Change only the website records

In **DNS** → **Records**, edit or add these website records for the initial IPv4 cutover:

| Type | Name | Content | Proxy status during cutover |
| --- | --- | --- | --- |
| A | `@` | `139.99.47.177` | DNS only (grey cloud) |
| A | `www` | `139.99.47.177`, or keep `www` as a CNAME to `@` | DNS only (grey cloud) |

Remove conflicting old A records. Do not create an AAAA record yet. Remove any old AAAA records for `@` and `www` that point to another host; a stale AAAA record can send IPv6-capable visitors to the wrong server even when the A record is correct. Keep `www` as a CNAME to the apex if it already uses one; do not create an A record and CNAME for `www` at the same time.

Leave existing MX, SPF, DKIM, DMARC, Google Search Console verification TXT, and other email or service records unchanged during the website cutover. Resend's own sending records are added separately in Step 9; if Resend supplies SPF at a hostname that already has SPF, follow its instructions to update/merge the existing policy rather than adding a duplicate. Do not use **Change nameservers** for this move. Cloudflare remains responsible for DNS; these website records route requests to OVHcloud.

### Add IPv6 only after it works end to end

OVHcloud assigned IPv6 `2402:1f00:8000:800::58c7`, but an assigned address is not proof that the VPS image, route, firewall, and Docker port publishing are ready to serve it. First check the VPS and firewall:

```sh
ip -6 address show scope global
ip -6 route show default
grep '^IPV6=' /etc/default/ufw
sudo ufw status verbose
```

The address should appear on the network interface, a default IPv6 route should exist, UFW should have IPv6 enabled (`IPV6=yes`), and inbound SSH/80/443 rules should be present for IPv6 too. If the address or route is missing, use the exact IPv6 prefix and gateway in the OVHcloud Control Panel and follow [OVHcloud's IPv6 configuration guide](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/virtual-private-servers/configure-ipv6). Do not guess the gateway. Check any OVHcloud network firewall rules as well. Do these server-side checks now, but leave AAAA records absent; complete the HTTPS test below after Step 7 has started Caddy and obtained its certificate over IPv4.

After Caddy has obtained the normal domain certificate over IPv4, test the VPS's IPv6 listener from Windows PowerShell without publishing DNS:

```powershell
curl.exe --resolve "cipdhelpforum.com:443:[2402:1f00:8000:800::58c7]" -I https://cipdhelpforum.com/
curl.exe --resolve "www.cipdhelpforum.com:443:[2402:1f00:8000:800::58c7]" -I https://www.cipdhelpforum.com/
```

Both requests should connect and return an HTTP response (the `www` request should redirect to the apex domain). If either fails or times out, leave AAAA records absent and keep troubleshooting IPv6. Once both requests work, add an **AAAA** record for `@` with `2402:1f00:8000:800::58c7`; if `www` is an A record, add the same AAAA for `www`. If `www` is a CNAME to `@`, the alias follows the apex, so do not add a second `www` record. Keep these records DNS only during initial deployment. Cloudflare uses AAAA records for IPv6 addresses; [Cloudflare's DNS record reference](https://developers.cloudflare.com/dns/manage-dns-records/reference/dns-record-types/) describes the record types.

### Keep Cloudflare proxying off at first

Leave both website records **DNS only** while Caddy obtains its Let's Encrypt certificate. DNS-only means Cloudflare answers DNS queries, and visitors connect directly to the OVH server. This is the simplest configuration for the included Caddy setup, but it exposes the VPS IP and does not put Cloudflare's web proxy, WAF, or DDoS filtering in front of the site. [Cloudflare proxy status](https://developers.cloudflare.com/dns/proxy-status/)

The orange-cloud **Proxied** setting is optional. The current Caddy configuration does not list Cloudflare's proxy IP ranges as trusted proxies, so enabling the orange cloud can make the app and logs see Cloudflare as the connecting client. Keep DNS-only unless you specifically want Cloudflare proxying and have configured trusted proxy ranges and forwarded-IP handling. Do not trust arbitrary `X-Forwarded-For` values. [Caddy reverse proxy headers](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

Treat DNS-only as the initial cutover setting. If you later want Cloudflare to proxy web traffic, first update and test proxy trust/IP handling in Caddy and Django, then enable the orange cloud. Do not assume proxying is configured just because the DNS toggle is available.

If you later enable the orange cloud, wait until Caddy has a valid certificate, then open Cloudflare **SSL/TLS** → **Overview** and set encryption mode to **Full (strict)**. That mode checks the origin certificate; do not use Flexible mode for this HTTPS deployment. [Cloudflare SSL/TLS modes](https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/)

### Confirm DNS before starting Caddy

From Windows PowerShell, ask Cloudflare's public resolver for both hostnames and confirm each A record returns `139.99.47.177`:

```powershell
Resolve-DnsName -Server 1.1.1.1 -Type A cipdhelpforum.com
Resolve-DnsName -Server 1.1.1.1 -Type A www.cipdhelpforum.com
```

If either answer still points to the old host, check the Cloudflare records again and allow more time for DNS caching to expire. Start Caddy only after the records point to the VPS and the server firewall allows inbound TCP ports 80 and 443. Caddy uses those public ports to serve the site and complete HTTPS certificate setup.

## 7. Start the full application

**Where:** On the VPS after Step 5's database/web preflight and Step 6's Cloudflare A records resolve to the VPS. The command below adds Caddy to the already-running backend and also safely ensures all services are up.

**Why:** Starting Caddy only after DNS points at the VPS allows its automatic HTTPS certificate challenge to reach the right server. The database and Django service were already checked before public traffic is routed here.

After the fresh database/web preflight and Cloudflare DNS update, start the full stack:

```sh
cd /opt/cipdhelpforum
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 web caddy
```

During Step 5's preflight, Django applied migrations, seeded the catalogue, collected static files, and started Gunicorn. Here, Caddy starts on ports 80/443, redirects `www` to the canonical non-`www` domain, and automatically requests and renews HTTPS certificates. Only Caddy publishes ports; PostgreSQL and Django remain private. Docker Compose waits for PostgreSQL and Django health checks before starting dependent services. [Caddy Automatic HTTPS](https://caddyserver.com/docs/automatic-https) · [Docker Compose startup order](https://docs.docker.com/compose/how-tos/startup-order)

If Caddy reports certificate errors, check that both Cloudflare A records resolve to this VPS, no stale AAAA records remain, and inbound TCP ports 80 and 443 are open in both firewalls. Use `docker compose logs --tail=100 caddy` to read the certificate error before retrying.

Check the public site and application health endpoint:

```sh
curl -I https://cipdhelpforum.com/
curl -i https://cipdhelpforum.com/healthz/
curl -i https://cipdhelpforum.com/robots.txt
curl -I https://cipdhelpforum.com/sitemap.xml
```

The health endpoint should return `200`, and `robots.txt` should name `https://cipdhelpforum.com/sitemap.xml`. Log in to `/django-admin/` with the new administrator and confirm the public pages load. The customer accounts, orders, uploaded order files, and published portfolio/blog content from Render will not be present. Test email delivery and payment callbacks before enabling live customer payments.

After the IPv4 site and certificate are working, return to Step 6's **Add IPv6 only after it works end to end** subsection. Run its forced-IPv6 HTTPS test from a device/network with IPv6 connectivity. Add Cloudflare AAAA records only if both hostname tests succeed; otherwise leave them absent. IPv4 remains a complete working deployment on its own.

Keep the old Render site available only until the fresh VPS site passes these checks. A health response confirms Django is answering; it does not prove email delivery or payment callbacks work. Then cancel the old Render web service, database, and media disk if you no longer need them.

## 8. Enable the scheduled order reminders and backups

**Where:** On the VPS over SSH, from `/opt/cipdhelpforum`. The supplied systemd units use that path and write local backup files under `/var/backups/cipdhelpforum`.

**Why:** Render's old hourly reminder job does not move with the application. The systemd timers preserve that scheduled task and create regular database/media backups on the new server.

The `send_order_deadline_warnings` job runs every 15 minutes. It reminds writers 24 hours and 1 hour before their deadline, tells writers and administrators when a writer deadline passes, and warns administrators when a client deadline is under 12 hours away and the work has not reached the client. Each notice is sent once per deadline, so running it often never repeats a reminder. Install the supplied systemd units so it runs, and so the app-aware backup runs daily:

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

**Updating from the hourly reminder timer:** servers set up before deadlines and countdowns were added run the reminder hourly. Copy the new timer file over the old one and reload, so the 1-hour reminder arrives on time:

```sh
cd /opt/cipdhelpforum
sudo cp deploy/systemd/cipd-help-forum-deadline-warnings.timer /etc/systemd/system/
sudo cp deploy/systemd/cipd-help-forum-deadline-warnings.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart cipd-help-forum-deadline-warnings.timer
sudo systemctl list-timers --all | grep deadline-warnings
```

The app-aware jobs store compressed PostgreSQL dumps daily (14 days retained) and one weekly uploaded-files archive under `/var/backups/cipdhelpforum`. A new weekly media archive replaces the previous one after it is written. Check free disk space before the first archive; a weekly archive temporarily requires space for the previous archive and the new one. Also copy backups to encrypted off-server storage and retain a protected copy of `.env`; local backups alone do not protect against VPS loss. OVHcloud provides its own VPS backup and restore option, but that is a machine-level safety net and does not replace independent database/media backups. Check whether automated backup is included for the selected region and whether it excludes any additional disk. [OVHcloud: VPS automated backups](https://docs.ovhcloud.com/en/guides/bare-metal-cloud/virtual-private-servers/using-automated-backups-on-a-vps)

After enabling the timers, run the database and media backup services once manually. Check that the expected archive files exist and have nonzero size before relying on the schedule. The weekly media job replaces the previous weekly archive, so copy completed archives off-server if longer retention is required.

```sh
sudo systemctl start cipd-help-forum-backup.service
sudo systemctl start cipd-help-forum-media-backup.service
sudo systemctl status --no-pager cipd-help-forum-backup.service cipd-help-forum-media-backup.service
sudo ls -lh /var/backups/cipdhelpforum
```

Expect a new `database-*.dump` and `media-*.tar.gz` file. If either service fails, inspect `sudo journalctl -u <service-name> --since today` and resolve it before relying on automated backups.

Never run `docker compose down -v` on this server: `-v` removes the named PostgreSQL, media, static, and Caddy certificate volumes.

## 9. Configure Resend email and payment callbacks

**Where:** Configure providers in their own dashboards; put their credentials in the VPS `.env`. After editing `.env`, recreate the web container so Django reads the new values.

**Why:** Account verification and notifications depend on SMTP, while Stripe and Paystack confirm payment by signed webhooks sent to public HTTPS endpoints. The credentials do not move with the database.

1. In the [Resend dashboard](https://resend.com/domains), add `cipdhelpforum.com` as a sending domain. Resend requires a verified domain before sending from your own domain. Open the domain's DNS setup in Resend and copy the exact records it provides (including DKIM and SPF, and any return-path records) into Cloudflare **DNS → Records**. Use the record names, values, and priorities shown by Resend; they are specific to your account and must not be guessed. Keep mail-related records DNS-only in Cloudflare. If an SPF record already exists at the same hostname, update or merge it as Resend instructs rather than creating a second SPF record. Leave the site's A records and other mail-provider records in place. Return to Resend and wait until the domain status shows verified. See Resend's [verified-domain guide](https://resend.com/docs/dashboard/domains/introduction).
2. In `/opt/cipdhelpforum/.env`, use the Resend SMTP settings already shown in `.env.example`: `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST=smtp.resend.com`, `EMAIL_PORT=587`, `EMAIL_HOST_USER=resend`, `EMAIL_HOST_PASSWORD=<Resend API key>`, `EMAIL_USE_TLS=1`, and `EMAIL_USE_SSL=0`. Create an API key in Resend and place it only in `EMAIL_HOST_PASSWORD`. Keep the sender addresses in `DEFAULT_FROM_EMAIL` and `SERVER_EMAIL` on the verified domain, for example `CIPD Help Forum <no-reply@cipdhelpforum.com>`. Resend documents these SMTP fields and STARTTLS behavior in [Send emails with SMTP](https://resend.com/docs/send-with-smtp).
3. After editing `.env`, recreate Django so it reads the credentials, then send a test message to an inbox you can check:

   ```sh
   docker compose up -d --force-recreate web
   docker compose exec web python manage.py sendtestemail <your-test-inbox>
   docker compose logs --tail=100 web
   ```

   Check delivery in the receiving mailbox and in the Resend dashboard's Emails view. If the message is rejected, check that the domain is verified, the sender address belongs to it, and the API key is valid.
4. In Stripe, confirm the webhook endpoint is `https://cipdhelpforum.com/payments/webhooks/stripe/` and store its endpoint signing secret in `STRIPE_WEBHOOK_SECRET`. Select the events `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed` and `checkout.session.expired`. In Paystack, confirm `https://cipdhelpforum.com/payments/webhooks/paystack/` and store its API secret in `PAYSTACK_SECRET_KEY`. The URLs stay the same because the public domain is unchanged, but verify delivery from each provider after DNS cutover.
5. Use payment test mode first. Confirm checkout, successful webhook fulfilment, and failed/cancelled payment behaviour before relying on live charges.

Do not manually mark an order paid to simulate provider success. Confirm the signed webhook is received and the app records the provider-verified result.

After payment-related `.env` changes, recreate the app so it receives the new values:

```sh
docker compose up -d --force-recreate web
docker compose logs --tail=100 web
```

## 10. Submit and monitor SEO in Google Search Console

**Where:** Open Search Console while signed in to the account that owns the site's Domain property. Hosting changed, but the domain did not, so keep the existing `cipdhelpforum.com` property.

**Why:** The current Search Console Domain property covers both `www` and apex hostnames over HTTP/HTTPS. Because the domain is unchanged, a hosting migration does not require a new Search Console property or a change-of-address request. [Google: add a Search Console property](https://support.google.com/webmasters/answer/34592?hl=en)

The app's public SEO files and metadata are served from the canonical domain: page-level canonical URLs, descriptions, Open Graph tags, Organization/WebSite and relevant page JSON-LD, a crawlable `robots.txt`, and a sitemap that excludes private routes and unpublished content. The FAQ page now exposes FAQ JSON-LD from the same published questions and answers visible to visitors. Login, dashboard, payment, order, and administration routes carry noindex response headers.

1. Open [Google Search Console](https://search.google.com/search-console/). Keep using the existing **Domain** property for `cipdhelpforum.com`; the hosting provider changed, but the domain and canonical URL did not. If adding a property, choose **Domain** and enter only `cipdhelpforum.com` (no `https://`, `www`, or path), then copy Google's TXT value. In Cloudflare, open `cipdhelpforum.com` → **DNS** → **Records** → **Add record**, choose **TXT**, enter `@` as the name, paste the exact verification value, save, then return to Search Console and click **Verify**. Leave the TXT record in Cloudflare after verification. Do not remove any existing verification TXT records. DNS may take time to propagate; if verification fails, confirm the TXT value is exact and retry after DNS has updated. [Google: verify site ownership](https://support.google.com/webmasters/answer/9008080?hl=en) · [Google: add a Search Console property](https://support.google.com/webmasters/answer/34592?hl=en)
2. In **Sitemaps**, submit `https://cipdhelpforum.com/sitemap.xml` and check the reported fetch status.
3. Use **URL Inspection** for the homepage, key course support pages, the portfolio/blog indexes, and newly published public items. Request indexing for the important pages after confirming they load with status `200`, render their actual text, and have the expected canonical URL.
4. Review **Page indexing**, **Core Web Vitals**, and sitemap reports over the following weeks. Fix specific crawl, noindex, canonical, mobile, or performance findings rather than submitting repeated indexing requests.
5. For structured-data diagnostics, you can check public URLs in Google's [Rich Results Test](https://search.google.com/test/rich-results). Structured data must match visible page content, and valid markup does not guarantee a search enhancement.

The app intentionally marks private account, dashboard, payment, order, and admin pages noindex. A `www` redirect to the canonical `cipdhelpforum.com` host is also expected. Focus URL Inspection on public pages you want indexed; investigate noindex or redirect reports when they affect one of those public canonical pages.

Technical SEO, structured data, and Search Console submission improve crawlability and machine understanding; they do not guarantee ranking position. Sustainable SEO/AEO/GEO also depends on accurate, original answers, useful current course-specific content, accessible pages, fast media, reputable external references, and real reviews. Add geographic service-area details, a business address, or social profiles only when they are accurate and publicly supported; no physical business address was supplied for this deployment, so none has been invented. Google's own guide says a sitemap can help discovery but does not guarantee indexing. [Google Search Console guide](https://developers.google.com/search/docs/monitor-debug/search-console-start/) · [Google sitemap guidance](https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap)

## 11. Routine updates and monitoring

**Where:** On the VPS in `/opt/cipdhelpforum`. Run the complete test suite in a local development environment before deploying code; do not point the test suite at the production database.

**Why:** Routine patching, logs, storage checks, and restore drills help keep this self-managed server secure and recoverable after Render is retired.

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

Keep Ubuntu and Docker patched, check Caddy and web logs, test restores from off-server backups, monitor storage for uploads, and review the OVHcloud console's backup status. The Render app and its database are not part of this fresh deployment; cancel them once the new VPS site is verified if you no longer need the old service.

If you point DNS back to Render as a rollback, visitors will see the old Render deployment and its old data; anything created on the fresh VPS will remain only on OVH. Back up and reconcile any new VPS orders or payments before switching traffic back.
