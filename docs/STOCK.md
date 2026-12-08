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
| Purchase orders | `src/vshms/stock/purchasing.py` | Raise, approve, cancel, close; receive goods against an order; on-order and reorder suggestions |
| Indents | `src/vshms/stock/indents.py` | A department requests stock; approve, reject, cancel, close; FEFO issue against the indent |
| Opening stock | `src/vshms/stock/opening.py` | Load the stock already on the shelves from a CSV file: new medicines from the file, one `OPENING` movement per batch |
| Dispensing and registers | `src/vshms/pharmacy/` | Sales against a prescription or over the counter, returns, H1/X/NDPS registers |
| Append-only guard | `src/vshms/core/append_only.py` | A flush that edits or deletes a protected row raises `AppendOnlyError` |

## Rules the code keeps

- **Stock on hand is never stored.** It is the sum of `StockMovement.quantity` (signed), so two devices selling the same batch offline merge correctly.
- **Movements, GRNs and register lines are append-only.** A mistake is corrected with `void_movement`, which adds a reversing row pointing at the original.
- **FEFO:** earliest expiry first; a batch is usable on its expiry date and not the day after. Expired stock is never picked and does not count towards reorder levels.
- **Locally, stock cannot go negative.** Each removal locks the batch rows (`FOR UPDATE` on PostgreSQL) and checks the total after writing; two sessions selling the last unit cannot both succeed.
- **Quantities are whole base units** (tablets, ml, pieces). **Money is integer paise per pack** (the printed MRP); loose-unit prices are derived exactly and rounded half-up.
- **Optional prices (owner's decision, 06-12-2026):** a batch may have no MRP (stored as 0), whether received, entered as opening stock or imported. Such a batch is dispensed at the counter with no amount; the counter and the sale page show "–", and the total covers only priced lines. The item's GST rate is needed only when a priced batch is sold. An inpatient issue (`ipd.medicines.issue`, which passes `priced_only=True`) refuses an unpriced batch, so an IPD bill never carries a hidden ₹0 medicine. **Set MRP** on the stock card (`stock.masters`, `services.set_batch_mrp`) gives a batch its MRP or corrects it (a correction needs a reason), and it is audited as `stock.batch_mrp_set`. A later delivery that carries an MRP also sets it on an unpriced batch. Each sale stores the MRP it was sold at (`StockMovement.mrp_paise`), so a later price never changes a past sale; sales made before that column existed read the batch's MRP, which could not change then.
- **GRN numbers** look like `G1/26-27/00012`: device code, financial year (April–March), sequence; at most 16 characters.
- **Dispensing:** over-the-counter only for unscheduled drugs. Schedule H, H1, X and NDPS need a named patient, the prescriber's name and registration number, and a prescription reference. H1, X and NDPS also write a register line in the same transaction as the sale. NDPS needs a second signer who is a different person.
- **Purchase orders and indents are append-only too.** Lines never change; the status is worked out from events (approved, rejected, cancelled, closed) and from what was received or issued. Change of mind = cancel and raise a new one.
- **Receiving against an order:** only an approved, open order for the same store and supplier; every item must be on it; paid quantity cannot exceed what is still due (free-scheme units do not count). Part deliveries are fine; close the order to stop waiting for the rest.
- **Indent issues are ordinary FEFO `ISSUE` movements** whose reference names the indent line, so voiding an issue puts the quantity back on the indent. Nothing can be issued beyond what the indent still needs.
- **Numbers:** `G…` goods received, `P…` purchase order, `I…` indent; each is `<letter><device>/<financial year>/<sequence>`.
- **Callers commit.** Services flush; the route (or test) commits, so a sale and its register lines land together or not at all. On `StockError`, roll the session back.
- Time is passed in (`today`, `now`), never read inside a service.

## JSON API

Routers: `src/vshms/stock/routes.py` (`/api/stock/...`) and `src/vshms/pharmacy/routes.py` (`/api/pharmacy/...`). With `VSHMS_DEBUG=true` the interactive docs are at `/api/docs`. Prices are integer paise, quantities whole base units, dates ISO 8601.

- **Closed by default.** Every route needs a permission through `require("code")` (`src/vshms/core/permissions.py`). No authenticator is installed until task B3, so every route answers 401. B3 sets `app.state.authenticate`; tests install their own.
- **Permission codes used:** `stock.view`, `stock.masters`, `stock.receive`, `stock.issue`, `stock.adjust`, `stock.void`, `purchasing.order`, `purchasing.approve`, `indent.request`, `indent.approve`, `indent.issue`, `pharmacy.dispense`, `pharmacy.return`. B2 maps them to roles.
- **Errors:** a refused request is 422 (`StockError`) or 409 when there is not enough stock; unknown order or indent ids are 404. A refused request writes nothing.
- **Dates:** "today" is the calendar date in India (UTC+05:30), so the financial year turns at local midnight. `Settings.device_code` (`VSHMS_DEVICE_CODE`, default `1`) is part of every document number.
- **The database is not migrated at start-up.** Run `uv run alembic upgrade head` before using the API.

## Screens

Server-rendered pages (Jinja2 + HTMX) in `src/vshms/ui/{pharmacy,stock,orders}_routes.py`, templates under `templates/pharmacy/` and `templates/stock/`. They call the same services as the JSON API, so every rule above applies to both.

| Screen | Path | Permission |
|---|---|---|
| Pharmacy counter, sale, take back | `/pharmacy`, `/pharmacy/sales/{id}` | `pharmacy.dispense`, `pharmacy.return` |
| Stock overview (all, low, near expiry, expired) | `/stock` | `stock.view` |
| Batch stock card: count, write off, move, void | `/stock/batches/{id}` | `stock.adjust`, `stock.issue`, `stock.void` |
| Receive goods (optionally against an order) | `/stock/receive`, `/stock/grns/{id}` | `stock.receive` |
| Purchase orders | `/stock/orders`, `/stock/orders/new`, `/stock/orders/{id}` | `purchasing.order`, `purchasing.approve` |
| Indents and issuing | `/stock/indents`, `/stock/indents/new`, `/stock/indents/{id}` | `indent.request`, `indent.approve`, `indent.issue` |
| Opening stock, one batch at a time (sidebar: Opening stock) | `/stock/opening/enter` | `stock.masters` and `stock.adjust` (pharmacist and administrator by default) |
| Import opening stock from a CSV file | `/stock/opening` (linked from Medicines and suppliers) | `stock.masters` and `stock.adjust` |

- **Typing conventions:** deliveries and orders are typed in packs, indents and the counter in loose units; expiry is typed as printed on the pack (`03/27` is the last day of March 2027). Amounts take rupees (`1,250.50`).
- **Permissions are a stand-in until B3.** `create_app` gives the signed-in demo user every stock permission (`app.state.ui_permissions`). Tests set a smaller set to check the "not allowed" page. The JSON API stays closed.
- **Opening stock** (owner's decisions, 05-12-2026): one CSV row per batch; the file is checked first (the import runs and is rolled back, so the check shows exactly what will happen), then imported. A medicine not in VSHMS is created from the row, matched by item code, then by exact name. `quantity` is loose units. Every row is an `OPENING` movement (not a receipt or a stock count) with reference `opening:<id>` and one `stock.opening_imported` audit entry. A batch that already has any movement in the store is refused, so importing the same file again adds only rows that were refused before. A wrong opening line is voided like any other movement. The sample file is at `/stock/opening/sample.csv`.
- **Opening stock typed in** (`/stock/opening/enter`): search finds medicines already in VSHMS (names starting with what was typed first), then the medicine catalogue. A catalogue pick fills the new medicine's composition, unit and pack size, and the medicine and its stock are saved in one step (`opening.enter_line`, one `stock.opening_entered` audit entry each). Same rules as a file row, including the refusal of a batch already in the store.
- **Try it with sample stock:** `uv run alembic upgrade head`, then `uv run python -m vshms.stock.demo_seed`. It creates a pharmacy, a general store, two suppliers and 22 invented items that show every alert. It does nothing if stores already exist. Prices are illustrative, not a price list.
- **Registers:** Reports → Schedule H1, Schedule X and Narcotics (NDPS) register tabs; every read is audited (docs/CLOSING.md). The narcotics stock book is not built yet.
- **Not on screen yet:** a printed pharmacy invoice, barcode scanning by camera (a scanner that types works in the search box).

## Not done yet (needs other tracks)

- Real sign-in and roles (B2, B3).
- The narcotics second signer is typed at the counter (a name) or supplied by the caller; it is not authenticated (needs the PIN switch from B3).
- Outbox, HLC stamping and `site_id`/`device_id` on rows (sync tasks A1–A3). `SyncBase` holds the columns with default values until then.
- Audit entries (A2) for register reads and stock adjustments.
- A supplier ledger and payments, and purchase returns against an order.
- A separate approval limit or a rule that the approver is not the creator (a policy decision for the hospital).
- GST rates, HSN codes and the schedule-to-prescription rule are data or marked `TODO(compliance): verify`; nothing statutory is hard-coded.
