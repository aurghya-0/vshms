# Website design plan

The public website for VSHMS. It is separate from the program's own design system (`../DESIGN.md`):
the program is a calm, grey-and-blue desktop workspace; the website is the sign outside the door.

## Subject, audience, job

- **Subject:** a Windows program that runs a small Indian hospital (5 to 50 beds) on one PC, with no
  internet needed.
- **Audience:** owners and administrators of small hospitals and nursing homes. Often not technical.
  They know paper registers, Tally, the pharmacy counter and the thermal receipt printer.
- **Job:** say plainly what VSHMS does today, what is still coming, and how a hospital starts.

## Direction: the signboard and the receipt

Two things every small Indian hospital has: a **green "H" signboard** outside, and a **thermal
receipt** printed at the reception counter. The site borrows both.

- The top of each page is a deep green signboard band with the white H+ mark, the program's own icon.
- The one memorable element is on the home page: a real-format **80 mm receipt**, drawn in HTML and
  CSS with invented data, laid on the green band like a slip handed across the counter. It is set in a
  monospace face because thermal printers print that way; nothing else on the site uses monospace.
- Everything below the band is quiet: white paper, a cool green-grey ground, plain left-aligned text.
- The list of modules is a **register**: a ruled table with a red margin rule, like an Indian account
  book, with a status column (Ready or Coming). It is a table because the content is a table.
- The features page shows small **mock screens** in the program's own look (grey and blue, F-key bar
  on the right, status bar saying "Works offline"), so a reader sees what the program looks like
  without a fake screenshot. The data in them is invented.

## Palette

| Name | Hex | Use |
|---|---|---|
| Signboard green | `#0B6B3D` | Header and hero band, primary buttons, links (7.0:1 on white) |
| Mark green | `#12804A` | The H+ icon only (from `packaging/make_icon.py`) |
| Paper | `#FFFFFF` | Receipt, register, mock screens, content panels |
| Ground | `#EEF3F0` | Page background below the band |
| Ink | `#14231A` | Body text and headings (green-tinted, not a grey-black) |
| Muted ink | `#4A5A50` | Secondary text (7.0:1 on white) |
| Ledger red | `#B3261E` | The register's margin rule only |

Mock screens use the program's own neutrals and blue accent (`oklch(48% 0.16 255)` as `#1f5fbf`) so
they read as the program, not as the website.

## Type

- **Noto Sans** (variable, vendored from the program, OFL) for everything: headlines at 700 with
  slightly tight tracking, body at 400, 17 px base, 1.6 line height, measure under 70 characters.
- **Noto Sans Devanagari / Bengali** (vendored, OFL), used only where Hindi, Marathi or Bengali text
  appears, after the system's own Indian-script fonts (Nirmala UI on Windows), so most visitors
  download nothing extra.
- **System monospace** (Consolas, Cascadia Mono, DejaVu Sans Mono) only inside the receipt.
- Scale (ratio about 1.25): 14, 17, 21, 26, 33, and a fluid 36 to 56 px for the page title.
- Sentence case everywhere. No all-caps labels, except "RECEIPT" printed on the receipt itself, which
  is what the real receipt prints.

## Layout sketch

```
index.html
+----------------------------------------------------------------+
| [H+] VSHMS                         Features  Questions  Start   |  green band
|                                                                 |
|  Hospital software that keeps           +-----------+           |
|  working when the internet doesn't.     | RECEIPT   |  paper    |
|  One Windows PC. 5 to 50 beds.          | R1/26-27/ |  strip,   |
|  [Download for Windows] [What it does]  | ...  ₹    |  zigzag   |
|                                         +-----------+  bottom   |
+----------------------------------------------------------------+
|  Who it is for          short prose, a plain list of jobs       |
|  What is in it          register table: module | does | status  |
|  Works without internet prose + the program's status bar        |
|  In your language       one row of words in 4 scripts           |
|  How to start           1..5 steps (a real sequence)            |
|  footer                                                          |
+----------------------------------------------------------------+

features.html: same band (short), then one section per module, text left and a mock screen
right on wide screens, stacked on phones. "Coming" items in their own list at the end.

faq.html: same band, then a plain list of questions as headings with short answers.
```

