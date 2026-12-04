# Vendored front-end assets

Everything here is served from the app itself, so it works with no internet (see CLAUDE.md, rule 1: no CDN). Do not link to a CDN. To update, download the package from npm, check its licence, replace the file and change the version below.

| File | Package | Version | Licence |
|---|---|---|---|
| `htmx.min.js` | `htmx.org` | 2.0.11 | 0-clause BSD (`LICENSE-htmx.txt`) |
| `alpine.min.js` | `alpinejs` (`dist/cdn.min.js`) | 3.17.6 | MIT |
| `../fonts/noto-sans-*-wght-normal.woff2` | `@fontsource-variable/noto-sans` | 5.3.0 | SIL Open Font License 1.1 (`../fonts/OFL-NotoSans.txt`) |
| `../fonts/noto-sans-devanagari-devanagari-wght-normal.woff2` | `@fontsource-variable/noto-sans-devanagari` | 5.3.0 | SIL Open Font License 1.1 (`../fonts/OFL-NotoSans.txt`) |

The Latin subset covers English. The Latin-extended subset carries the rupee sign (U+20B9) and loads only when that sign is on the page. The Devanagari subset carries Hindi.
