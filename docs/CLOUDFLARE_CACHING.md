# Cloudflare Caching for CIPD Help Forum

The Django app marks a small, explicit set of anonymous public HTML pages as
safe for shared caching. The edge may keep those pages for one hour; browsers
revalidate them on each visit. Forms, account pages, dashboards, orders,
messages, API responses, errors, and other HTML responses are private and are
not stored by shared caches.

The public page allowlist is in `config/public_cache.py`. Published portfolio
and blog detail pages are included. Contact, quote, and order forms are not.
Static files continue to use WhiteNoise's hashed filenames and cache headers.

## Add the Cloudflare Cache Rule

In Cloudflare, open the `cipdhelpforum.com` zone and go to **Caching → Cache
Rules → Create rule**.

Use a custom expression that matches the canonical host, the public page
families, and requests without a Django session or flash-message cookie. This
keeps form and account routes out of the cache rule as well as out of Django's
allowlist:

```text
(
  http.host eq "cipdhelpforum.com"
  and not http.cookie contains "sessionid"
  and not http.cookie contains "messages"
  and (
    http.request.uri.path eq "/"
    or http.request.uri.path starts_with "/about/"
    or http.request.uri.path starts_with "/services/"
    or http.request.uri.path starts_with "/privacy-policy/"
    or http.request.uri.path starts_with "/terms-and-conditions/"
    or http.request.uri.path starts_with "/refund-policy/"
    or http.request.uri.path starts_with "/cipd-assignment-support/"
    or http.request.uri.path starts_with "/cmi-assignment-support/"
    or http.request.uri.path starts_with "/cips-assignment-support/"
    or http.request.uri.path starts_with "/international-assignment-support/"
    or http.request.uri.path starts_with "/what-we-do/"
    or http.request.uri.path starts_with "/courses/"
    or http.request.uri.path starts_with "/portfolio/"
    or http.request.uri.path starts_with "/reviews/"
    or http.request.uri.path starts_with "/blog/"
    or http.request.uri.path starts_with "/faq/"
  )
)
```

Set the rule to:

- **Cache eligibility:** Eligible for cache
- **Edge TTL:** Use cache-control header if present, bypass cache if not
- **Browser TTL:** Respect origin / Respect existing headers

Do not configure this rule to ignore the origin's Cache-Control header or set
a fixed TTL for every matching response. Django uses `private, no-store` for
HTML outside the public allowlist; Cloudflare must respect those directives.
Keep any broader cache rule that overrides origin cache headers from matching
these requests.

## Enable Tiered Cache

In **Caching → Tiered Cache**, enable Tiered Cache and choose **Smart Topology**.
Cloudflare lists Tiered Cache and Smart Topology as available on Free plans.
This can reduce repeat connections to the VPS when cache misses happen in
different Cloudflare locations.

## Deploy and Purge

On the VPS, from the existing SSH terminal, update the app with:

```bash
cd /opt/cipdhelpforum
git pull --ff-only
docker compose config --quiet
docker compose up -d --build web
docker compose ps
```

This change does not add a database migration. After the app is healthy, purge
Cloudflare's cache once: **Caching → Configuration → Purge Cache → Purge
Everything**. Purging affects cached copies only; it does not delete site data.
After future deploys, a purge makes changed HTML available immediately. When
public content is edited in Django admin, the edge copy can remain until its
one-hour TTL expires; purge it sooner if needed.

## Check the Result

From Windows PowerShell, run this twice:

```powershell
curl.exe -sI https://cipdhelpforum.com/
```

After the rule is active, the first request should usually show
`cf-cache-status: MISS` and a repeat from the same Cloudflare location should
show `cf-cache-status: HIT`. A cached page should include
`Cache-Control: public, max-age=0, s-maxage=3600`.

Check that a form stays uncached:

```powershell
curl.exe -sI https://cipdhelpforum.com/contact/
```

It should not return `cf-cache-status: HIT`; its cache policy should be
`private, no-store`. A cache miss can occur at a different Cloudflare location,
so compare repeated requests from the same network.
