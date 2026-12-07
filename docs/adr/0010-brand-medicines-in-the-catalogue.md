# 0010: Brand medicines in the shipped catalogue

Date: 07-12-2026. Status: accepted.

## Context

The medicine catalogue shipped only generics (Jan Aushadhi and NLEM, about 2,600 rows), so a
pharmacist adding "Dolo 650" typed the brand, maker and pack by hand. The project owner supplied
a brand list of 253,973 rows, 245,888 of them current, unique brands.

## Decision

- Brands go in the same table as the generics (`ref_generic_drug`), with two new columns,
  `brand` and `maker`, and source `BRAND`. Picking one fills the medicine's name with the brand
  and its generic composition with the composition. One table keeps one search box.
- The file ships gzip-compressed (`masters/data/brands.csv.gz`, about 5 MB) and is loaded on
  each computer the first time the catalogue is searched or, in the desktop program, in the
  background as the server starts. It goes in with one bulk insert (about 10 seconds), replacing
  the shipped sources' rows; a list loaded by hand under another source is kept. The table is
  reference data, not synced, so replacing rows does not touch the append-only or sync rules.
- Search matches every typed word at the start of a word, so "ls" finds "Ascoril LS" but not
  "tabLetS". It goes through an SQLite FTS5 word index (`ref_drug_index`, built into SQLite, no
  new dependency) rebuilt whenever the catalogue loads: 1 to 60 ms a search. The index is derived
  data, so it is not a model or a migration (the same migrations run on PostgreSQL, which has no
  FTS5) and `migrations/env.py` leaves it out of comparisons. Where FTS5 is missing, search
  matches a precomputed `search` column instead (about 130 ms).
- Results put brands whose own name holds every word first, then brands starting with the first
  word, then generics. On the Medicine list and opening stock, the hospital's own medicines are
  listed first, and catalogue entries it has already added are left out, so a second copy is not
  added by mistake.
- Goods received and Orders to suppliers search the catalogue too, below the hospital's own
  medicines: a pick adds the medicine to the Medicine list and the lines in one step (for people
  with `stock.masters`, pharmacy stores only). Adding by hand is a short form shown last, for the
  rare medicine that is not listed. The hospital's own medicines are found by every typed word
  in the name, composition or code, so a composition lists its brands as alternatives; the
  counter lists those in stock first.
- The catalogue loads once at a time per process, row by row in blocks of 5,000, so memory stays
  near 100 MB; searches typed meanwhile say it is still loading.
- Medicines keep their own copy of what was picked and point at the catalogue only by key
  ("PMBJP:23", "BRAND:1042"), never by row number, so reloading the catalogue cannot change or
  orphan them. An integration test upgrades an install at the pilot's revision, with medicines
  entered as opening stock, and checks every medicine, batch and stock figure is unchanged.
- Tests load the generics and five made-up brands; one slow test checks every row of the shipped
  brand file.

## Consequences

- The installer grows by about 5 MB; the database by about 60 MB once loaded.
- Compositions from the owner's two-column list stop after the second ingredient for brands with
  three or more (about 29% of two-ingredient rows), except where a full composition was supplied.
  The owner accepted this without a warning on screen (see `masters/data/SOURCE.md`).
