# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Staff of small Indian hospitals, nursing homes and clinics (5–50 beds): reception and front-desk staff, doctors, nurses, pharmacists, lab technicians, and billing and accounts staff. In many hospitals one person holds several of these roles, so a user can hold more than one role.

They mostly work on one shared, low-end Windows PC (about 1366×768, 4 GB RAM, sometimes a 10-inch tablet at the nursing station), under queue pressure, with unreliable power and little or no IT support. Some know Tally-style keyboard shortcuts already. Many read Hindi or another regional language more comfortably than English. The owner or administrator sets up masters, users, rate lists and backups.

## Product Purpose

VSHMS runs a whole small hospital on a single device with no internet: registration, OPD, prescriptions, billing, pharmacy, IPD, nursing, lab, insurance and statutory registers. Larger hospitals can pair more devices on a LAN, and an optional cloud link adds off-site backup, remote access and ABDM. Success is a receptionist who registers a patient and prints a token in under 30 seconds, and a hospital that passes an NABH inspection from its everyday records.

## Positioning

An offline-first hospital system that a small hospital can run without IT staff or an internet connection, with Indian compliance (NABH, ABDM, GST, Schedule H1/X registers, DPDP) built into everyday use rather than bolted on.

## Operating Context

- Single PC first: every install is a complete node; sync is optional.
- Printed output is central and uses real paper: A4 bills and reports, A5 prescriptions, 80 mm thermal receipts, patient cards, often on pre-printed letterhead and often on black-and-white printers.
- Shared PCs: users switch quickly with a 4-digit PIN; sessions lock when idle.
- Clinical and financial records are append-only; corrections are made by void and re-issue, never by editing.
- Indian formats: rupee amounts with lakh/crore grouping, DD-MM-YYYY dates, April–March financial year, UHID and per-device invoice numbers.

## Capabilities and Constraints

- Stack already chosen and in place: FastAPI, Jinja2 templates, HTMX and Alpine.js, SQLAdmin for master data, SQLite. No separate JavaScript front-end build.
- No CDN links and no network use in any request path: all CSS, JS and fonts are vendored into the app.
- English and Hindi at launch; other languages arrive as language packs. All user-visible text goes through translation.
- Keyboard-first (F2 new patient, F3 search, F5 bill, Esc back) and touch-friendly (targets of at least 44 px). Must work at 1366×768 and on a tablet.
- Must print legibly in black and white; 12 px (9 pt) is the smallest printed type.
- Never store full Aadhaar numbers; never show or log patient details beyond what the task needs.
- Undecided: hospital branding (name, logo, letterhead) comes from hospital settings and is a placeholder in the product.

## Brand Commitments

Product name: VSHMS. No logo or tagline has been decided. Hospital name and logo are per-hospital settings, not product identity.

Visual direction (chosen by the user, binding): the clinical standard, played straight. A calm, conventional healthcare-software look executed at full craft, with no signature quirk or themed world. Craft bar: Linear (keyboard-first speed, tight lists, quick row actions, precise spacing and type scale), applied to a light, high-contrast interface for bright front desks.

## Evidence on Hand

- Low-fidelity screen wireframes for login, reception home, patient registration, doctor consultation, OPD billing, pharmacy dispensing and the IPD bed board: `docs/wireframes/`.
- Print designs for the OPD bill, IPD final bill, lab report, discharge summary, prescription, thermal receipt, pharmacy invoice and patient card, as a design canvas (not yet in the repository).
- Product and architecture plan: `PLAN.md`. Standing rules: `CLAUDE.md`.
- No real hospital data, patient data, logo, testimonials, customers or benchmarks exist. Do not fabricate any; sample names and amounts are invented and marked as such.

## Product Principles

1. **Speed at the front desk comes first.** The common task takes the fewest keystrokes and screens; the keyboard is a first-class input.
2. **Works with the lights flickering.** No dependence on the internet, drafts autosave, and status (offline, backup, sync) is always visible and honest.
3. **Records are never silently changed.** Corrections are visible, reasoned and traceable.
4. **Say it in the patient's language.** What the patient reads or hears is bilingual where it matters.
5. **Print is a primary output, not an afterthought.** Every screen that ends in paper is designed together with that paper.

## Accessibility & Inclusion

Touch targets of at least 44 px; real buttons, inputs and labels; text contrast of at least 4.5:1; meaning never carried by colour alone (it must survive black-and-white printing and colour-blind users); Hindi text rendered with a proper Devanagari font; usable at 1366×768 and on a tablet.
