# Stock and pharmacy backend

Services, models and one migration for the hospital general store and the pharmacy. There is no
screen or HTTP route yet: routes need `require("...")` permissions from task B2, and screens
follow in Phase 1.

## How it fits together

| Piece | Where | What it does |
|---|---|---|
| Models | `src/vshms/stock/models.py` | `Store`, `Supplier`, `Item`, `Batch`, `StockMovement`, `Grn`, `GrnLine` |
| Ledger and receiving | `src/vshms/stock/services.py` | GRN posting, FEFO drawing, issue, return, transfer, stocktake, write-off, void |
| Questions | `src/vshms/stock/queries.py` | On hand, per-batch stock, near expiry, expired, reorder, valuation, stock card |
| Dispensing and registers | `src/vshms/pharmacy/` | Sales against a prescription or over the counter, returns, H1/X/NDPS registers |
| Append-only guard | `src/vshms/core/append_only.py` | A flush that edits or deletes a protected row raises `AppendOnlyError` |

## Rules the code keeps

- **Stock on hand is never stored.** It is the sum of `StockMovement.quantity` (signed), so two devices selling the same batch offline merge correctly.
- **Movements, GRNs and register lines are append-only.** A mistake is corrected with `void_movement`, which adds a reversing row pointing at the original.
- **FEFO:** earliest expiry first; a batch is usable on its expiry date and not the day after. Expired stock is never picked and does not count towards reorder levels.
- **Locally, stock cannot go negative.** Each removal locks the batch rows (`FOR UPDATE` on PostgreSQL) and checks the total after writing; two sessions selling the last unit cannot both succeed.
- **Quantities are whole base units** (tablets, ml, pieces). **Money is integer paise per pack** (the printed MRP); loose-unit prices are derived exactly and rounded half-up.
- **GRN numbers** look like `G1/26-27/00012`: device code, financial year (April–March), sequence; at most 16 characters.
- **Dispensing:** over-the-counter only for unscheduled drugs. Schedule H, H1, X and NDPS need a named patient, the prescriber's name and registration number, and a prescription reference. H1, X and NDPS also write a register line in the same transaction as the sale. NDPS needs a second signer who is a different person.
- **Callers commit.** Services flush; the route (or test) commits, so a sale and its register lines land together or not at all. On `StockError`, roll the session back.
- Time is passed in (`today`, `now`), never read inside a service.

## Not done yet (needs other tracks)

- HTTP routes and screens (permissions B2, UI B6).
- Outbox, HLC stamping and `site_id`/`device_id` on rows (sync tasks A1–A3). `SyncBase` holds the columns with default values until then.
- Audit entries (A2) for register reads and stock adjustments.
- Purchase orders, indents and a supplier ledger.
- GST rates, HSN codes and the schedule-to-prescription rule are data or marked `TODO(compliance): verify`; nothing statutory is hard-coded.
