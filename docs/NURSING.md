# Nursing (M9): plan

Status: **plan agreed with the project owner on 05-12-2026; being built.** Items marked `TODO(compliance): verify` go to the mentor and a clinical reviewer.

Nursing works on admitted patients (docs/IPD.md). Everything here is charted against an **admission**, from the admission page and from a ward view built for a tablet on rounds.

## Decisions

- **Medication administration record (MAR).** Doctor's orders arrive in M10. Until then a nurse **transcribes** the doctor's written orders into a **drug chart**: drug, dose, route, how often, start and stop. Doses fall due from the chart, and each one is charted as given, held, refused or missed, with a reason when not given. In M10, orders entered by the doctor take the place of transcription; the MAR stays the same.
- **Early warning.** Each set of vitals gets the published **NEWS2** score (Royal College of Physicians, *National Early Warning Score (NEWS) 2*, 2017). The bands are copied from the published chart into one module, cited, and marked `TODO(compliance): verify`. The score and its risk level (low, low-medium, medium, high) are shown on the chart and the ward view. The app does not decide treatment; it flags.
- **Shifts** are set by each hospital (Settings → Nursing). No pattern is assumed: handover is not available until the shifts are set.
- **Care plans** are simple and structured: problem, goal, interventions, evaluation, typed by the nurse, with an editable list of common problems. A plan is reviewed and closed with an outcome.

## Rules

- **Append-only** (CLAUDE.md rule 2): vitals, intake/output, notes, drug-chart entries, doses and care-plan entries are never changed. A mistake is struck out by a correction row that names the original and gives a reason; the original stays visible, struck through.
- **Times** are stored in UTC and shown in Indian time, as in IPD. Charting a time more than 30 minutes ago is allowed for nurses (charting after the round is normal) but the time it was typed in is kept beside it.
- **Units.** Temperature is stored in tenths of a degree Celsius and entered in °C or °F (a hospital setting; Indian wards often use °F). Blood pressure in mmHg, SpO₂ in %, fluids in ml, blood sugar in mg/dL.
- **Permissions:** `nursing.chart` (nurse, admin) for vitals, intake/output, notes, MAR and care plans; `nursing.transcribe` (nurse, admin) for the drug chart; viewing uses `ipd.view`. Doctors can view everything; charting by doctors comes with M10.
- **Privacy:** no patient name in a URL or log, as everywhere else.

## Not in this round

Doctor's orders and progress notes (M10), device integration (out of scope for v1), high-alert and look-alike/sound-alike drug flags (they belong on the medicine master, pharmacy track), diet and kitchen.

## Pull requests (each under about 400 lines, with tests)

1. **Vitals and NEWS2 (service). Done.** `vshms.nursing.news2` (bands from RCP 2017 Chart 1, risk from Chart 2, property-tested) and `vshms.nursing.vitals`. Values outside what can be measured are refused as typing slips; temperature defaults to °F entry. Permission `nursing.chart` (nurse, admin), granted to existing roles by migration 03ba8e4952be. The vitals record (temperature, pulse, respiration, blood pressure, SpO₂, on oxygen or air, consciousness, pain score, blood sugar), corrections, the temperature-unit setting, and `vshms.nursing.news2` as pure functions with property tests. The SpO₂ scale 2 choice (for patients with hypercapnic respiratory failure) is recorded per admission with who chose it.
2. **Vitals screens. Done.** A vitals page for each admission, linked from the admission page: a tablet-first entry form (big number fields, tap buttons for air or oxygen and ACVPU), the NEWS2 badge with icon and words (never colour alone), trend panels drawn as SVG on the server (one measure per panel on a shared time axis, the NEWS2 0 band shaded, blood pressure as a range from diastolic to systolic, struck-out sets left out), the readings table with NEWS2 beside the time, striking out with a reason, and switching the SpO₂ scale with a reason. Settings → Nursing sets °C or °F (needs `admin.masters`).
3. **Intake and output. Done.** `vshms.nursing.fluids`: entries by kind (oral, IV, tube feed, blood; urine, drain, vomit, stool, other), in ml, with a note. A vomit or stool may be charted as not measured and is counted as an episode. A page for each admission shows the chart day's intake, output and balance, by kind, and moves between days. Striking out with a reason takes an entry out of the totals; the original stays. The chart day starts at 8 AM unless the hospital changes it in Settings → Nursing (migration 107ad2a32db9). One entry is at most 5,000 ml, as a typing guard.
4. **Nursing notes and shift handover. Done.** `vshms.nursing.handover`. Settings → Nursing lists the hospital's shifts (name, start, end; may run past midnight; may not overlap; removing one tombstones it). A notes and handover page for each admission: free-text notes for a moment in the stay, and one SBAR handover (situation, background, assessment, recommendation) per patient per shift, for the shift working now or the one before it. Handover is not offered until shifts are set. Notes and handovers are struck out with a reason, never changed. The bed board links each ward's handover sheet: every patient in a bed with the latest NEWS2, the chart day's intake and output, and the shift's handover, on one A4 landscape page with signature lines (migration c66b7d616a46).
5. **Drug chart and MAR.** Transcribed orders with frequency codes (OD, BD, TDS, QID, HS, SOS, STAT, every N hours) and the hospital's standard dose times (a setting); doses due, given, held, refused or missed; a stopped order stops its doses.
6. **Care plans.** Common problems list (editable), plans, evaluations and closing.
7. **The nurse's ward view.** Each patient in a bed with the latest NEWS2, vitals due, doses due or overdue, and the I/O balance; the nurse's home screen.
