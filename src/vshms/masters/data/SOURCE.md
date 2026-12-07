# Medicine catalogue (`drugs.csv`, `brands.csv.gz`): sources and licence

The catalogue holds government generic medicines (`drugs.csv`) and branded medicines
(`brands.csv.gz`) to pick from when adding a medicine to stock. It
never supplies MRP, HSN code, GST rate or drug schedule: the hospital sets MRP when stock is
received, and the pharmacist sets the legal values on each medicine.

## Sources

| `source` column | Publication | Edition | Rows |
|---|---|---|---|
| `PMBJP` | Pradhan Mantri Bhartiya Janaushadhi Pariyojana: "The list of 2110 generic medicines under PMBJP till 31.12.2025", annexure to a Press Information Bureau release. <https://static.pib.gov.in/WriteReadData/specificdocs/documents/2026/feb/doc202626781701.pdf> | Up to 31-12-2025 (published February 2026) | 2,111 (the 2,110 numbered generics plus the insulin pen listed out of order) |
| `NLEM 2022` | National List of Essential Medicines 2022, Ministry of Health and Family Welfare. <https://qps.nhsrcindia.org/sites/default/files/2022-09/nlem2022.pdf> | 2022 | 468 (NLEM medicine, form and strength rows not already in the PMBJP list) |

`code` is the PMBJP drug code, or the NLEM section number (empty for the few NLEM rows listed
without one).

## Licence

Both are Government of India publications. The project owner confirmed on 05-12-2026 that they may
be redistributed inside VSHMS with attribution. This file is that attribution.

## How the file was made

Both PDFs were converted once to text with throwaway scripts (not part of the app, no new
dependency). Forms were normalised (for example "Tabelts" to "Tablet"), pack size taken from the
"10's" style pack text where there is one, and NLEM rows dropped when the same medicine, form and
strengths were already in the PMBJP list. NLEM forms written with a bracket ("Inhalation
(MDI/DPI)", "Tablet (Sub-lingual)", "Injection (Long acting)") were turned into plain form names,
the three kinds of amphotericin B injection are told apart in the strength, and the five
artesunate + sulphadoxine-pyrimethamine combi packs were copied by hand. A medicine NLEM lists under two
sections (paracetamol is under three) appears once, with the first section's number. 35 PMBJP rows had no form the scripts could read: 13
medicines were given theirs by hand (suppositories, sanitisers, drops and others), and the rest,
mostly food and wellness products such as malt foods and honey, have the form "Other". Names are
kept as published, typing slips included.

To update: replace `drugs.csv` with the same columns
(`source,code,name,form,strength,unit,pack_size,pack`) and update this file. Every device reloads
the catalogue the next time it is searched, because the file's checksum changes. Medicines already
added to stock are not changed.


# Brand list (`brands.csv.gz`)

| `source` column | Where it came from | Rows |
|---|---|---|
| `BRAND` | A brand medicine list supplied by the project owner on 07-12-2026 (two CSV files with `id, name, Is_discontinued, manufacturer_name, pack_size_label, short_composition1, short_composition2`, and an earlier upload of the same list with a single `salt_composition` column, filled for some rows) | 245,888 |

`code` is the id in the owner's list; `brand` and `maker` are its `name` and
`manufacturer_name`.

## Licence

The project owner stated on 07-12-2026 that the list is their own compilation and that its
redistribution inside VSHMS raises no licensing issue. Noted at the time, and kept on record: the
list's size (253,973 rows) and columns match the public Kaggle dataset "A-Z medicine dataset of
India", which was collected from 1mg. The owner kept their decision.

## How the file was made

A throwaway script (not part of the app) read the owner's files and:

- left out the 7,905 rows marked discontinued and 180 repeats (the same brand, maker and pack,
  including packs written two ways, such as "strip of 10 tablet" and "strip of 10 tablets");
- took the composition from the earlier upload's `salt_composition` where it was filled (6,840
  brands), and otherwise joined `short_composition1` and `short_composition2` with " + ";
- read the pack from `pack_size_label` ("strip of 10 tablets", "bottle of 100 ml Syrup") the
  way `drugs.csv` records packs: counted pieces as the unit with the count as the pack size
  (tablet, 10, "10's"); a bottle, vial or tube as the unit, one to a pack, with its contents as
  the pack ("100 ml"); the form from the words after it ("Tablet SR", "Oral Suspension").

**Known limit, accepted by the owner:** `short_composition1` and `short_composition2` hold at
most two ingredients, so a brand with three or more, and no full composition in the earlier
upload, shows only its first two. Checked against the 7,488 rows that had a full composition,
about 29% of two-ingredient rows were cut short this way (for example a cough syrup missing its
third ingredient). The owner chose to ship them without a warning. The pharmacist confirms the
composition against the pack when adding the medicine.

To update: rebuild `brands.csv.gz` with the same columns
(`source,code,name,form,strength,unit,pack_size,pack,brand,maker`), written with gzip's time
stamp set to 0 so the same rows give the same file, and update this section.
