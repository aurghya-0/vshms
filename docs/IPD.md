# IPD: admission, beds and billing (M8): plan

Status: **plan agreed with the project owner on 04-12-2026; parts 1 to 7 built by 05-12-2026.** Items marked `TODO(compliance): verify` go to the mentor.

## The two ways small hospitals bill a stay

Both modes share one set of records: an **admission**, the **bed stays** (which bed, from when to when) and **charges** against the admission. They differ only in when charges are entered and when the bill is made, so reports, GST and the printed bill are the same either way.

| | Running bill (general rule) | Bill at discharge (small hospital) |
|---|---|---|
| Admission | Entered when the patient arrives | Entered on arrival **or** later on discharge day, with a past admission time (`ipd.enter_late`: admin and manager; a reason is required and the entry is audited) |
| Bed, nursing and doctor visit charges | Posted automatically each day | Worked out at discharge from the bed stays, then shown for checking |
| Medicines, consumables, procedures | Charged to the admission as given | Entered at discharge, often from the ward's paper sheet |
| Deposits | At admission and later | Optional |
| Interim bill | Yes | No |
| Final bill | At discharge: charges minus deposits, excess refunded | At discharge, all in one go |

The hospital chooses its usual mode in settings, and it can be changed for one admission. Moving a hospital from one mode to the other needs no data migration.

## Rules

- **Bed days:** a setting. The default is **calendar days**: the admission day counts; the discharge day counts only if discharge is after a cut-off hour (default 12:00, a commercial choice, not a legal value); admission and discharge on the same day = 1 day. The other choices are midnight census and 24-hour blocks with a grace period. A bed move on a given day charges that day at the higher of the two bed categories (to confirm in review).
- **Rates** come from the bed category (general, semi-private, private, ICU) and the service rate list. Daily nursing and doctor visit charges are per category.
- **GST on room rent:** non-ICU rooms above the threshold in PLAN.md (₹5,000 a day, 5%) are taxed. The threshold and rate live in configuration. `TODO(compliance): verify`.
- **Medicines** are issued from the pharmacy against the admission and appear on the IPD bill; nobody pays at the counter during the stay. The scheduled-drug rules of the pharmacy counter still apply.
- **Append-only:** a wrong charge is corrected by a reversing charge that references it. A final bill is voided and re-made, as OPD bills are.
- **Numbers:** admissions are numbered per device, e.g. `A1/26-27/00001`. IPD bills get their own series too (at most 16 characters, restarting each April). The letter is chosen in part 5, because `I` is already used for indents.
- **Discharge types:** normal, against medical advice (LAMA/DAMA), referred, absconded, death. For a death, only the type is recorded in this round.
- **Permissions:** `ipd.view` (everyone who works with inpatients), `ipd.admit` and `ipd.transfer` (reception, nurse), `ipd.discharge` (doctor), `ipd.enter_late` (manager), and later `ipd.charge`, `ipd.deposit` and `ipd.bill`. Admin holds everything. A time more than 30 minutes ago counts as late entry (`LATE_AFTER`, a workflow default). Cancelling an admission needs `ipd.enter_late`; undoing a transfer or a discharge needs `ipd.transfer` or `ipd.discharge`.
- **Beds when offline on several devices:** follow PLAN.md section 5.4 (class D): if two devices give out the same bed, both entries are kept and the bed board shows a conflict.

## Not in this round

Packages (they come with insurance, TPA and PM-JAY in M12), clinical notes and medication charts (M10), the full NABH discharge summary, and death certification. This round ends with a printed final bill and a one-page discharge slip.

## Pull requests (each under about 400 lines, with tests)

