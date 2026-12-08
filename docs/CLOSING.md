# Day-end closing and reports (PLAN M4, M6)

Closing the day's takings on each counter computer, and the Phase 1 reports.

## Owner's decisions (06-12-2026)

- **One closing per computer per day.** Whoever is at a computer closes everything taken on it
  that day. A manager sees every computer's closing for a day.
- **Total cash only.** The cashier enters the cash counted; a shortfall or excess is recorded
  with a reason. UPI and card are shown as totals to tally against the UPI app and card machine.
- **The pharmacy counter is left out.** Counter sales record stock, not payments, so pharmacy
  cash is counted separately on paper.
- **Export:** CSV files (they open in Excel) and print, or "Save as PDF" from the print dialog.

## Changed the same day: the day ends at 10 pm and closes itself

- **The hospital's day runs from 10 pm to 10 pm**, not midnight to midnight. The time is a
  setting (Settings → Modules → Closing the day), noon to midnight, default 22:00. The day dated
  D runs from that time on D-1 to that time on D. Bill dates and the financial year stay on
  calendar dates; only closing uses this day.
- **Each computer closes its day by itself** when the day ends: its cash, UPI and card totals,
  with no cash count (`automatic`; the counted cash and difference are 0 and mean nothing). A
  computer that was off then closes the missed days when it next starts (up to 400 days back).
  Days with no money taken on that computer get no closing.
- **Manual closing with cash count** is a switch in the same place, off by default. When it is
  on, the person at each computer closes the day by hand, counting the cash and giving a reason
  for any difference (the rules above), and the computer stops closing by itself so it can never
  overwrite a count. A day closed by hand is never closed again by the computer.

## What a computer's takings are

Money entries recorded on that computer (their `device_id`) during the hospital's day (IST,
ending at the set time, 10 pm unless changed):

| Entry | Sign |
|---|---|
| OPD bill payment | + |
| OPD bill cancelled that day: its payments are given back, in the mode they were paid | − |
| IPD deposit | + |
| IPD refund voucher | − |
| IPD receipt cancelled that day: the reverse of the receipt | − for a deposit, + for a refund |

A bill or receipt cancelled on a later day counts on the day it was cancelled, and on the
computer that cancelled it, because that is when and where the money went back.

## Records

| Record | Table | Notes |
|---|---|---|
| Day closing | `billing_day_closing` | Append-only. The day, cash/UPI/card expected and the number of entries (copied in when closed), cash counted, the difference and its reason, who closed and when, and `automatic` for a closing the computer made (closed by "system") |
| Closing setting | `billing_closing_policy` | One row (fixed id), edited in place and audited: when the day ends (`day_ends_min`, 720–1440) and `manual` |

- **Closing again:** money taken after closing (a late patient), or a recount, is handled by
  closing the same day again with a reason. The new row `supersedes` the old one, which stays.
  The screen shows a closed day as out of date when the takings have changed since.
- **A day can be closed later** (yesterday forgotten), but not before it has begun.
- `billing.close` (new): reception, billing and administrator by default; the migration grants
  it to existing roles, and a grant an administrator removed stays removed.

## Parts

1. **Done (06-12-2026). Records and rules** (`billing/closing.py`, no screens): the takings, the
   closing table, closing again, the permission.
2. **Done (07-12-2026, part 2a). The 10 pm day and closing by itself:** the setting, the
   background loop (`billing/closing_runner.py`, once a minute), the catch-up of missed days.
   **Done (07-12-2026, part 2b). The closing screen** (`/billing/closing`, `billing.close`;
   "Close the day" in the menu): this computer's entries for a day with totals by mode, its
   closing (automatic: "no cash was counted"; by hand: who, the count, the difference and
   reason), a note when money moved after closing, and the slip on 80 mm or A4. With manual
   closing, the cash count form, and a reminder of ended days left open on this screen and the
   home screen. The manager's view of every computer moves to part 3, with `reports.view`.
3. **Reports** (`reports.view`, new: manager, billing, administrator), each with a date range,
   CSV and print:
   - every computer's closing for a day (the manager's view);
   - collections by day, mode, computer and source (OPD, IPD);
   - daily census: OPD visits (new and repeat), admissions, discharges, beds occupied;
   - doctor-wise revenue (OPD bills by doctor; IPD charges by admitting doctor);
   - pharmacy sales value and stock (from stock movements at MRP; no payments);
   - outstanding dues: OPD bills not fully paid, IPD balances still owed.

   **Done (08-12-2026, part 3, except pharmacy).** `/reports` ("Reports" in the menu, letter V),
   one tab per report, `vshms.reports.services` underneath; migration b8d41f6c2e09 grants
   `reports.view` to existing manager, billing and administrator roles (a grant removed by hand
   stays removed). Decisions taken while building it:
   - Closings and collections use the hospital's day (ends at the closing time); the census and
     doctor-wise revenue use calendar days in Indian time, like bill dates; dues are as of now.
   - Collections put money given back (a cancelled bill or receipt) on the day and computer that
     gave it back. Tariff-card IPD bills show as "IPD bills", apart from OPD bills.
   - The census counts a token as an OPD visit, and a "first visit" when it is the patient's
     earliest token. Stays in a bed and tariff-card stays (bill not cancelled) both count as
     admissions; "in hospital" is counted at midnight.
   - Doctor-wise revenue is billed, not collected: OPD and tariff-card bills by their date and the
     doctor named on them (net of discount, cancelled bills left out); charges on stays in a bed
     by the day they are for, under the admitting doctor.
   - Dues: bills paid less than their net amount, and stays in a bed whose charges (including
     days not yet posted and room GST) exceed the deposits kept.
   - At most a year per report. CSV files have plain figures (no lakh commas) and a BOM so Excel
     reads Indian scripts; the printout is A4 landscape.
   - Pharmacy sales stays with the pharmacy daily report, next in the work order.

   **Pharmacy reports (08-12-2026).** Five more tabs on `/reports`, shown while the pharmacy is
   switched on, to `reports.view` and to whoever may dispense scheduled drugs (pharmacists, who
   see only these tabs). Owner's choices:
   - Calendar days in Indian time, like the register, not the 10 pm closing day.
   - Pharmacy sales by day: counter sales, sales, returns and net at the MRP each sale was made
     at, lines sold with no MRP, and medicines charged to inpatients kept in their own column
     (they are paid on the IPD bill, not at the counter). Voided sales and returns are left out.
   - Sales by medicine: units and money sold, returned and net, counter and inpatients together.
   - Schedule H1, Schedule X and narcotics (NDPS) registers for the days chosen, each in its own
     tab. Every read (screen, CSV, print) is audited as `pharmacy.register_read` with the
     schedule, because the registers hold patients' names and addresses. The narcotics register
     also shows who countersigned each line (as typed at the counter). The narcotics stock book
     (opening, received, given out, wasted, closing for each drug) is not built yet (owner's
     decision, 08-12-2026). TODO(compliance): verify the register columns against rule 65 of the
     Drugs and Cosmetics Rules 1945 and the NDPS Rules.

## Cancelling an OPD bill (owner's decision, 08-12-2026)

A wrong or partly undone OPD bill is cancelled whole, with a reason, and the counter makes a new
bill for what was done. There are no part refunds. On the bill screen, Alt+X (Cancel this bill)
needs `billing.refund` and asks for a reason; the bill stays as it was, with an `InvoiceVoid` row
and an `invoice.voided` audit event. Its payments count as money given back on the day it was
cancelled (`opd_cancel` above). A reprint of the A4 bill or the receipt shows CANCELLED and the
reason; no separate refund slip is printed.
