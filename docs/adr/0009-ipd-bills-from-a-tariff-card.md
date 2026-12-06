# 0009. IPD bills from a tariff card, without wards or beds

Status: **accepted by the owner** (06-12-2026).

## Decision

- A new module, **IPD billing** (`ipdbill`, off by default, needs Reception and OPD), lets a hospital that still admits on paper make its inpatient bills in VSHMS. The full IPD module (beds, the bed board, nursing) is not needed.
- **Settings → Tariff card** (`admin.masters`) holds the hospital's price list as it is printed on the card. It has room categories (General, Semi-private, Deluxe, ICU…) and room charges with a rate per room. Admission is charged once a stay; bed, consultation, nursing, RMO and BMW are charged per day. Extras (O2, syringe pump, ECG…) have one rate, per day or each time. Rooms and charges are switched off, never deleted. The card can be imported from a CSV file.
- VSHMS ships the usual particulars as **names only**. Every hospital types or imports its own rates, and no real hospital's rates are in the repository.
- **An IPD bill is an ordinary `Invoice`** in its own number series (letter **H**: `H1/26-27/00001`). Its lines are `InvoiceLine`s with department "IPD". A new append-only `StayBill` row records the room, the admission and discharge times, the day count and GST. Payment, the bills list, the day closing, reprinting and cancelling (`InvoiceVoid`, `billing.refund`) all work as for OPD bills, with no new money tables.
- A stay may move between room categories (General → ICU → General). Each move is an append-only `StayMove` row. Each room's per-day charges are billed for that room's days at its rate, with the dearer room taking the day of a move, as for admissions. Admission is charged once, at the rate of the room the patient was admitted to.
- The doctor is typed in, with the hospital's doctors offered as suggestions; a visiting doctor not in the list is fine.
- A patient not yet registered is registered from the bill's patient search (Alt+N), and the registration screen leads straight back to the bill instead of issuing an OPD token.
- Days are counted by the hospital's IPD rule (Settings → Wards and beds; calendar days with a noon cut-off by default). Rates are copied into the bill's lines, so a later change to the card never alters a bill.
- GST on room rent follows the admission rule: only the bed charge of a non-ICU room above the daily limit in `vshms.config` is taxed.

## Why

The pilot hospital will move from paper admissions to the admission system gradually; billing is the first step. Reusing `Invoice` puts these bills into the day closing and the bills list from day one.

## Consequences

- These bills are not attached to an `Admission`. A stay billed this way does not appear on the bed board, and its deposits (if any were taken on paper) are not in VSHMS. Moving a hospital to the full IPD module later is a change of habit, not of data: old H bills stay as they are.
- Advances taken on paper are not deducted on the bill. If the pilot needs it, add it as a separate, append-only line.
- TODO(compliance): verify with the mentor that GST on room rent is worked out before any discount, as here.
