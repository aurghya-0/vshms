---
version: 1
slug: "src-vshms-templates-pharmacy-counter-html"
primary_target: "src/vshms/templates/pharmacy/counter.html"
related_targets: ["src/vshms/templates/stock/overview.html"]
---

# Surface brief: VSHMS stock and pharmacy screens

## Scope and mode

Operate. Eight screens on the real stock backend: the pharmacy counter (dispense and return), the stock overview with expiry, low-stock and expired alerts, a batch stock card with stocktake, write-off and void, receive goods (GRN), purchase orders (list, new, detail) and indents (list, new, detail with issue). They extend the established reception-core system: same rail, tokens, tables, badges and HTMX line-editing pattern.

## Audience, task and constraints

A pharmacist at the counter with a queue, a store keeper receiving a delivery, a ward nurse asking for stock. The counter must be keyboard-fast: type a medicine, Enter, quantity, F5. Expiry is read from packs as MM/YY, quantities are bought in packs and sold in loose units, prices are per pack. Constraints: offline, no CDN, 44 px targets, 1366x768 and tablet, state never by colour alone, rupees in lakh grouping, DD-MM-YYYY dates, every user-visible string through `_()`, no patient details beyond what the sale needs. Sample data is synthetic and labelled. Permissions are the demo user's until B3.

## Direction contract

THESIS: A stock room that tells the truth about what can be sold today: every quantity is "usable now", expiry is always visible beside it, and the one thing needing action is first. It refuses dashboards-for-show; counts are tabs that lead to the rows.

OWN-WORLD: The existing clinical-standard system unchanged: light ground, white panels, hairline rules, one blue accent, Noto Sans with tabular figures, state colours (green, amber, red) only for meaning and always paired with an icon and a word. Expiry shows as a date plus a plain-words badge ("Expired", "12 days", "Dec 2027"). Quantities show loose units with packs beneath.

STORY: The pharmacist searches "para", sees usable stock and the strip price in the suggestion, adds it, types 12 tablets, sees the FEFO batch and the amount, enters prescriber details only when a scheduled drug needs them, and presses F5. The store keeper receives a delivery by typing batch, MM/YY expiry and packs from the invoice, and sees the order's remaining balance.

FIRST VIEWPORT: Pharmacy counter: search field and the lines table on the left, running total with Dispense on the right. Stock: four alert tabs with counts above one batch table.

FORM: Extension of the established system. seed: none (pinned): "Build the stock and pharmacy screens", established world.

FINISH: unreviewed is unfinished; ends with the finish review and verdict. DESIGN.md is not rewritten (ordinary extension).

## Unresolved

Print of the pharmacy invoice and stock labels; a register report screen (needs the audit log, A2); barcode scanning input (works as typed text today).
