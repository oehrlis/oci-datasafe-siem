"""Partitioning: which targets this forwarder owns and how they map to API filters (FR-7)."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .settings import Settings

log = logging.getLogger("dsiem.partition")

# Longest time-bound clause the reader produces, used to budget the target filter.
TIME_CLAUSE_SAMPLE = 'timeCollected ge "2000-01-01T00:00:00.000Z" and timeCollected lt "2000-01-01T00:00:00.000Z"'


@dataclass(frozen=True)
class QueryGroup:
    """One API filter's worth of targets. ``targets == ()`` means the whole compartment."""

    targets: tuple[str, ...] = ()

    @property
    def whole_compartment(self) -> bool:
        return not self.targets

    def target_filter(self) -> str:
        if not self.targets:
            return ""
        return "(" + " or ".join(f'targetId eq "{t}"' for t in self.targets) + ")"


@dataclass(frozen=True)
class Partition:
    mode: str
    groups: tuple[QueryGroup, ...]
    names: dict[str, str]

    @property
    def target_ids(self) -> list[str]:
        return sorted({t for g in self.groups for t in g.targets})

    @property
    def size(self) -> int | None:
        """Number of owned targets; None for a whole-compartment group (size unknown)."""
        if any(g.whole_compartment for g in self.groups):
            return None
        return len(self.target_ids)

    @property
    def empty(self) -> bool:
        return not self.groups

    @property
    def fingerprint(self) -> str:
        parts = [self.mode]
        parts.extend(self.target_ids)
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:12]


def build_groups(targets: Sequence[str], max_chars: int) -> tuple[QueryGroup, ...]:
    """Split targets into groups whose full filter stays within ``max_chars``.

    A single target always forms a group, even when its filter alone is longer.
    """
    budget = max_chars - len(TIME_CLAUSE_SAMPLE) - len(" and ")
    groups: list[QueryGroup] = []
    current: list[str] = []
    for target in sorted(dict.fromkeys(targets)):
        candidate = QueryGroup(tuple([*current, target]))
        if current and len(candidate.target_filter()) > budget:
            groups.append(QueryGroup(tuple(current)))
            current = [target]
        else:
            current.append(target)
    if current:
        groups.append(QueryGroup(tuple(current)))
    return tuple(groups)


def tag_value(target: dict[str, Any], tag: str) -> str | None:
    """Value of a freeform tag ``key`` or a defined tag ``namespace.key``."""
    if "." in tag:
        namespace, key = tag.split(".", 1)
        value = (target.get("definedTags") or {}).get(namespace, {}).get(key)
    else:
        value = (target.get("freeformTags") or {}).get(tag)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def resolve(settings: Settings, targets: list[dict[str, Any]] | None) -> Partition:
    """Build the partition for the configured mode from a complete target listing.

    ``targets`` may be None only in modes ``all`` and ``targets``.
    """
    mode = settings.partition_mode
    names = {t["id"]: t.get("displayName", t["id"]) for t in (targets or []) if "id" in t}
    if mode == "all":
        return Partition(mode, (QueryGroup(),), names)
    if mode == "targets":
        if targets is not None:
            missing = sorted(set(settings.partition_targets) - set(names))
            if missing:
                log.warning(
                    "configured targets not found in the source compartment subtree",
                    extra={"missing_targets": missing, "count": len(missing)},
                )
        return Partition(mode, build_groups(settings.partition_targets, settings.filter_max_chars), names)
    if targets is None:
        raise ValueError(f"partition mode {mode} needs a target listing")
    if mode == "tag":
        owned = [t["id"] for t in targets if tag_value(t, settings.partition_tag) == settings.partition_value]
        return Partition(mode, build_groups(owned, settings.filter_max_chars), names)
    # mode == "untagged"
    claimed = set(settings.partition_claimed)
    owned: list[str] = []
    unknown_owner: list[str] = []
    claimed_present = False
    for target in targets:
        value = tag_value(target, settings.partition_tag)
        if value is None:
            owned.append(target["id"])
        elif value in claimed:
            claimed_present = True
        else:
            owned.append(target["id"])
            unknown_owner.append(f"{names.get(target['id'], target['id'])}={value}")
    if unknown_owner:
        log.warning(
            "targets carry a partition tag value that names no claimed forwarder; reading them here",
            extra={"targets": sorted(unknown_owner), "count": len(unknown_owner)},
        )
    if not claimed_present:
        return Partition(mode, (QueryGroup(),), names)
    return Partition(mode, build_groups(owned, settings.filter_max_chars), names)


def joined_targets(old: Partition, new: Partition) -> list[str]:
    """Targets the new partition reads and the old one did not.

    A whole-compartment group reads every target, so after one nothing joins; a switch to the whole compartment
    adds every listed target the old explicit groups did not cover.
    """
    if any(g.whole_compartment for g in old.groups):
        return []
    before = set(old.target_ids)
    if any(g.whole_compartment for g in new.groups):
        return sorted(set(new.names) - before)
    return sorted(set(new.target_ids) - before)


def log_changes(old: Partition | None, new: Partition) -> None:
    """Log targets that joined or left, and warn about an empty partition."""
    if new.empty:
        log.warning("partition owns no target, sends no query", extra={"partition_mode": new.mode})
    if old is None:
        return
    before, after = set(old.target_ids), set(new.target_ids)
    joined = sorted(new.names.get(t, t) for t in after - before)
    left = sorted(old.names.get(t, new.names.get(t, t)) for t in before - after)
    if joined or left or old.fingerprint != new.fingerprint:
        log.info(
            "partition changed",
            extra={"joined": joined, "joined_count": len(joined), "left": left, "left_count": len(left)},
        )
