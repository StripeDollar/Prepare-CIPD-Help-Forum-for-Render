#!/usr/bin/env bash
# Check course URL redirects, canonicals, thin-page indexing headers and sitemap.
# Run after deployment and after purging Cloudflare's cache:
#   bash scripts/verify_seo.sh
#   BASE=http://127.0.0.1:8000 bash scripts/verify_seo.sh

set -uo pipefail

BASE="${BASE:-https://cipdhelpforum.com}"
BASE="${BASE%/}"
PASS=0
FAIL=0

pass() { printf 'PASS  %s\n' "$1"; PASS=$((PASS + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAIL=$((FAIL + 1)); }

status() {
  local code
  code="$(curl --silent --show-error --max-time 20 -o /dev/null -w '%{http_code}' "$BASE$1" 2>/dev/null || true)"
  printf '%s' "${code:-000}"
}

redirect_target() {
  header_value "$1" 'location'
}

header_value() {
  local path="$1" wanted="$2"
  curl --silent --show-error --max-time 20 -D - -o /dev/null "$BASE$path" 2>/dev/null \
    | awk -v wanted="$wanted" 'tolower($1) == tolower(wanted ":") { sub(/^[^:]*:[[:space:]]*/, ""); gsub(/\r/, ""); value=$0 } END { print value }'
}

has_canonical() {
  local path="$1" html="$2"
  [[ "$html" == *"<link rel=\"canonical\" href=\"$BASE$path\">"* ]]
}

LEVELS=(
  '1|/courses/cipd/level-3/'
  '2|/courses/cipd/level-5/'
  '3|/courses/cipd/level-7/'
  '4|/courses/cmi/level-2/'
  '5|/courses/cmi/level-3/'
  '6|/courses/cmi/level-4/'
  '7|/courses/cmi/level-5/'
  '8|/courses/cmi/level-6/'
  '9|/courses/cmi/level-7/'
  '10|/courses/cmi/level-8/'
  '11|/courses/cips/level-2/'
  '12|/courses/cips/level-3/'
  '13|/courses/cips/level-4/'
  '14|/courses/cips/level-5/'
  '15|/courses/cips/level-6/'
)

sitemap="$(curl --silent --show-error --max-time 20 "$BASE/sitemap.xml" 2>/dev/null || true)"

printf '== Course level pages (%s) ==\n' "$BASE"
for row in "${LEVELS[@]}"; do
  IFS='|' read -r old_id path <<< "$row"
  old_path="/courses/level/$old_id/"
  old_status="$(status "$old_path")"
  location="$(redirect_target "$old_path")"
  if [[ "$old_status" == 301 && ( "$location" == "$BASE$path" || "$location" == "$path" ) ]]; then
    pass "$old_path redirects permanently to $path"
  else
    fail "$old_path returned $old_status with redirect '${location:-none}'"
  fi

  page_status="$(status "$path")"
  if [[ "$page_status" == 200 ]]; then
    pass "$path returns 200"
  else
    fail "$path returned $page_status"
    continue
  fi

  html="$(curl --silent --show-error --max-time 20 "$BASE$path" 2>/dev/null || true)"
  if has_canonical "$path" "$html"; then
    pass "$path has a self canonical"
  else
    fail "$path is missing its self canonical"
  fi

  robots="$(header_value "$path" 'x-robots-tag')"
  cache_control="$(header_value "$path" 'cache-control')"
  provider="${path#/courses/}"
  provider="${provider%%/*}"
  if [[ "$provider" == "cmi" || "$provider" == "cips" ]]; then
    if [[ "${robots,,}" == *noindex* ]]; then
      fail "$path must remain indexable for CMI/CIPS course discovery"
    else
      pass "$path is indexable as a CMI/CIPS course page"
    fi
    if [[ "$sitemap" == *"$path"* ]]; then pass "$path is listed in the sitemap"; else fail "$path is missing from the sitemap"; fi
  elif [[ "${robots,,}" == *noindex* ]]; then
    pass "$path is noindex because it has no active units"
    if [[ "${cache_control,,}" == *private* && "${cache_control,,}" == *no-store* ]]; then pass "$path is not edge cached while noindex"; else fail "$path should be private, no-store while noindex"; fi
    if [[ "$sitemap" != *"$path"* ]]; then pass "$path is omitted from the sitemap while noindex"; else fail "$path is listed in the sitemap while noindex"; fi
  else
    if [[ "$sitemap" == *"$path"* ]]; then pass "$path is indexable and listed in the sitemap"; else fail "$path is indexable but missing from the sitemap"; fi
  fi
done

printf '\n== Provider paths ==\n'
for provider in cipd cmi cips; do
  upper="$(printf '%s' "$provider" | tr '[:lower:]' '[:upper:]')"
  old_path="/courses/$upper/"
  path="/courses/$provider/"
  old_status="$(status "$old_path")"
  location="$(redirect_target "$old_path")"
  if [[ "$old_status" == 301 && ( "$location" == "$BASE$path" || "$location" == "$path" ) ]]; then
    pass "$old_path redirects permanently to $path"
  else
    fail "$old_path returned $old_status with redirect '${location:-none}'"
  fi
  if [[ "$(status "$path")" == 200 ]]; then pass "$path returns 200"; else fail "$path did not return 200"; fi
  if [[ "$sitemap" == *"$path"* ]]; then pass "$path is listed in the sitemap"; else fail "$path is missing from the sitemap"; fi
done

printf '\n== Empty content listings ==\n'
for path in /blog/ /portfolio/ /reviews/; do
  robots="$(header_value "$path" 'x-robots-tag')"
  if [[ "${robots,,}" == *noindex* ]]; then
    if [[ "$sitemap" != *"$path"* ]]; then pass "$path is noindex and omitted from the sitemap"; else fail "$path is noindex but listed in the sitemap"; fi
    cache_control="$(header_value "$path" 'cache-control')"
    if [[ "${cache_control,,}" == *private* && "${cache_control,,}" == *no-store* ]]; then pass "$path is not edge cached while noindex"; else fail "$path should be private, no-store while noindex"; fi
  else
    if [[ "$sitemap" == *"$path"* ]]; then pass "$path is indexable and listed in the sitemap"; else fail "$path is indexable but missing from the sitemap"; fi
  fi
done
home_robots="$(header_value / 'x-robots-tag')"
if [[ "${home_robots,,}" != *noindex* ]]; then pass 'homepage remains indexable'; else fail 'homepage is unexpectedly noindex'; fi

printf '\n== Sitemap ==\n'
if [[ -n "$sitemap" ]]; then
  pass 'sitemap.xml is reachable'
  if [[ "$sitemap" != *'/courses/level/'* ]]; then pass 'sitemap has no legacy numeric course URLs'; else fail 'sitemap still contains a legacy numeric course URL'; fi
  if [[ "$sitemap" != *'/courses/CIPD/'* && "$sitemap" != *'/courses/CMI/'* && "$sitemap" != *'/courses/CIPS/'* ]]; then pass 'provider sitemap URLs are lowercase'; else fail 'sitemap contains uppercase provider URLs'; fi
else
  fail 'sitemap.xml could not be fetched'
fi

printf '\n%s passed, %s failed\n' "$PASS" "$FAIL"
[[ "$FAIL" -eq 0 ]]
