# Modules: turning parts of VSHMS on and off

A hospital uses only the parts it needs. A pharmacy-only hospital turns off Reception and OPD and never sees registration, the queue or OPD billing.

| Module | Code | What it covers | Needs |
|---|---|---|---|
| Reception and OPD | `opd` | Patient registration, queue, OPD billing, print layouts | |
| Pharmacy | `pharmacy` | The pharmacy counter, sales, take-backs | `stock` |
| Stock and purchasing | `stock` | Stock overview, receive goods, purchase orders, indents | |
| IPD and wards | `ipd` | Admissions, bed board, inpatient charges and bills. Off until switched on | |
| Laboratory | `lab` | Reserved name; not built, cannot be turned on yet | |

## Pharmacy and stock only

For a hospital (or medical store) that wants only the pharmacy counter and stock management:

- **At installation:** the first-start questions ask "What VSHMS is used for here". Choosing *Pharmacy and stock only* writes `VSHMS_EDITION="pharmacy"`. When the app starts, it turns off Reception and OPD and IPD, but only if no module has ever been switched in this hospital's database (`modules.start_as`). It never undoes an administrator's choice, or one synced from another computer.
- **Later:** Settings > Modules has two one-click choices, *Whole hospital* and *Pharmacy and stock only* (`modules.apply_preset`, route `POST /settings/modules/preset`). Each one makes the needed changes in an order the rules allow, and records every switch as usual. *Whole hospital* turns Reception and OPD, Pharmacy and Stock on and leaves IPD as it is.
- **What changes on screen:** `/` opens the pharmacy counter. The toolbar shows Pharmacy counter, Receive goods and Stock in place of the patient search. The File menu offers the same jobs. Doctors and Wards and beds leave the settings menu, because the pharmacy types the prescriber's name in by hand.

## How it works

- **Where:** `/settings/modules` (permission `settings.modules`). Each change is stored in `core_module_setting` and every switch adds an append-only row to `core_module_change` (who, what, when).
- **Defaults:** a module with no saved choice is on, so an existing install behaves as before. Before the database is migrated, every built module counts as on.
- **Rules:** a module cannot be turned on without what it needs, cannot be turned off while another module that needs it is on, and the last module cannot be turned off. The message says which.
- **Effect:** a turned-off module's pages and JSON API answer 404 ("is not turned on"), its menu entries and (for OPD) the top search bar disappear, and `/` opens the first module that is on. Login is never gated. Records are kept; turning a module back on shows them again.
- **For developers:** put `dependencies=[Depends(require_module("code"))]` on a new module's router (`vshms.api.deps`) and add the module to `REGISTRY` in `vshms/core/modules.py`; the menu in `templates/base.html` needs one `{% if 'code' in modules %}` block.
- **Administrators only:** `settings.modules` is held by the `admin` role and no other default role (`ADMIN_ONLY` in `vshms/core/permissions.py`). Anyone else gets the "not allowed" page and no Modules menu item.
- **Sync:** choices sync like other settings once the sync tasks land.
