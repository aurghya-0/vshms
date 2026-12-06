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

## What a computer's takings are

Money entries recorded on that computer (their `device_id`) during the hospital's day (IST,
midnight to midnight):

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
| Day closing | `billing_day_closing` | Append-only. The day, cash/UPI/card expected and the number of entries (copied in when closed), cash counted, the difference and its reason, who closed and when |

- **Closing again:** money taken after closing (a late patient), or a recount, is handled by
  closing the same day again with a reason. The new row `supersedes` the old one, which stays.
  The screen shows a closed day as out of date when the takings have changed since.
- **A day can be closed later** (yesterday forgotten), but not before it has begun.
- `billing.close` (new): reception, billing and administrator by default; the migration grants
  it to existing roles, and a grant an administrator removed stays removed.

## Parts

1. **Done (06-12-2026). Records and rules** (`billing/closing.py`, no screens): the takings, the
   closing table, closing again, the permission.
2. **The closing screen:** today's entries on this computer with totals by mode, the cash
   counted, the difference and reason; the printed closing slip (80 mm and A4); the manager's
   view of every computer's closing for a day.
3. **Reports** (`reports.view`, new: manager, billing, administrator), each with a date range,
   CSV and print:
   - collections by day, mode, computer and source (OPD, IPD);
   - daily census: OPD visits (new and repeat), admissions, discharges, beds occupied;
   - doctor-wise revenue (OPD bills by doctor; IPD charges by admitting doctor);
   - pharmacy sales value and stock (from stock movements at MRP; no payments);
   - outstanding dues: OPD bills not fully paid, IPD balances still owed.
