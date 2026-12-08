# 0012: Importing the hospital's patient list

Date: 08-12-2026. Status: accepted.

## Context

A hospital starting on VSHMS already has patients: in a register, a spreadsheet or another
program. Re-typing them at the desk one by one is slow, and their old numbers are on the cards
and files patients bring back.

## Decision

The project owner's choices (08-12-2026):

- **Settings → Import patients** reads a CSV or an Excel (.xlsx) file, first sheet, one row per
  patient. It needs `admin.masters` and `patient.register`. As with opening stock, the check runs
  the import and rolls it back, so it shows exactly what the import will do.
- **Excel** is read with [openpyxl](https://pypi.org/project/openpyxl/) (owner approved the
  dependency): pure Python, MIT licence, the standard library for .xlsx, Windows wheels. It reads
  cell values only (`data_only`, read-only mode); formulas and macros are never run. Files over
  5 MB or 20,000 rows are refused.
- **Numbers:** every row gets a normal VSHMS UHID (rule 5). The hospital's old number goes in a
  new column, `patient.old_number`, shown on the patient's page; the search box finds a patient
  by the whole old number.
- **Repeats:** a row with the same mobile and the same name (ignoring case and spaces) as a
  patient already in VSHMS, or an earlier row, is skipped and says which UHID it matches. The
  same mobile with a different name is added, because families share one phone. Importing the
  same file twice adds nothing.
- **Consent:** imported patients have no consent recorded (`consent_at` empty). Their page shows
  "Consent not taken" and a Record consent button (`patient.register`), which asks first and is
  audited as `patient.consent_recorded`.
- **Privacy:** an Aadhaar column is never read (full Aadhaar numbers must not be stored). The
  audit entry `patient.list_imported` holds the file name and counts only; each new patient also
  gets the usual `patient.registered` entry.

## Consequences

- One new runtime dependency (openpyxl).
- A row without a 10-digit mobile number, a sex, or a date of birth or age is refused, as at the
  desk. Old registers that lack mobile numbers need them filled in, or those patients registered
  at the desk when they come.
