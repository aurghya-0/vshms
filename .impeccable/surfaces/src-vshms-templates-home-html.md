---
version: 1
slug: "src-vshms-templates-home-html"
primary_target: "src/vshms/templates/home.html"
related_targets: ["src/vshms/templates/auth/login.html","src/vshms/templates/patients/new.html","src/vshms/templates/billing/new.html"]
---

# Surface brief: VSHMS reception core

## Scope and mode

Operate. Four connected screens in one FastAPI + Jinja2 + HTMX + Alpine.js app: login with PIN switch, reception home (patient search and OPD queue), patient registration, OPD billing. Desktop first at 1366×768, usable on a 10-inch tablet. Backed by synthetic demo data until the real models land.

## Audience, task and constraints

Reception and billing staff on a shared low-end Windows PC, at a bright front desk, with a queue in front of them. Task: find or register a patient, issue an OPD token, bill the visit. Success: register and print a token in under 30 seconds, keyboard only. Constraints: no CDN or network, vendored fonts and scripts, English with Hindi where the patient reads it, targets of at least 44 px, meaning never carried by colour alone.

## Direction contract

THESIS: The clinical standard played straight at Linear's craft level: a calm, fast, keyboard-first workspace whose only job is to get a patient from the queue to a saved bill in the fewest keystrokes. It refuses a themed world, a decorative signature move, and the dashboard-of-cards scaffold.

OWN-WORLD: Light, high-contrast neutrals tinted slightly toward blue, a cool app ground with white work surfaces and a second, cooler neutral for the rail and toolbar. One blue accent for primary actions, selection and focus only. Green, amber and red are reserved for state (paid, expiring or low, allergy or overdue) and always travel with an icon or a word. Noto Sans in English and Devanagari on a fixed 1.2 scale, tabular figures for money and IDs, 1 px hairlines, 6 px radii, soft shadow only on floating layers, 150 ms exponential ease-out.

STORY: A receptionist finds or registers a patient, issues a token and bills the visit without touching the mouse, always sees honest status (offline, saved, backup), and a patient reading over the counter sees Hindi where it matters.

FIRST VIEWPORT: At 1366×768 a left rail (Home, Register, Billing, Beds) with the signed-in user and device status at its foot; a top bar holding one global patient search (F3) and the primary New patient button (F2); below it the OPD queue table (token, patient, doctor, status, wait, row action) with a doctor filter, search results replacing the queue in the same region; a narrow right column of today's counts and the backup reminder.

FORM: Clinical standard, canon (the user's choice at the decision round; seed:d3d15fed6e703cd8). Craft bar: Linear.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Unresolved

Real persistence, CSRF and login arrive with tasks B3, B6 and C6. Hindi language switching arrives with B5. Print templates are out of scope for this pass.
