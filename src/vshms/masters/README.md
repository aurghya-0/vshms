# Reference datasets (task C5)

Load with `uv run vshms masters load <dataset> --file <file.csv> --source "<where from>" --licence "<terms>"`. List what is loaded with `uv run vshms masters list`. Loading is idempotent (the same file twice changes nothing) and all-or-nothing (one bad row refuses the file). The source and licence are required and stored with the data.

**Only the medicine catalogue is committed to this repository** (government generic lists, see below). The other datasets must be downloaded by the person setting up the hospital, after the licence has been checked. Until then only the 4-row synthetic sample (`samples/pincodes_sample.csv`, `vshms masters load sample-pincodes`) exists, for development.

| Dataset | Columns | Where to get it | Licence status |
|---|---|---|---|
| `pincodes` | `pin, office, district, state` | India Post's PIN code directory on data.gov.in | **TODO(compliance): verify** the licence on the dataset page and record it here before loading real data |
| `drugs` | `name, form` (optional `strength, category, source, code, unit, pack_size, pack`) | **Shipped with the app** in `data/drugs.csv` (Jan Aushadhi list till 31-12-2025 and NLEM 2022) and loaded automatically the first time the catalogue is searched | Redistribution with attribution confirmed by the owner on 05-12-2026; see [data/SOURCE.md](data/SOURCE.md). A file loaded by hand adds to it |
| `labtests` | `code, name` (optional `specimen, unit, sex, age_min_days, age_max_days, ref_low, ref_high, reviewed_by`) | A starter list compiled by the hospital | Reference ranges are clinical content: **a doctor must review them** and put their name in `reviewed_by`. A row with no `reviewed_by` loads but is treated as unreviewed and must not be offered for use |

ICD-10 is not included: its licence terms are not yet confirmed.

Files are UTF-8 CSV with a header row (a byte-order mark from Excel is fine). `sex` is `A` (any), `M` or `F`; ages are in days.
