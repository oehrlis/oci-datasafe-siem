"""Bounded audit queries and the adaptive window width (FR-1, FR-2, FR-3)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

from .cloud import AuditApi
from .partition import QueryGroup
from .timefmt import format_ts


def audit_filter(start: datetime, end: datetime, group: QueryGroup) -> str:
    """SCIM filter for one window and group. Both time bounds are always present."""
    clause = f'timeCollected ge "{format_ts(start)}" and timeCollected lt "{format_ts(end)}"'
    target_filter = group.target_filter()
    return f"{clause} and {target_filter}" if target_filter else clause


def iter_pages(
    api: AuditApi,
    compartment_id: str,
    group: QueryGroup,
    start: datetime,
    end: datetime,
    page_limit: int,
    before_page: Callable[[], None] | None = None,
) -> Iterator[list[dict[str, Any]]]:
    """Yield the record pages of one group and window until ``opc-next-page`` is absent."""
    query = audit_filter(start, end, group)
    page: str | None = None
    while True:
        if before_page is not None:
            before_page()
        records, page = api.list_audit_page(compartment_id, query, page_limit, page)
        yield records
        if not page:
            return


class AdaptiveWidth:
    """Window width steered towards a page budget for the deepest query group."""

    def __init__(self, initial: int, minimum: int, maximum: int, budget: int) -> None:
        self.minimum = minimum
        self.maximum = maximum
        self.budget = budget
        self.value = self._clamp(initial)

    def _clamp(self, value: int) -> int:
        return max(self.minimum, min(self.maximum, value))

    def adapt(self, deepest_pages: int) -> bool:
        """Adjust after a pass. Returns True when the budget is exceeded at the minimum width."""
        stuck = deepest_pages > self.budget and self.value <= self.minimum
        if deepest_pages > self.budget:
            self.value = self._clamp(self.value * self.budget // deepest_pages)
        elif deepest_pages * 3 < self.budget:
            self.value = self._clamp(self.value * 2)
        return stuck

    def halve(self) -> None:
        self.value = self._clamp(self.value // 2)
