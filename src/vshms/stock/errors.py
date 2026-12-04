"""Errors shared by the stock services."""


class StockError(ValueError):
    """A stock request that cannot be done as asked (bad input or a rule broken)."""


class InsufficientStock(StockError):
    """Not enough usable stock in the store for the requested quantity."""
