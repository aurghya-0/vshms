# Medicine catalogue (`drugs.csv`): sources and licence

The catalogue holds government generic medicines to pick from when adding a medicine to stock. It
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
