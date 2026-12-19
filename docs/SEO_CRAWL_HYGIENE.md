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
landing pages are always included in the sitemap.

A course level page is indexable, and listed in the sitemap, when it has a
unit list: either from the published unit guides in
`config/qualification_guides.py` (the same list the unit guides and the
Learning Hub use) or from active units in the course catalogue. A level with
no unit list returns `X-Robots-Tag: noindex, follow` and `Cache-Control:
private, no-store`, stays out of the sitemap, and every link to it carries
`rel="nofollow"` until units are published. Inactive levels are never
included.

## Course level pages are distinct pages

Search Console reported `/courses/cipd/level-5/` and `/courses/cipd/level-7/`
as "Duplicate, Google chose different canonical than user". They held a short
unit list that repeated "Use this unit in your quote request" and copied the
all-levels unit guide. Each level page now has its own content, built from
the unit data (`catalog/level_pages.py`):

- a title and description naming the level, its code range and qualification;
- a summary of how many units sit in each group (core, pathway, optional,
  elective and so on), with the units grouped the same way;
- Order Now per unit (opens the order form with the unit filled in) and a link
  to the unit's Learning Hub articles when there are any;
- Learning Hub articles for that level, answers to common questions
  (`FAQPage` structured data), the four-step breadcrumb, an `ItemList` of the
  units, and links to the provider's other levels.

Each level section of the unit guides links to its level page, so search
engines see the level page as the detailed page for that level.

## Unit codes

CIPD writes its core unit codes with the letters "CO": 3CO01, 5CO01 and
7CO01. Migration `catalog/0002` had renamed the Level 7 core units to a digit
zero (7C001-7C004). Migration `catalog/0003_correct_cipd_unit_codes` renames
them back in place, so existing orders, articles and portfolio items keep their
unit, and adds the Level 5 optional unit 5OS03 Learning and Development
Essentials. `catalog/data.py` matches.

## Links to pages kept out of search

Sign-in, registration, order forms, quote forms, Learning Hub unit filters and
contact topics are noindex. Every public page links to some of them (header,
footer, Order Now buttons), so crawlers kept finding hundreds of these URLs and
Search Console listed them under "Excluded by 'noindex' tag".
`config.seo.CrawlHintLinkMiddleware` adds `rel="nofollow"` to every link on a
public page whose target is one of those pages. Visitors use the links exactly
as before. The list of hidden targets is the same one
`PrivateRouteNoIndexMiddleware` uses, plus `/blog/?provider=...&unit=...` and
`/contact/?about=...`.

## Server errors during updates

While the web container restarts, Caddy now keeps trying it for up to 45
seconds, then answers `503 Service Unavailable` with `Retry-After: 120`
instead of `502 Bad Gateway`. Public pages also send `stale-if-error=86400`, so
Cloudflare can keep serving its last good copy if the server is briefly
unreachable. Search Console reported three "Server error (5xx)" URLs crawled on
7 and 8 December 2026, during the move to the VPS.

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

There is no schema change. The data migration that corrects the unit codes
runs automatically when the web container starts. Take a database backup
first, as for any update. From the VPS SSH terminal:

```bash
cd /opt/cipdhelpforum
git pull --ff-only
docker compose config --quiet
docker compose up -d --build web
docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
docker compose ps
```

The `caddy reload` line loads the updated `deploy/Caddyfile` without stopping
the site.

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

The script checks provider and level redirects, that every level page with a
unit list is in the sitemap, that a level page without one is noindex and
outside the sitemap, and that CIPD Level 7 shows the 7CO01-7CO04 codes.

## Search consoles

After deployment and the cache purge, open `https://cipdhelpforum.com/sitemap.xml`
to confirm it loads, then resubmit that full sitemap URL in Google Search
Console and Bing Webmaster Tools. Use URL Inspection for the new course URLs
that have useful active units and request indexing. Keep the 301 routes in place
so old search results and external links continue to reach the matching course.

### What Search Console will keep showing, and why that is fine

The "Why pages aren't indexed" report lists every URL Google has ever found,
not only the sitemap. These reasons are expected and need no fix:

- **Page with redirect:** `http://`, `www.`, uppercase provider and old
  `/courses/level/<n>/` addresses. They redirect once to the right page, and
  that page is indexed. Old URLs fade from the report as Google stops
  revisiting them.
- **Excluded by 'noindex' tag:** URLs Google found before the nofollow hints
  (old `/quote/?unit=` links, prefilled order forms, sign-in). The count should
  fall over the following weeks as Google stops revisiting them. It will not
  reach zero.

Do not press "Validate fix" for those two reasons: the pages are meant to
redirect or stay hidden, so validation always reports "failed". Validate only
"Server error (5xx)" and "Duplicate, Google chose different canonical than
user" after deploying this update.

These changes improve crawl paths and reduce duplicate or empty URLs; they
cannot guarantee a particular search position. Rankings depend on useful
content, authority, competition, and search-engine crawl and evaluation over
time.
