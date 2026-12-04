# VSHMS

An offline-first hospital management system for small Indian hospitals (5–50 beds).
It runs on a single PC with no internet and can optionally sync across devices on a LAN or through a cloud relay.

- **Product and architecture plan:** [PLAN.md](PLAN.md)
- **Intern tasks and schedule:** [docs/TASKS.md](docs/TASKS.md)
- **How we work (setup, branches, reviews, code conventions):** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Development environment setup:** [docs/SETUP.md](docs/SETUP.md)
- **Product and design records:** [PRODUCT.md](PRODUCT.md) (who it is for), [DESIGN.md](DESIGN.md) (the visual system, written after the first screens shipped)
- **Intern training plan (first week and ramp-up):** [docs/TRAINING.md](docs/TRAINING.md)
- **Standing rules, including testing rules:** [CLAUDE.md](CLAUDE.md)

## Quick start

The fastest way (installs uv, Python and all packages, then runs the checks). Full guide: [docs/SETUP.md](docs/SETUP.md).

```bash
./scripts/setup.sh            # Linux, macOS, WSL, Git Bash
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1   # Windows
```

To start the app on Windows afterwards, double-click `scripts\run.cmd` (or run `scripts\run.ps1`); it opens the browser for you.

Or by hand: requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

```bash
uv run uvicorn vshms.main:create_app --factory --reload --port 8710
```

Open http://127.0.0.1:8710/. The health check is at `/health`.

Bills, receipts and patient cards can be printed from the screens that create them; see [Printing in docs/SETUP.md](docs/SETUP.md#printing) for the hospital details to set.

OPD registration, queue and billing use the real database. The first run is empty; to try the screens with synthetic patients, load the demo data (`vshms.opd.demo_seed`). The stock and pharmacy screens can be filled with `uv run python -m vshms.stock.demo_seed`.

## Checks (all must pass before a pull request is merged)

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest --cov
```

## Layout

```
src/vshms/
  main.py  config.py  db.py   App factory, settings, database engine and session
  ui/                         First screens (login, home, registration, OPD billing) on synthetic demo data
  core/                       SyncBase mixin, HLC, IDs, audit log, auth, permissions
  admin/                      SQLAdmin master-data screens
  sync/                       Multi-device sync (Phase 3)
  patients/ opd/ prescriptions/ billing/ pharmacy/      Phase 1 modules
  ipd/ nursing/ lab/ insurance/ registers/              Phase 2 modules
  fhir/                       FHIR / ABDM mappings (Phase 4)
  printing/                   Print templates, thermal receipts, PDF
  masters/                    Seed data loaders
  templates/ static/ locale/  Shared layouts, CSS/JS, translations
desktop/                      pywebview desktop launcher
packaging/                    PyInstaller and Inno Setup installer
migrations/                   Alembic migrations
tests/unit/ tests/integration/ tests/sync_sim/   Unit, integration and sync simulation tests
docs/adr/                     Architecture decision records
```
