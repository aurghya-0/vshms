# Modules: turning parts of VSHMS on and off

A hospital uses only the parts it needs. A pharmacy-only hospital turns off Reception and OPD and never sees registration, the queue or OPD billing.

| Module | Code | What it covers | Needs |
|---|---|---|---|
| Reception and OPD | `opd` | Patient registration, queue, OPD billing, print layouts | |
| Pharmacy | `pharmacy` | The pharmacy counter, sales, take-backs | `stock` |
| Stock and purchasing | `stock` | Stock overview, receive goods, purchase orders, indents | |
| IPD and wards, Laboratory | `ipd`, `lab` | Reserved names; not built, cannot be turned on yet | |

## How it works

- **Where:** `/settings/modules` (permission `settings.modules`). Each change is stored in `core_module_setting` and every switch adds an append-only row to `core_module_change` (who, what, when).
- **Defaults:** a module with no saved choice is on, so an existing install behaves as before. Before the database is migrated, every built module counts as on.
- **Rules:** a module cannot be turned on without what it needs, cannot be turned off while another module that needs it is on, and the last module cannot be turned off. The message says which.
- **Effect:** a turned-off module's pages and JSON API answer 404 ("is not turned on"), its menu entries and (for OPD) the top search bar disappear, and `/` opens the first module that is on. Login is never gated. Records are kept; turning a module back on shows them again.
- **For developers:** put `dependencies=[Depends(require_module("code"))]` on a new module's router (`vshms.api.deps`) and add the module to `REGISTRY` in `vshms/core/modules.py`; the menu in `templates/base.html` needs one `{% if 'code' in modules %}` block.
- **Administrators only:** `settings.modules` is an administrator-only permission (`ADMIN_ONLY_PERMISSIONS` in `vshms/ui/access.py`); B2 must give it to the `admin` role and no other default role. Until real roles exist the demo user holds it while `VSHMS_DEMO_ADMIN` is true (the default); set it to `false` to see the app as a non-administrator, who gets the "not allowed" page and no Modules menu item.
- **Sync:** choices sync like other settings once the sync tasks land.
