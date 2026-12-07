# VSHMS website

A small static site about VSHMS for owners and administrators of small hospitals. Plain HTML and
CSS, no JavaScript, no build step, no external fonts or scripts. Open `index.html` from disk to see
it. The design plan is in [DESIGN.md](DESIGN.md).

| File | What it is |
|---|---|
| `index.html` | Home: what VSHMS is, who it is for, the parts (ready or coming), working without internet, languages, getting started |
| `features.html` | Each part in more detail, with drawn sample screens (invented data), and the "coming next" list |
| `faq.html` | Plain answers: internet, cost, computer, printers, where data is kept, backups, encryption, certification |
| `assets/site.css` | All styles |
| `assets/icon.svg`, `favicon.ico` | The green H+ icon (same shapes as `packaging/make_icon.py`; `favicon.ico` is a copy of `packaging/vshms.ico`) |
| `assets/fonts/` | Noto Sans, Noto Sans Devanagari and Noto Sans Bengali, copied from `src/vshms/static/fonts/` (SIL Open Font Licence, texts included) |
| `.nojekyll` | Tells GitHub Pages to serve the files as they are |

All links are relative, so the site works at `https://<user>.github.io/<repo>/` as well as from disk.

## Placeholders to fill in before publishing

Search for `_TODO` to find them all.

| Placeholder | Where | What to put |
|---|---|---|
| `DOWNLOAD_LINK_TODO` | `index.html` (hero button and step 2) | Link to the installer, for example a GitHub Release asset `VSHMS-Setup-<version>.exe` |
| `CONTACT_EMAIL_TODO` | `index.html`, `features.html`, `faq.html` (header text, "Getting started" note, footers) | The email address for enquiries. Replace both the `mailto:` link and the visible text |
| `PRICE_TODO` | `faq.html`, "What does it cost?" | The price or how pricing works. It is shown highlighted in yellow until replaced; remove the `todo` class when you fill it in |

## Facts on the site that should be re-checked when the program changes

The site describes the program as it is on `main` at the time of writing. Update these when they change:

- "Coming" items: the doctor's screen and e-prescription, pharmacy from a prescription, the brand
  list (about 2.5 lakh brands), day-end closing, reports, nursing care plans and ward view, scheduled
  backups inside the program, translated pharmacy and stock screens, laboratory. Move each to "Ready"
  (home page register and features page) when it ships.
- The first administrator is created by the person installing VSHMS (today a command; a screen for it
  is in progress). Step 4 on the home page is worded to cover both.
- Medicine list size (about 2,580 rows in `src/vshms/masters/data/drugs.csv`).
- The power-cut test result (500 cycles, docs/adr/0004; that run was on Linux).
- Online sync stores data with Cloudflare in its Asia-Pacific location (docs/SYNC.md). If that
  changes, update the FAQ.
- Encryption: the FAQ says the data is not encrypted on Windows (docs/adr/0005).

## Deploying with GitHub Pages

### Option A: GitHub Actions (recommended)

1. In the repository on GitHub: **Settings > Pages > Build and deployment > Source: GitHub Actions**.
2. Add the workflow below as `.github/workflows/website.yml` (it is not added yet: CI changes go
   through the Main gate, so the owner decides).
3. Push to `main`. The site appears at `https://<user>.github.io/<repo>/`.

```yaml
name: Website

on:
  push:
    branches: [main]
    paths: ["website/**"]
  workflow_dispatch:

permissions:
  contents: read
  pages: write
  id-token: write

concurrency:
  group: pages
  cancel-in-progress: false

jobs:
  deploy:
    runs-on: ubuntu-latest
    environment:
      name: github-pages
      url: ${{ steps.deployment.outputs.page_url }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/configure-pages@v5
      - uses: actions/upload-pages-artifact@v3
        with:
          path: website
      - id: deployment
        uses: actions/deploy-pages@v4
```

The Main gate may ask for the actions to be pinned to commit SHAs; pin them the same way as the
other workflows in `.github/workflows/`.

### Option B: a `gh-pages` branch

No workflow needed. From the repository root:

```bash
git subtree split --prefix website -b gh-pages-build
git push origin gh-pages-build:gh-pages --force
git branch -D gh-pages-build
```

Then **Settings > Pages > Source: Deploy from a branch**, branch `gh-pages`, folder `/ (root)`.
Repeat the three commands after each change to `website/`.

### Custom domain

To use your own domain, add a file `website/CNAME` containing just the domain name, and set the DNS
records GitHub's Pages documentation gives.

## Checking a change

- Open each page from disk in a browser, at about 1366×768 and at a phone width (about 390 px), and
  with the keyboard only (Tab through links; focus must be visible).
- Every name, number and amount shown must be invented. Never put a real patient, hospital or rate
  on the site.
- Only describe what the program does on `main`. Anything planned is labelled "coming".