1. **Wards, rooms and beds:** masters, bed categories and rates, admin screen (`/settings/wards`). **Done.** A room is a label on the bed rather than its own record.
2. **Admit, transfer, discharge:** admission and bed-stay records, late admission entry, discharge types. **Done** (service and permissions; the screens come in part 6). Each step is an append-only row; mistakes are cancelled with a void row.
3. **Charges:** a charge row against the admission, reversals, and the bed-day calculator for all three counting rules (property tests: no day counted twice, the same-day stay rule, the 31 March to 1 April boundary). **Done.** `vshms.ipd.beddays` (pure rules), `vshms.ipd.charges` (`sync_daily_charges` adds missing daily lines and reverses ones that no longer apply; a day already charged keeps its rate), and the setting on Settings → Wards and beds. All IPD times are stored in UTC and counted in Indian dates.
4. **Deposits and refunds** against an admission. **Done.** `vshms.ipd.deposits`: deposit receipts (`D1/26-27/00001`) and refund vouchers (`V1/26-27/00001`), numbered per device and financial year, cash/UPI/card. The balance is deposits less refunds less charges, counting bed days not yet posted, so it is right in both billing modes. A refund can never exceed the credit and needs a reason. A mistaken receipt is cancelled (kept, marked void); a deposit a refund was paid from cannot be cancelled before the refund, and an admission still holding money cannot be cancelled. Screens come in part 6.
5. **Bills:** interim and final IPD bill, IPD bill series, print, GST on room rent; daily auto-posting for running-bill mode. Split in two:
   - **5a. Done.** `vshms.ipd.bills`: final bills `B1/26-27/00001` (after the discharge) and interim bills `S1/26-27/00001` (statements during the stay), each a copy of the standing charges with GST on room rent and what has been paid. A final bill locks the stay and its charges until it is cancelled with a reason; deposits and refunds stay open to settle it. GST on room rent: a non-ICU bed above `ipd_room_gst_threshold_paise` a day, at `ipd_room_gst_rate_bp`, added on top (configuration, `TODO(compliance): verify`). The deposit balance includes that GST. `post_running_bills` posts the day's charges for running bills; with no job queue yet, part 6 calls it when the bed board opens.
   - **5b. Done.** `vshms.ipd.medicines` issues medicines through the pharmacy's own `dispense` (FEFO, scheduled-drug rules and registers unchanged) and charges each batch line to the admission at MRP; unused medicines go back through `return_sale` with a credit line, in parts if needed. A medicine line is never reversed by hand. The A4 bill prints at `/ipd/bills/{id}/print` (`ipd.view`): beds used, every line by date, GST per taxed line, deposits and the balance due or to be refunded; a cancelled bill prints marked CANCELLED.
6. **Screens:** bed board, admission page with running charges, the discharge-day "enter the whole stay" screen. Split in three:
   - **6a. Done.** The IPD module is built and **off by default** (switched on under Settings, Modules, once wards and beds are set up). New permissions `ipd.charge` (nurse, billing), `ipd.deposit` (reception, billing) and `ipd.bill` (billing); refunds and cancelling receipts or bills reuse `billing.refund`; pharmacists may see the board. Bed board `/ipd` (free, occupied, out of service, and beds given out twice offline); opening it posts the day's running-bill charges. Admit `/ipd/admit`: find the patient, a free bed, the doctor, the real admission time (late entry needs `ipd.enter_late` and a reason), the billing mode, and an optional deposit, all in one transaction.
   - **6b. Done.** The admission page `/ipd/admissions/{id}` (`ipd.view`): the stay (beds and times), the account (charges, days not yet entered, room GST, deposits, refunds, balance), charges, receipts and bills. Actions, each behind its permission: move, discharge, undo either, cancel the admission; add a charge from the rate list or typed, reverse one; take a deposit, give money back, cancel a receipt; make an interim or final bill, print or cancel one.
   - **6c. Done.** Medicines on the admission page. Search the pharmacy store (showing usable stock), choose one, enter the quantity and the day given, then issue (`pharmacy.dispense`; scheduled drugs need `pharmacy.dispense_scheduled` and the prescription fields, as at the counter). Each medicine line has a Return box (`pharmacy.return`) offering only what has not come back yet.
   - **6d. Done.** Enter a past stay `/ipd/stay` (`ipd.enter_late`): patient, the admission bed and time, up to two bed moves, the discharge time and how the patient left, and why it is entered now, saved in one go by `admissions.enter_stay`. A bed only has to be free while this patient was in it, so a stay can be entered after the bed has gone to someone else. It opens the admission page, where charges and medicines are added (dated within the stay) and the final bill made. The admission page now lists the bed, nursing and visit lines the next bill will add, day by day, for checking.
7. **Discharge clearance and slip. Done.** After the discharge, the admission page lists five clearance items: final bill made and balance settled (worked out from the account; credit left over must be given back), and unused medicines returned, nursing clearance and belongings handed over (ticked with `ipd.clear`: nurse, reception, billing). The one-page A5 discharge slip (`/ipd/admissions/{id}/slip`) prints only when all are cleared; a manager (`ipd.enter_late`) can let an item go with a reason, which is printed on the slip. Clearance never blocks the discharge itself. A death discharge prints the slip with "Death" as how the patient left, and nothing more. Ticks are append-only and undone with a reason.
