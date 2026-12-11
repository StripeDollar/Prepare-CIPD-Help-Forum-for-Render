# Course URL and Crawl Hygiene

This project already has canonical metadata, structured data, private-route
`noindex` headers, and a public sitemap. This update makes course URLs stable
and keeps genuinely empty public pages out of search until they have content.

## Course URLs

Course level pages now use provider and level values instead of database IDs:

```text
/courses/cipd/level-3/
/courses/cmi/level-5/
/courses/cips/level-4/
```

Provider directory addresses are lowercase, such as `/courses/cipd/`. Old
uppercase provider routes permanently redirect to their lowercase address.
Known historical numeric course URLs `/courses/level/1/` through
`/courses/level/15/` map to the historical provider and level and permanently
redirect while that level is active. Unknown IDs and retired levels return
404. The redirect looks up the stable provider and level, not the current
database primary key. This matters because the VPS database was created fresh
and IDs can change between databases. Redirects retain query strings.

New course links and canonical tags use the stable address. All three provider
landing pages are always included in the sitemap. Active CMI and CIPS levels
remain indexable and in the sitemap even before their unit lists are populated,
so the provider and level pages remain discoverable on a fresh deployment.
Active CIPD levels enter the sitemap once they have an active unit; an empty
CIPD level returns `X-Robots-Tag: noindex, follow` and `Cache-Control:
private, no-store` until its unit data is published. Inactive levels are never
included.

## Empty public listings

The blog and portfolio listing pages are noindexed until they contain at least
one published item. The reviews page is noindexed until it has an approved
review. The public sitemap omits those listings while empty and includes them
automatically when public content exists. Their noindex responses bypass shared
caching so a cached header cannot keep a newly populated page out of search.

This uses publication state from the database. It does not inspect rendered
text, so wording changes to an empty-state message will not silently change
indexing behavior.

## Deploy on the VPS

No database schema change is required. From the VPS SSH terminal:

```bash
cd /opt/cipdhelpforum
git pull --ff-only
docker compose config --quiet
docker compose up -d --build web
docker compose ps
```

After the web container is healthy, purge Cloudflare's cached files once so old
course links and headers are not served from the edge. In the Cloudflare zone,
open **Caching → Configuration → Purge Cache → Purge Everything**. This clears
cached copies only; it does not delete application data.

Run the repository's URL and sitemap checks from a Bash terminal:

```bash
bash scripts/verify_seo.sh
```

To check a local server instead:

```bash
BASE=http://127.0.0.1:8000 bash scripts/verify_seo.sh
```

The script checks CMI/CIPS provider and active level membership, and confirms
that empty CIPD level pages remain noindexed and outside the sitemap.

## Search consoles

After deployment and the cache purge, open `https://cipdhelpforum.com/sitemap.xml`
to confirm it loads, then resubmit that full sitemap URL in Google Search
Console and Bing Webmaster Tools. Use URL Inspection for the new course URLs
that have useful active units and request indexing. Keep the 301 routes in place
so old search results and external links continue to reach the matching course.

These changes improve crawl paths and reduce duplicate or empty URLs; they
cannot guarantee a particular search position. Rankings depend on useful
content, authority, competition, and search-engine crawl and evaluation over
time.