Text is left-aligned throughout. Content column 72rem wide at most; prose 40rem.

## Principles

1. Say only what the program does today. Anything planned is labelled "Coming".
2. One bold thing (the receipt on the signboard); everything else is plain.
3. Every number on the page is in Indian form: ₹1,23,456.00, DD-MM-YYYY, lakh.
4. Works opened from disk and under a GitHub Pages sub-path: relative links only, no external files.
5. No JavaScript. Motion: none, apart from the browser's own focus and hover colour changes.

## Review against the usual defaults

- *Cream background, serif display, terracotta accent:* not used. White and a cool green-grey, a
  sans-serif, and green that comes from the program's own icon.
- *Dark page with one acid accent:* not used; the green band is a mid-dark brand green and the body is
  light.
- *Broadsheet hairlines everywhere:* the only ruled element is the module register, which is real
  tabular data. Sections are separated by space, not rules.
- *A coloured bar down one side of a box:* used once, on purpose: the two thin red lines down the
  parts table on the home page are the margin rule of an Indian account book, the one place the
  ledger vernacular is meant to show. Nothing else has a side bar; the contact note uses a full
  border and a pale green tint instead.
- *Repeating-gradient stripes:* only the barcode on the receipt, which stands for the Code 128
  barcode the real receipt prints. Not used as decoration anywhere else.
- *Identical rounded cards with soft shadows and gradient washes:* none. Mock screens have the
  program's small 4 px radius and one flat border; the receipt has a single shadow because it is a
  piece of paper lying on the band. No gradients.
- *All-caps eyebrows, middle-dot meta strings, mono labels, arrows on links:* none. Section headings
  stand alone; monospace appears only on the receipt.
- *01 / 02 / 03 numbering:* used once, for "How to start", which is a real order of steps.

First version of the plan had a header in the program's blue. Changed to the icon's green: blue made
the site look like any software company's page, while the green "H" is what a hospital owner
recognises from their own building.

## Added 08-12-2026

- **Price as a rate card.** Small hospitals print a tariff card, so the price is set as one: a real
  two-way table (beds down the side, one computer or two or more across the top) inside a double
  ruled frame, ink-coloured, not green. "Free" is one merged cell for the one-computer column, so the
  only number a reader has to find is the monthly charge. Not three tier cards: the content is a
  matrix, so it is a table.
- **The A5 prescription** on the features page is drawn in HTML like the receipt, but in the
  program's print style (sans text, a small serif "Rx"), with each instruction in English and Hindi.
  It is the only other paper object on the site; it sits on the features page, not the home page, so
  the receipt stays the one bold thing on arrival.
- Mock screens and the prescription stay in view (sticky) beside long feature lists on wide screens.

## Motion and the tour (08-12-2026, owner asked for more life)

- **One entrance moment:** on load the receipt prints out of a thermal printer's slot (stepped, as a
  printer feeds), the headline rises in, and a faint heartbeat trace draws once across the left of
  the band. Nothing loops in the hero.
- **The tour** ("A day at the hospital") is a window built like the real program: navy menu bar,
  cyan ground, sidebar, F-key rail, the yellow selected-row bar, status bar. Five tabs (Reception,
  Doctor, Pharmacy, IPD bill, Reports) switch screens; it plays through on its own while in view,
  with a time bar on the active tab, pauses on hover, and stops for good once someone clicks or
  focuses a tab. Proper tabs: arrow keys, Home and End. Every name, brand and amount is invented.
- **The offline claim, shown:** the internet dot turns red and the bills keep saving.
- Smaller: the facts strip counts up once; the register's Ready ticks mark themselves in turn;
  sections settle in once as they scroll into view; the masthead stays on top and darkens.
- `prefers-reduced-motion`: no animation at all, the tour does not play, everything is shown at once.
- `assets/site.js` is plain, dependency-free JavaScript; every page works without it.
