# Deploy CIPD Help Forum on an OVHcloud VPS

This guide moves the Django application, PostgreSQL database, and uploaded files to one OVHcloud VPS-1 while keeping `cipdhelpforum.com` as the public domain. The deployment is managed by Docker Compose: Django and PostgreSQL stay on a private Docker network, Caddy serves the public site and obtains HTTPS certificates, and named volumes persist database and upload data.

The domain is registered at Cloudflare. Keep the registration and DNS zone there; OVHcloud is only the server provider. The app's canonical URL and Caddy host are already configured for `cipdhelpforum.com`.

## How to use this runbook

- Each step has a **Where** note for the screen or shell to use. Commands marked `powershell` run in Windows PowerShell on your computer; commands marked `sh` run in the VPS SSH session unless the step says otherwise. Dashboard actions are done in the named provider's website.
- Follow the steps in order. The key cutover order is: copy the final database and media, start and check Django/PostgreSQL on OVH without Caddy, update Cloudflare DNS, then start Caddy to obtain HTTPS.
- Replace angle-bracket placeholders such as `<vps-ipv4>` with your actual values. Never paste passwords, API keys, database URLs, or private files into chat or Git.
- Keep the Render service, database, and media disk until the OVH site has been checked. A rollback after new orders are accepted also requires preserving and reconciling the new VPS data.

OVHcloud's current worldwide VPS page lists VPS-1 as 2 vCores, 4 GB RAM, 40 GB NVMe storage, and a daily backup. Check the configuration shown for your region and order before purchase because product models and availability change. The 40 GB disk holds Ubuntu, Docker images, PostgreSQL, and uploads, so check free space regularly and move up a tier if file storage or traffic outgrows it. [OVHcloud VPS plans](https://www.ovhcloud.com/en/vps/)

## 1. Order and prepare the VPS

**Where:** In the OVHcloud Control Panel, open **Bare Metal Cloud → VPS** and order VPS-1. Choose Ubuntu 24.04 LTS and select the datacentre closest to the main customers. Add an SSH public key during provisioning if that option is offered.

**Why:** OVH VPS is self-managed: you are responsible for installing software, securing the server, applying updates, and checking backups. The plan listing can vary by region and time; verify the actual disk and backup options before ordering. The 40 GB disk must hold the operating system, Docker images, database, and uploaded documents.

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

**Check before continuing:** From your computer, SSH using the login name from OVHcloud's delivery email. Confirm `sudo` works and record the IPv4 address. Do not continue if you cannot reconnect to the VPS after the first login or firewall setup.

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

These are Docker's repository installation steps; the convenience installer is intended for testing and development rather than production. [Docker: install Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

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

## 5. Copy the current site data before changing DNS

**Where:** The Render dashboard and service shell provide the source; a trusted computer with PostgreSQL client tools creates and transfers the database dump; the VPS receives and restores the dump and media archive.

**Why:** The database contains accounts, orders, payment records, invoices, reviews, and site content. Uploaded files live separately on the Render persistent disk. Both copies are needed for the new deployment to match the old one.

Do this before cancelling the Render web service, database, or persistent media disk. Take a final database and media copy during a brief quiet period so new orders, payments, reviews, or uploads are not split between the old and new servers. Keep the Render service and its disk available until the new site is confirmed.

For the final copy, schedule a short maintenance window, notify users, and prevent new orders, payments, uploads, and reviews before exporting. Finish or pause in-flight payment activity. This app does not include an automatic read-only maintenance switch, so it cannot enforce that freeze by itself. Arrange the pause before beginning the file archive, archive the media while the Render service is still running, then suspend the Render web service from its service page so it cannot accept more requests. Leave the database and persistent disk available. Export the final database after the web service is suspended. If you cannot reliably prevent writes during the media archive, add a temporary maintenance/read-only control or use a planned outage before cutover; otherwise, file and database copies may not match. Keep Render resources until the new site and data are verified.

