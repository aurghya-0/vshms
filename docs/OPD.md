# OPD consultation and e-prescription (PLAN M2/M3)

The doctor's side of an OPD visit: triage vitals, the consultation, the prescription and its
printout, and the pharmacy dispensing against it. Registration, the token queue and OPD billing
already exist. Phase 1 exit: a pilot clinic runs one full week of OPD with no paper.

## Owner's decisions (05-12-2026)

- **Who enters:** the doctor, or an assistant on a named doctor's behalf. The record keeps both
  (doctor and entered-by); only the doctor's name, qualification and registration number print.
- **Diagnosis:** free text, with each doctor's frequent diagnoses offered as quick picks. ICD-10
  coding comes later (it needs a licensed code list; Phase 2 MCCD and IPD reports need it).
- **Triage vitals:** BP, pulse, temperature, SpO2, weight and optional height (BMI shown), by
  reception or a nurse. All optional: a missing value never blocks the queue. No NEWS2 in OPD.
- **Printout language:** drug names in English; how to take each one in English and in the
  patient's language (Hindi, Bengali or Marathi), chosen per patient.
- **Deferred until after the pilot week:** appointments, multiple tariffs, a print-template
  designer.

## Records

All clinical records here are append-only (CLAUDE.md rule 2).

| Record | Table | Notes |
|---|---|---|
| Triage vitals | `opd_triage` | One set per visit is usual; a correction adds a new set that replaces the earlier one on screen, which stays in history |
| Consultation | `opd_consult` | Complaints, findings, diagnosis, advice, follow-up date, doctor, entered by. Signing it is what the doctor does; a change after signing is a new version (`supersedes_id`), and the printout says which version it is |
| Prescription line | `opd_rx_line` | Belongs to one consultation version: generic name (always), brand or stock item (optional), strength and form, dose, frequency, duration, food timing, route, quantity, free-text instructions |

- **Generic first:** the generic name is printed first and always; a brand is optional and printed
  after it.
- **Dose shorthand:** `1-0-1`, `1-1-1`, `0-0-1`, `OD`, `BD`, `TDS`, `QID`, `HS`, `SOS`, `STAT`, with
  `x5d` / `x2w` for duration and `AF` / `BF` for after or before food. The shorthand expands into
  plain words on screen and on the printout; what the doctor typed is kept as well.
- **Allergy warning:** if a drug's name or composition matches the patient's recorded allergy text,
  the doctor sees a warning before signing. It never blocks: the doctor decides.
- **Patient language:** a new `language` field on the patient (empty means English only).
- **Translated instructions need a check:** the Hindi, Bengali and Marathi pieces ("morning", "after food", "for %(n)d days" ...) were written by the developer. A native-speaking clinician checks them before the pilot. TODO(compliance): verify.

## Permissions

- `opd.triage` (new): enter triage vitals. Default roles: reception, nurse, administrator.
- `opd.consult` (new): write and sign consultations and prescriptions. Default roles: doctor,
  administrator. A user who is not linked to a doctor must choose the doctor they write for.
- Existing roles get these through the migration, as `nursing.chart` did (a grant an
  administrator removed stays removed).

## Parts

Each part is small, tested, and merged after the full check.

1. **Done (05-12-2026). Records and rules** (no screens; `opd/consult.py`, `prescriptions/shorthand.py`): the three tables, the patient's language, the two
   permissions, dose shorthand parsing and expansion (English and the three languages), versioning
   and the allergy match. Services take a `Session`.
2. **Done (08-12-2026). Triage** from the queue (`ui/triage_routes.py`): a Vitals button on each waiting patient for anyone with `opd.triage`; the newest set shows under the name in the queue. The temperature uses the hospital unit set for the wards.
3. **The doctor's screen.** *Done (08-12-2026), first half* (`ui/doctor_routes.py`): Doctor's
   queue in the menu for `opd.consult`. A doctor signed in sees their own queue (Staff links the
   person to their doctor record); an assistant picks the doctor and the consultation is saved
   in that doctor's name with the assistant as the typist. Call in marks the token "with
   doctor". The form: complaints, findings, diagnosis with the doctor's frequent diagnoses as
   quick picks, medicine rows (the generic box suggests generic names from the hospital's
   medicines and the catalogue, so typing a brand offers its composition), dose shorthand,
   advice and a follow-up date. A medicine matching the allergy on record asks once before
   signing; it never blocks. The allergy shows in the title bar at every width. Signing (F5)
   moves the token on to billing, or straight to done when the visit was billed before the
   doctor saw the patient. *Second half done (08-12-2026):* "Repeat last prescription" fills
   the medicine rows from the patient's last prescription (quantities worked out again from
   the doses; nothing saved until signing). "Change this consultation" opens the signed one in
   the form; saving needs a reason and makes a new version, the signed one stays as it was.
4. **The printout.** *Done (08-12-2026)* (`print/rx_a5.html`, Alt+P on a signed visit): A5 with
   the letterhead (or room for a pre-printed one), patient, vitals and allergy, complaints,
   findings and diagnosis, then each medicine with the generic name in bold and the brand under
   it, how to take it in English and, below, in the patient's language, the doctor's own
   instructions, advice and "Come again on" the follow-up date. The doctor's name,
   qualification and registration number (with the council) sign it off; the preview warns when
   the registration number is missing. The language is chosen on the preview ("Instructions
   also in": English only, हिन्दी, বাংলা, मराठी) by reception or the doctor and kept on the
   patient (audited). A reprint is the newest version, with "Version N" in the footer.
5. **Pharmacy against a prescription.** *Done (08-12-2026)* (`pharmacy/from_rx.py`): Pharmacy →
   Prescriptions (F9 on the counter) lists the day's signed prescriptions; "Fill the sale" puts a
   shelf medicine on the counter for each line: the item the doctor picked, else the brand
   written, else the generic, preferring what is in stock now, with the prescribed quantity.
   Above the sale the prescription shows what was written, how to take it, what was filled and
   what is not on the shelf, with the patient's allergy. The patient, doctor, registration
   number and reference ("OPD <token> <date>") fill the register for scheduled drugs. The
   pharmacist changes brands and quantities as on any sale; batches go earliest expiry first.
   A sale against a prescription is audited against its first version, so the list marks it
   Given, the counter warns before giving again, and the sale page names the prescription.
6. **Follow-up visits.** *Done (08-12-2026)* (`opd/revisit.py`): the owner's rule is a free
   revisit within a number of days an administrator sets (Settings → Modules → Free revisits;
   0, the default, charges every visit), counted from the patient's last paid consultation with
   the same doctor: a bill, not cancelled, with the `consult` tariff line charged for a token
   with that doctor. The OPD bill for such a token carries the consultation at ₹0, named
   "(free revisit)", so the visit is still numbered and on record; the rule is worked out on the
   server, never taken from the form. The queue marks "Follow-up · asked for <date>" when the
   last consultation gave a follow-up date, and "Free revisit"; Home lists who is "Due back
   today" without a token yet.
