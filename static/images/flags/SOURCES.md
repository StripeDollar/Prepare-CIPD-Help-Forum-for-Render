# Flags and service map sources

- Flag SVGs (gb, ae, sa, qa, bh, om, kw, eg, jo, lb) come from the `flag-icons`
  package, version 7.8.0, MIT licence. See `LICENSE-flag-icons.txt`.
- The map in `templates/partials/_service_map.html` was drawn from Natural Earth
  data (public domain) as packaged by the `world-atlas` npm package (ISC licence),
  projected with `d3-geo` (Mercator).

# Logo slots

No awarding-body or provider logos are bundled, because they are trademarks.
Once you have written permission, add the files and restart the app:

- Awarding bodies: `static/images/brand/cipd-logo.svg`, `cmi-logo.svg`, `cips-logo.svg`
  (`.png` or `.webp` also work). They then replace the coloured CIPD / CMI / CIPS
  badges on the home page, course pages, carousel and Course providers page.
- Providers: `static/images/centres/<slug>.svg` (or `.png` / `.webp`), using the
  `slug` from `config/learning_centres.py`. It replaces that centre's initials.