**Order matters:** Complete the **Uploaded files** steps below first, while the Render web service is running. Then suspend the Render web service from its service page. Return to the **PostgreSQL** steps and take the final database export while the old website is stopped. Keep the Render database and disk; do not delete them during this migration.

### Uploaded files

The Render database does not contain the uploaded files themselves; they are on the Render persistent disk. In the Render web service, open **Shell**, confirm the media mount path used by the old service, and archive it while the old service is available. The old Render setup uses `/app/media`; use the actual configured mount path if it differs. The archive can contain customer or order files, so transfer it through Render's SFTP-based `scp` connection or another encrypted private channel. Do not publish it or put it in a public bucket. [Render: transfer files from a persistent disk](https://render.com/docs/disks#transferring-files)

In the old service's shell, create the archive with:

```sh
tar -C /app/media -czf /tmp/media.tar.gz .
```

Record the source archive's SHA-256 checksum and size in the Render shell:

```sh
sha256sum /tmp/media.tar.gz
ls -lh /tmp/media.tar.gz
```

In the Render service page, open **Connect** and copy the SSH connection username and host. From Windows PowerShell, download the archive over SFTP by replacing the placeholders with those displayed connection details. Compare the local checksum with the source, then copy it to the VPS using `scp`:

```powershell
scp -s <render-service-user>@ssh.<render-region>.render.com:/tmp/media.tar.gz .\media.tar.gz
Get-FileHash .\media.tar.gz -Algorithm SHA256
scp .\media.tar.gz <ovh-username>@<vps-ipv4>:/opt/cipdhelpforum/media.tar.gz
```

Compare the displayed SHA-256 values. Do not restore if they differ. Once on the VPS, run the following and compare this checksum too; `ls -lh` confirms the file size:

```sh
sha256sum /opt/cipdhelpforum/media.tar.gz
ls -lh /opt/cipdhelpforum/media.tar.gz
```

Keep the archive until migrated documents and customer uploads are verified.

After securely placing `media.tar.gz` in `/opt/cipdhelpforum`, extract it into the new persistent volume before the normal web service starts:

```sh
cd /opt/cipdhelpforum
docker compose build web
docker compose run --rm --no-deps web tar -C /app/media -xzf - < ./media.tar.gz
```

The command extracts the archive into the Compose `media_data` volume. The container entrypoint prepares the mounted directory and runs the extraction as the app user. Keep the archive until the public documents and order uploads have been checked on the new site; then remove the transfer copy from the VPS.

### PostgreSQL

