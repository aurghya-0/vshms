---
version: 1
slug: "src-vshms-templates-print-bill-a4-html"
primary_target: "src/vshms/templates/print/bill_a4.html"
related_targets: ["src/vshms/templates/print/receipt_80.html","src/vshms/templates/print/card.html"]
---

# Surface brief: VSHMS print documents

## Scope and mode

Read (documents the patient and the hospital keep). Three print views reached from the screens that create them: the A4 OPD bill and the 80 mm thermal receipt (from a saved bill), and the patient card, front and back (from registration). Built from the approved print designs canvas "VSHMS Print Documents". Printed through the browser or desktop-window print dialog (printer-agnostic, offline); silent thermal printing is task C4. The other six designs (prescription, lab report, discharge summary, IPD bill, pharmacy invoice) wait for the screens and data behind them.

## Audience, task and constraints

A receptionist saves a bill or registers a patient and needs correct paper at once, on whatever printer the hospital owns, often black and white, sometimes on pre-printed letterhead. The patient reads it at the counter and keeps it. Constraints: nothing smaller than 12 px (9 pt); must read in black and white; one page each; no CDN; Hindi beside English where the patient reads it; hospital details come from settings and anything unset is left off the paper, never printed as a placeholder; no fake functional elements (a barcode must scan).

## Direction contract

THESIS: Paper a front desk can trust: a plain, exact record that reads on any black-and-white printer, carries the hospital's identity instead of the product's, and cannot be mistaken for anything else. It refuses decoration, screen chrome, and any element that fakes function.

OWN-WORLD: White paper, near-black ink, secondary ink no lighter than #55554f, 1 px rules in #333 and #999, a light grey fill only on table heads. One hospital accent (a setting, default deep green) on the hospital name and one rule, never carrying meaning. Noto Sans in English and Devanagari, 12 px minimum, tabular right-aligned figures, rupee amounts in lakh grouping, DD-MM-YYYY dates. Page sizes are real: A4, an 80 mm roll, an ID-1 card.

STORY: The receptionist saves a bill, presses Print and gets an A4 bill, an 80 mm receipt or a patient card that is correct, fits one page, carries a scannable barcode, and shows Hindi where the patient reads. The preview warns about missing hospital details without printing placeholders.

FIRST VIEWPORT: A slim screen-only toolbar (Print, Original or Duplicate copy, "my paper has a letterhead", back) above the sheet shown at true size on a grey ground. The sheet is exactly the page that will print.

FORM: Extension of the established clinical-standard system to paper, specified by the approved print canvas. seed: none (pinned): "let's do the print layouts next".

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Unresolved

Silent thermal printing and a UPI QR on the receipt (tasks C4, C6). Whether to fold the paper system into DESIGN.md.
