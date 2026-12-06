"""Billing tests also use the IPD ward fixture (deposits count towards the day's takings)."""

from tests.unit.ipd.conftest import ward_beds

__all__ = ["ward_beds"]