This deployment uses the PostgreSQL 18 Docker image. In the Render dashboard, open the database and check its server version before exporting; do not assume the running database still has the version shown in an old blueprint. A PostgreSQL 18 `pg_dump` client can dump PostgreSQL 18 and older servers, but refuses to dump a newer major version. If the Render database is newer than 18, stop and plan a compatible restore before proceeding. Do not change the Compose database major version after its persistent volume has been initialized without planning a database upgrade. Use PostgreSQL 18 client tools from a trusted computer and the external connection details shown in Render. Do not put the database URL in shell history, Git, a ticket, or chat. [PostgreSQL 18 `pg_dump` documentation](https://www.postgresql.org/docs/18/app-pgdump.html)

In Render, select the PostgreSQL database and open its connection details. Copy the **External Database URL** only for this backup. In Windows PowerShell, enter it at the hidden prompt below; this keeps the URL out of command history. The value is held temporarily in this PowerShell session and passed to `psql`/`pg_dump` for the export.

Render's external database URL is the one to use from your computer; the internal URL is only for Render services on the same private network. If the connection is rejected, check the database's **Info → Networking** external IP allowlist. Temporarily add your computer's current public IPv4 address as a `/32`, preserving any existing entries, and remove the temporary rule after the dump. [Render: connect to Postgres](https://render.com/docs/postgresql-creating-connecting)

```powershell
$secureUrl = Read-Host "Render external PostgreSQL URL" -AsSecureString
$urlPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureUrl)
try {
    $env:RENDER_DATABASE_URL = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($urlPointer)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($urlPointer)
    $secureUrl.Dispose()
}
```

Check which server version the URL reaches, then export it. Confirm `pg_dump --version` reports 18.x before proceeding. The `try/finally` block clears the temporary environment variable even if a command fails:

```powershell
try {
    psql --dbname="$env:RENDER_DATABASE_URL" --command="SHOW server_version;"
    if ($LASTEXITCODE -ne 0) { throw "Could not query the Render database version." }

    pg_dump --version
    if ($LASTEXITCODE -ne 0) { throw "PostgreSQL client tools are missing." }

    pg_dump --format=custom --no-owner --no-acl --dbname="$env:RENDER_DATABASE_URL" --file=cipdhelpforum.dump
    if ($LASTEXITCODE -ne 0) { throw "Database export failed; do not use a partial dump." }

    scp .\cipdhelpforum.dump <ovh-username>@<vps-ipv4>:/opt/cipdhelpforum/cipdhelpforum.dump
    if ($LASTEXITCODE -ne 0) { throw "Database dump transfer failed." }
} finally {
    Remove-Item Env:RENDER_DATABASE_URL -ErrorAction SilentlyContinue
}
```

The `SHOW server_version` result is the database major version; if it is higher than 18, stop before import and plan a compatible target. If Render only provides an internal database address, use its external connection address or run the dump from a machine that can reach that database. Do not expose the PostgreSQL port on the new VPS. If the export or transfer fails, repeat it before proceeding; do not start a partial restore.

On the VPS, start only PostgreSQL, then restore into its empty database:

```sh
cd /opt/cipdhelpforum
docker compose up -d db
docker compose ps
docker compose exec -T db sh -ec 'pg_restore --exit-on-error --clean --if-exists --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < ./cipdhelpforum.dump
```

The restore command is intended for the newly created, empty VPS database. Confirm you are in `/opt/cipdhelpforum` and that this is the intended new database before running it. Do not use it to overwrite a VPS database that already contains production data.

If there are no existing customer records or uploaded files to retain, skip the corresponding import. Keep the original Render database and media until you have checked user accounts, orders, invoices, portfolio/blog documents, and payment records on the new VPS.

The account passwords and payment/order rows are in the database and are retained by the dump. Because you will generate a new `DJANGO_SECRET_KEY`, existing browser sessions and outstanding password-reset links will expire and users may need to sign in again.

Before changing Cloudflare DNS, build and start the database and Django service without Caddy:

```sh
cd /opt/cipdhelpforum
docker compose up -d --build db web
docker compose ps
docker compose logs --tail=100 db web
```

Wait until `db` is healthy and `web` is healthy. Django startup applies migrations, seeds the catalogue, collects static assets, and starts Gunicorn. If either service is unhealthy, fix the logs and repeat the check before DNS cutover. These services have no public host ports; this preflight does not send visitor traffic to the VPS.

## 6. Point the Cloudflare domain at the VPS

**Where:** In the Cloudflare dashboard, under the `cipdhelpforum.com` site → **DNS** → **Records**. Use the VPS details in the OVHcloud Control Panel to get its IPv4 address.

**Why:** Cloudflare remains the registrar and authoritative DNS provider. Editing only the web records routes site traffic to OVH without transferring the domain or disrupting email and verification records. Cloudflare Registrar domains already use Cloudflare nameservers and must remain on them. [Cloudflare nameservers](https://developers.cloudflare.com/dns/nameservers/)

### Find the DNS records in Cloudflare

Sign in at [Cloudflare](https://dash.cloudflare.com/), choose the `cipdhelpforum.com` site, then open **DNS** → **Records**. This is where you point the domain at the new server. Cloudflare's DNS instructions use this page to add or edit records. [Cloudflare: Manage DNS records](https://developers.cloudflare.com/dns/manage-dns-records/how-to/create-dns-records/)

Before editing, save a screenshot or export/copy the current DNS records. Find the existing records for the root domain (`@`) and `www`. If you can change the TTL before the cutover, set the web-record TTL to a short value such as 300 seconds the day before. This can help updates spread sooner, though some DNS resolvers may keep cached answers longer.

### Change only the website records

In **DNS** → **Records**, edit or add these records using the IPv4 address shown in the OVHcloud VPS details:

| Type | Name | IPv4 content | Proxy status during cutover |
| --- | --- | --- | --- |
| A | `@` | VPS IPv4 address | DNS only (grey cloud) |
| A | `www` | Same VPS IPv4 address | DNS only (grey cloud) |

If `www` already has a CNAME pointing to `@` / `cipdhelpforum.com`, you can keep it and set it to **DNS only**; otherwise replace conflicting `www` records so `www` resolves to the VPS. Remove old A records for these hostnames. Remove old AAAA records for `@` and `www` unless OVH IPv6 is configured and tested on the VPS; a stale AAAA record can send some visitors to the old host even when the A record is correct.

Leave MX, SPF, DKIM, DMARC, Google Search Console verification TXT, and other email or service records unchanged. Do not use **Change nameservers** for this move. Cloudflare remains responsible for DNS; the A records route the website requests to OVHcloud.

### Keep Cloudflare proxying off at first

Leave both website records **DNS only** while Caddy obtains its Let's Encrypt certificate. DNS-only means Cloudflare answers DNS queries, and visitors connect directly to the OVH server. This is the simplest configuration for the included Caddy setup, but it exposes the VPS IP and does not put Cloudflare's web proxy, WAF, or DDoS filtering in front of the site. [Cloudflare proxy status](https://developers.cloudflare.com/dns/proxy-status/)

The orange-cloud **Proxied** setting is optional. The current Caddy configuration does not list Cloudflare's proxy IP ranges as trusted proxies, so enabling the orange cloud can make the app and logs see Cloudflare as the connecting client. Keep DNS-only unless you specifically want Cloudflare proxying and have configured trusted proxy ranges and forwarded-IP handling. Do not trust arbitrary `X-Forwarded-For` values. [Caddy reverse proxy headers](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

Treat DNS-only as the initial cutover setting. If you later want Cloudflare to proxy web traffic, first update and test proxy trust/IP handling in Caddy and Django, then enable the orange cloud. Do not assume proxying is configured just because the DNS toggle is available.

If you later enable the orange cloud, wait until Caddy has a valid certificate, then open Cloudflare **SSL/TLS** → **Overview** and set encryption mode to **Full (strict)**. That mode checks the origin certificate; do not use Flexible mode for this HTTPS deployment. [Cloudflare SSL/TLS modes](https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/)

### Confirm DNS before starting Caddy

From Windows PowerShell, ask Cloudflare's public resolver for both hostnames and confirm each answer matches the VPS IPv4 address:

```powershell
Resolve-DnsName -Server 1.1.1.1 -Type A cipdhelpforum.com
Resolve-DnsName -Server 1.1.1.1 -Type A www.cipdhelpforum.com
```

If either answer still points to the old host, check the Cloudflare records again and allow more time for DNS caching to expire. Start Caddy only after the records point to the VPS and the server firewall allows inbound TCP ports 80 and 443. Caddy uses those public ports to serve the site and complete HTTPS certificate setup.

## 7. Start the full application

**Where:** On the VPS after Step 5's database/web preflight and Step 6's Cloudflare A records resolve to the VPS. The command below adds Caddy to the already-running backend and also safely ensures all services are up.

**Why:** Starting Caddy only after DNS points at the VPS allows its automatic HTTPS certificate challenge to reach the right server. The database and Django service were already checked before public traffic is routed here.

After restoring the database and files and updating DNS, start the stack:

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

The health endpoint should return `200`, and `robots.txt` should name `https://cipdhelpforum.com/sitemap.xml`. Log in to `/django-admin/` and verify a client account, existing order, uploaded order file, portfolio/blog document, email delivery, and payment status before closing Render.

Keep Render and its database/disk until those checks pass. A health response only confirms Django is answering; it does not prove that migrated files, email delivery, or payment callbacks work.

### Create the first administrator

If the imported database already has a working administrator, use that account and skip this section. Only create an administrator if the restored database has none. Set `ADMIN_EMAIL` and a temporary strong `ADMIN_INITIAL_PASSWORD` in `.env`, then run:

```sh
docker compose run --rm --no-deps web python manage.py bootstrap_admin
```

Clear `ADMIN_INITIAL_PASSWORD` from `.env` after the command succeeds, then recreate the web container so it no longer has the temporary value. Keep the admin email configured if the application uses it for notifications.

## 8. Enable the scheduled order reminders and backups

**Where:** On the VPS over SSH, from `/opt/cipdhelpforum`. The supplied systemd units use that path and write local backup files under `/var/backups/cipdhelpforum`.

**Why:** Render's old hourly reminder job does not move with the application. The systemd timers preserve that scheduled task and create regular database/media backups on the new server.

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

After enabling the timers, run the database and media backup services once manually. Check that the expected archive files exist and have nonzero size before relying on the schedule. The weekly media job replaces the previous weekly archive, so copy completed archives off-server if longer retention is required.

```sh
sudo systemctl start cipd-help-forum-backup.service
sudo systemctl start cipd-help-forum-media-backup.service
sudo systemctl status --no-pager cipd-help-forum-backup.service cipd-help-forum-media-backup.service
sudo ls -lh /var/backups/cipdhelpforum
```

Expect a new `database-*.dump` and `media-*.tar.gz` file. If either service fails, inspect `sudo journalctl -u <service-name> --since today` and resolve it before relying on automated backups.

Never run `docker compose down -v` on this server: `-v` removes the named PostgreSQL, media, static, and Caddy certificate volumes.

## 9. Configure email and payment callbacks

**Where:** Configure providers in their own dashboards; put their credentials in the VPS `.env`. After editing `.env`, recreate the web container so Django reads the new values.

**Why:** Account verification and notifications depend on SMTP, while Stripe and Paystack confirm payment by signed webhooks sent to public HTTPS endpoints. The credentials do not move with the database.

1. Verify `cipdhelpforum.com` with the SMTP/email provider and publish the provider's required SPF/DKIM/DMARC DNS records. Keep using SMTP on port 587 or the provider's documented TLS port; do not try to send customer mail directly from the VPS IP.
2. In Stripe, confirm the webhook endpoint is `https://cipdhelpforum.com/payments/webhooks/stripe/` and store its endpoint signing secret in `STRIPE_WEBHOOK_SECRET`. In Paystack, confirm `https://cipdhelpforum.com/payments/webhooks/paystack/` and store its API secret in `PAYSTACK_SECRET_KEY`. The URLs stay the same because the public domain is unchanged, but verify delivery from each provider after DNS cutover.
3. Use payment test mode first. Confirm checkout, successful webhook fulfilment, and failed/cancelled payment behaviour before relying on live charges.

Do not manually mark an order paid to simulate provider success. Confirm the signed webhook is received and the app records the provider-verified result.

After `.env` changes, recreate the app so it receives the new values:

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

Keep Ubuntu and Docker patched, check Caddy and web logs, test restores from off-server backups, monitor storage for uploaded documents, and review the OVHcloud console's backup status. Retain the Render services until the new deployment has passed these checks and the migration is complete. Then cancel the old web service, database, and media disk so they no longer incur charges.

If a rollback is needed after DNS cutover, first back up the new VPS database and media. Orders and payments created after cutover exist only on the new VPS. Do not point DNS back to Render and resume writes there until those new transactions have been reconciled; otherwise the two databases will diverge.
