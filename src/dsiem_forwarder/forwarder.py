"""The forwarding loop: read bounded windows, deliver, commit, observe."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import __version__
from .checks import RecountResult, classify_trail, count_recount_windows, pick_recount_window, recount
from .cloud import ApiError, CloudServices, WindowTooWide
from .hec import BatchSender, HecClient, HecRejectSeries, ShutdownRequested
from .partition import Partition, build_groups, joined_targets, log_changes, resolve
from .reading import AdaptiveWidth, iter_pages
from .settings import Settings
from .state import (
    ForwarderState,
    StateFormatError,
    StateStore,
    StateWriteFailed,
    WindowRecord,
    rejected_object_name,
    rejected_payload,
)
from .timefmt import Clock, StopSignal, epoch_seconds, format_ts, parse_ts, truncate_ms

log = logging.getLogger("dsiem.forwarder")

TASKS = ("pass", "partition_refresh", "recount", "trail_check", "heartbeat", "metrics", "log_export", "state_write")
HISTORY_DAYS = 366
INCONCLUSIVE_LIMIT = 4
HORIZON_RULE = "horizon (no history)"


class StartupError(Exception):
    """Start-up could not complete (exit code 2)."""


class ParkFailed(Exception):
    """A rejected record could not be written to Object Storage; the pass fails."""


@dataclass
class Counters:
    read_total: int = 0
    passes: int = 0
    time_missing_total: int = 0
    task_errors_total: dict[str, int] = field(default_factory=lambda: dict.fromkeys(TASKS, 0))
    task_errors_interval: dict[str, int] = field(default_factory=lambda: dict.fromkeys(TASKS, 0))
    forwarded_interval: int = 0
    rejected_interval: int = 0
    retries_interval: int = 0

    def task_error(self, task: str) -> None:
        self.task_errors_total[task] += 1
        self.task_errors_interval[task] += 1


@dataclass
class CatchUp:
    """Records of targets that joined the partition, in windows that were committed without them."""

    targets: tuple[str, ...]
    cursor: datetime
    end: datetime


class Forwarder:
    def __init__(
        self,
        settings: Settings,
        cloud: CloudServices,
        hec: HecClient,
        clock: Clock | None = None,
        stop: StopSignal | None = None,
        shipper: Any = None,
    ) -> None:
        self.settings = settings
        self.cloud = cloud
        self.hec = hec
        self.clock = clock or Clock()
        self.stop = stop or StopSignal()
        self.shipper = shipper
        self.state_store = StateStore(cloud.store, settings.state_prefix, self.clock, self.stop)
        self.sender = BatchSender(
            hec,
            settings.hec_batch_max_bytes,
            settings.hec_retry_max_sec,
            self.clock,
            self.stop,
            park=self._park,
            on_progress=self.tick,
            reject_stop=settings.hec_reject_stop,
        )
        self.width = AdaptiveWidth(
            settings.window_initial_sec, settings.window_min_sec, settings.window_max_sec, settings.window_page_budget
        )
        self.counters = Counters()
        self.state: ForwarderState | None = None
        self.partition: Partition | None = None
        self.started_at = self.clock.now()
        self.newest_collected: datetime | None = None
        self.deepest_pages = 0
        self.recount_last: RecountResult | None = None
        self.recount_done: set[tuple[str, str]] = set()
        self.inconclusive_streak = 0
        self._late_value = 0
        self.trail_counts: dict[str, int] | None = None
        self._last_heartbeat: float | None = None
        self._last_refresh = self.clock.monotonic()
        self._last_recount = self.clock.monotonic()
        self._last_trail_check: float | None = None
        self._first_pass_done = False
        self._last_stuck_warning: float | None = None
        self._last_backlog_hours = 0
        self._last_retries = 0
        self._last_accepted = 0
        self._last_rejected = 0
        self._last_shipper_errors = 0
        self._in_heartbeat = False
        self.fresh_start: str | None = None
        self._partition_resolved_at: datetime | None = None
        self.catch_up: CatchUp | None = None

    # ------------------------------------------------------------------ start-up
    def horizon(self) -> datetime:
        return truncate_ms(self.clock.now() - timedelta(seconds=self.settings.settle_delay_sec))

    def start(self) -> None:
        try:
            state = self.state_store.load()
        except StateFormatError as exc:
            raise StartupError(str(exc)) from exc
        except ApiError as exc:
            raise StartupError(f"cannot read the state object: {exc}") from exc
        if state is None:
            if self.settings.start_at is not None:
                position, rule = self.settings.start_at, "DSIEM_START_AT"
            elif self.settings.start_from_history:
                position, rule = self.horizon() - timedelta(days=HISTORY_DAYS), "start of retained history"
            else:
                position, rule = self.horizon(), HORIZON_RULE
            state = ForwarderState(position=truncate_ms(position), forwarder=self.settings.worker_name)
            try:
                self.state_store.save(state)
            except StateWriteFailed as exc:
                raise StartupError(f"cannot write the initial state object: {exc}") from exc
            self.fresh_start = rule
            context = {"rule": rule, "position": format_ts(state.position), "object": self.state_store.name}
            if rule == HORIZON_RULE:
                # A lost or renamed state object looks exactly like this: every record before the horizon is skipped.
                log.warning(
                    "no state object and neither DSIEM_START_AT nor DSIEM_START_FROM_HISTORY; starting at the "
                    "horizon, records collected before it are not read",
                    extra=context,
                )
            else:
                log.info("no state object, starting fresh", extra=context)
        else:
            log.info("state loaded", extra={"position": format_ts(state.position), "written_by": state.forwarder})
        self.state = state
        try:
            self.partition = self._resolve_partition()
        except ApiError as exc:
            raise StartupError(f"partition cannot be resolved at start-up: {exc}") from exc
        self._partition_resolved_at = self.clock.now()
        log_changes(None, self.partition)
        s = self.settings
        log.info(
            "forwarder started",
            extra={
                "version": __version__,
                "worker": s.worker_name,
                "stack": s.stack_name,
                "environment": s.environment,
                "auth": self.cloud.auth_method,
                "partition_mode": self.partition.mode,
                "partition_targets": self.partition.size,
                "query_groups": len(self.partition.groups),
                "position": format_ts(state.position),
                "settle_delay_sec": s.settle_delay_sec,
                "page_limit": s.page_limit,
                "window_sec": [s.window_min_sec, s.window_initial_sec, s.window_max_sec],
                "hec_url": self.hec.redacted_url,
                "metrics": bool(self.cloud.metrics and s.metrics_compartment),
                "custom_log": bool(s.log_ocid),
            },
        )
        if s.partition_mode == "untagged" and not s.partition_claimed:
            # Valid when no tag forwarder is enabled (the Terraform module then sets no claims), but a typo or a
            # missing value next to a tag forwarder delivers that forwarder's records twice.
            log.warning(
                "DSIEM_PARTITION_MODE=untagged without DSIEM_PARTITION_CLAIMED reads every target like mode all; "
                "set the values of the tag forwarders if there are any"
            )
        if not (self.cloud.metrics and s.metrics_compartment):
            log.info("custom metrics disabled (DSIEM_METRICS_COMPARTMENT_OCID not set)")
        if s.recount_every_sec == 0:
            log.info("late-record recount disabled (DSIEM_RECOUNT_EVERY_SEC=0)")
        if s.trail_check_sec == 0:
            log.info("audit trail health check disabled (DSIEM_TRAIL_CHECK_SEC=0)")
        self.tick(force=True)
        if self.fresh_start == HORIZON_RULE:
            self._send_notice("fresh_start_at_horizon", {"position": format_ts(state.position)})

    def _resolve_partition(self) -> Partition:
        s = self.settings
        if s.partition_mode == "all":
            return resolve(s, None)
        try:
            targets = self.cloud.audit.list_targets(s.source_compartment, s.list_limit)
        except ApiError:
            if s.partition_mode == "targets":
                # The configured list is authoritative; the listing only reports unknown OCIDs.
                log.warning("target listing failed; using the configured target list unchecked")
                self.counters.task_error("partition_refresh")
                return resolve(s, None)
            raise
        return resolve(s, targets)

    def refresh_partition(self) -> None:
        self._last_refresh = self.clock.monotonic()
        try:
            new = self._resolve_partition()
        except ApiError as exc:
            self.counters.task_error("partition_refresh")
            log.error("target listing failed; the previous partition stays in force", extra={"error": str(exc)})
            return
        old, resolved_before = self.partition, self._partition_resolved_at
        self._partition_resolved_at = self.clock.now()
        log_changes(old, new)
        self.partition = new
        if old is not None and resolved_before is not None:
            joined = joined_targets(old, new)
            if joined:
                self._schedule_catch_up(joined, resolved_before)

    def _schedule_catch_up(self, joined: list[str], resolved_before: datetime) -> None:
        """Plan a re-read of committed windows for targets that joined since the previous resolution.

        A target that joined after ``resolved_before`` has its records collected after that moment; the settle
        delay is the margin. Everything up to the committed position was read without it.
        """
        assert self.state is not None and self.partition is not None
        start = truncate_ms(resolved_before - timedelta(seconds=self.settings.settle_delay_sec))
        end = self.state.position
        targets = set(joined)
        if self.catch_up is not None:
            targets |= set(self.catch_up.targets)
            start, end = min(start, self.catch_up.cursor), max(end, self.catch_up.end)
        names = sorted(self.partition.names.get(t, t) for t in joined)
        if start >= end:
            log.info("partition gained targets; no committed window to catch up", extra={"joined": names})
            return
        self.catch_up = CatchUp(tuple(sorted(targets)), start, end)
        # If the process stops before the catch-up completes, the operator rewinds with state-set to "from".
        log.warning(
            "partition gained targets; re-reading their records in committed windows before the next pass",
            extra={"joined": names, "target_ids": sorted(joined), "from": format_ts(start), "to": format_ts(end)},
        )

    def run_catch_up(self) -> bool:
        """Deliver the pending catch-up at least once. Returns False when it failed and must be retried."""
        assert self.catch_up is not None
        s = self.settings
        catch_up = self.catch_up
        groups = build_groups(catch_up.targets, s.filter_max_chars)
        delivered_before = self.sender.counters.accepted
        while catch_up.cursor < catch_up.end:
            start = catch_up.cursor
            end = min(start + timedelta(seconds=self.width.value), catch_up.end)
            read = 0
            try:
                for group in groups:
                    pages = iter_pages(
                        self.cloud.audit, s.source_compartment, group, start, end, s.page_limit, self._check_stop
                    )
                    for records in pages:
                        read += len(records)
                        for record in records:
                            self.sender.add(self.audit_envelope(record), record)
                self.sender.flush()
            except (ShutdownRequested, HecRejectSeries):
                self.sender.discard()
                raise
            except WindowTooWide as exc:
                self.sender.discard()
                if self.width.value > self.width.minimum:
                    self.width.halve()
                    continue
                self.counters.task_error("pass")
                log.error("catch-up failed at the minimum window width", extra={"error": str(exc)})
                return False
            except (ApiError, ParkFailed) as exc:
                self.sender.discard()
                self.counters.task_error("pass")
                log.error(
                    "catch-up failed; retried before the next pass",
                    extra={"window": [format_ts(catch_up.cursor), format_ts(end)], "error": str(exc)},
                )
                return False
            finally:
                self.counters.read_total += read
            catch_up.cursor = end
        self.catch_up = None
        log.info(
            "catch-up complete",
            extra={"targets": len(catch_up.targets), "delivered": self.sender.counters.accepted - delivered_before},
        )
        return True

    # ------------------------------------------------------------------ main loop
    def run(self) -> None:
        """Run passes until a stop is requested. Fatal conditions propagate as exceptions."""
        s = self.settings
        while not self.stop.is_set():
            pass_started = self.clock.monotonic()
            if s.partition_mode != "all" and pass_started - self._last_refresh >= s.target_refresh_sec:
                self.refresh_partition()
            try:
                if self.catch_up is not None and not self.run_catch_up():
                    self._wait_until(pass_started + s.poll_gap_sec)
                    continue
                outcome = self.run_pass()
            except ShutdownRequested:
                log.info("stop requested during a pass; window not committed")
                break
            if outcome == "retry":
                continue
            if outcome == "committed":
                self._after_success()
                if self.stop.is_set():
                    break
                assert self.state is not None
                if self.horizon() - self.state.position > timedelta(seconds=self.width.value):
                    continue
            self._wait_until(pass_started + s.poll_gap_sec)
        log.info("forwarder stopping")

    def _wait_until(self, deadline: float) -> None:
        while not self.stop.is_set():
            remaining = deadline - self.clock.monotonic()
            if remaining <= 0:
                return
            if self.clock.sleep(min(1.0, remaining), self.stop):
                return
            self.tick()

    def _check_stop(self) -> None:
        if self.stop.is_set():
            raise ShutdownRequested("stop requested")
        self.tick()

    def run_pass(self) -> str:
        """One pass. Returns ``caught_up``, ``empty``, ``committed``, ``failed`` or ``retry``."""
        assert self.state is not None and self.partition is not None
        s = self.settings
        horizon = self.horizon()
        position = self.state.position
        if position >= horizon:
            return "caught_up"
        if self.partition.empty:
            return "empty"
        end = min(position + timedelta(seconds=self.width.value), horizon)
        self._log_backlog(horizon - position)
        self.counters.passes += 1
        accepted_before = self.sender.counters.accepted
        rejected_before = self.sender.counters.rejected
        hec_seconds_before = self.sender.counters.seconds
        started = self.clock.monotonic()
        pages_per_group: list[int] = []
        read = 0
        newest: str | None = None
        try:
            for group in self.partition.groups:
                pages = 0
                for records in iter_pages(
                    self.cloud.audit, s.source_compartment, group, position, end, s.page_limit, self._check_stop
                ):
                    pages += 1
                    read += len(records)
                    for record in records:
                        self.sender.add(self.audit_envelope(record), record)
                    if records and records[-1].get("timeCollected"):
                        newest = max(newest or "", str(records[-1]["timeCollected"]))
                pages_per_group.append(pages)
            self.sender.flush()
        except ShutdownRequested:
            self.sender.discard()
            raise
        except HecRejectSeries as exc:
            self.sender.discard()
            self.counters.task_error("pass")
            log.error(
                "HEC rejects a series of records; pass stopped, position kept",
                extra={"window": [format_ts(position), format_ts(end)], "error": str(exc)},
            )
            raise
        except WindowTooWide as exc:
            self.sender.discard()
            if self.width.value <= self.width.minimum:
                # Halving cannot help any more; retrying at once would query the API in a tight loop.
                self.counters.task_error("pass")
                log.error(
                    "Data Safe asks for a smaller time window at the minimum width; pass failed, retried after the "
                    "poll gap. Narrow the partition or lower DSIEM_WINDOW_MIN_SEC",
                    extra={"window": [format_ts(position), format_ts(end)], "error": str(exc)},
                )
                return "failed"
            self.width.halve()
            log.warning(
                "Data Safe asked for a smaller time window; width halved",
                extra={"window_sec": self.width.value, "error": str(exc)},
            )
            return "retry"
        except (ApiError, ParkFailed) as exc:
            self.sender.discard()
            self.counters.task_error("pass")
            log.error(
                "pass failed; position kept, window will be re-read",
                extra={"window": [format_ts(position), format_ts(end)], "error": str(exc)},
            )
            return "failed"
        finally:
            self.counters.read_total += read

        delivered = self.sender.counters.accepted - accepted_before
        rejected = self.sender.counters.rejected - rejected_before
        if not self._commit(position, end, read, delivered, rejected):
            return "failed"
        if newest:
            try:
                stamp = parse_ts(newest)
                if self.newest_collected is None or stamp > self.newest_collected:
                    self.newest_collected = stamp
            except ValueError:
                pass
        self.deepest_pages = max(pages_per_group, default=0)
        stuck = self.width.adapt(self.deepest_pages)
        if stuck:
            now = self.clock.monotonic()
            if self._last_stuck_warning is None or now - self._last_stuck_warning >= 3600:
                self._last_stuck_warning = now
                log.warning(
                    "page budget exceeded at the minimum window width; only a narrower partition can help",
                    extra={"window": [format_ts(position), format_ts(end)], "pages": self.deepest_pages},
                )
        elapsed = self.clock.monotonic() - started
        hec_seconds = self.sender.counters.seconds - hec_seconds_before
        log.info(
            "pass",
            extra={
                "window": [format_ts(position), format_ts(end)],
                "pages": pages_per_group,
                "read": read,
                "delivered": delivered,
                "rejected": rejected,
                "api_sec": round(max(0.0, elapsed - hec_seconds), 3),
                "hec_sec": round(hec_seconds, 3),
                "next_window_sec": self.width.value,
            },
        )
        return "committed"

    def _commit(self, start: datetime, end: datetime, read: int, delivered: int, rejected: int) -> bool:
        assert self.state is not None and self.partition is not None
        old = self.state
        windows = [*old.windows, WindowRecord(format_ts(start), format_ts(end), read, self.partition.fingerprint)]
        new = ForwarderState(
            position=end,
            forwarder=self.settings.worker_name,
            delivered_total=old.delivered_total + delivered,
            rejected_total=old.rejected_total + rejected,
            windows=windows[-self.settings.recount_keep :],
        )
        try:
            self.state_store.save(new)
        except StateWriteFailed as exc:
            self.counters.task_error("state_write")
            log.error("state write failed; window will be re-read", extra={"error": str(exc)})
            return False
        self.state = new
        return True

    def _log_backlog(self, behind: timedelta) -> None:
        hours = int(behind.total_seconds() // 3600)
        if hours >= 1 and hours != self._last_backlog_hours:
            passes = int(behind.total_seconds() // self.settings.window_max_sec) + 1
            log.info("backlog", extra={"backlog_hours": hours, "passes_at_max_width": passes})
        self._last_backlog_hours = hours

    def _after_success(self) -> None:
        s = self.settings
        self._first_pass_done = True
        now = self.clock.monotonic()
        if s.recount_every_sec and now - self._last_recount >= s.recount_every_sec:
            self._last_recount = now
            self.run_recount()
        if s.trail_check_sec and (self._last_trail_check is None or now - self._last_trail_check >= s.trail_check_sec):
            self._last_trail_check = now
            self.run_trail_check()

    # ------------------------------------------------------------------ envelopes
    def audit_envelope(self, record: dict[str, Any]) -> dict[str, Any]:
        s = self.settings
        event = dict(record)
        event.setdefault("dsiem_env", s.environment)
        event.setdefault("dsiem_forwarder", s.worker_name)
        envelope: dict[str, Any] = {}
        event_time = record.get("auditEventTime")
        try:
            if not event_time:
                raise ValueError("missing")
            envelope["time"] = epoch_seconds(parse_ts(str(event_time)))
        except ValueError:
            self.counters.time_missing_total += 1
        if record.get("targetName"):
            envelope["host"] = record["targetName"]
        envelope["source"] = s.source
        envelope["sourcetype"] = s.sourcetype_audit
        if s.hec_index:
            envelope["index"] = s.hec_index
        envelope["event"] = event
        return envelope

    def _envelope(self, sourcetype: str, event: dict[str, Any], when: datetime) -> dict[str, Any]:
        envelope: dict[str, Any] = {
            "time": epoch_seconds(when),
            "host": self.settings.worker_name,
            "source": self.settings.source,
            "sourcetype": sourcetype,
            "event": event,
        }
        if self.settings.hec_index:
            envelope["index"] = self.settings.hec_index
        return envelope

    def _park(self, record: dict[str, Any], status: int, response: str) -> None:
        now = self.clock.now()
        name = rejected_object_name(self.settings.state_prefix, now)
        try:
            self.cloud.store.put(name, rejected_payload(record, status, response, now))
        except Exception as exc:
            raise ParkFailed(f"cannot park rejected record as {name}: {exc}") from exc
        log.warning(
            "record rejected by HEC and parked",
            extra={"object": name, "hec_status": status, "record_id": record.get("id")},
        )

    # ------------------------------------------------------------------ recount
    def run_recount(self) -> None:
        """Recount up to ``DSIEM_RECOUNT_WINDOWS`` closed windows, newest first, and report the coverage."""
        assert self.state is not None and self.partition is not None
        s = self.settings
        if self.partition.empty:
            log.debug("recount skipped: empty partition")
            return
        now = self.clock.now()
        eligible = count_recount_windows(
            self.state.windows, now, s.recount_min_age_sec, self.partition.fingerprint, self.recount_done
        )
        checked = 0
        late = 0
        for _ in range(s.recount_windows):
            window = pick_recount_window(
                self.state.windows, now, s.recount_min_age_sec, self.partition.fingerprint, self.recount_done
            )
            if window is None:
                break
            checked += 1
            coverage = f"{checked} of {eligible} windows"
            result = self._recount_window(window, coverage)
            if result is None:
                return
            if result.result == "late":
                late += result.difference
        if checked == 0:
            skipped = [w for w in self.state.windows if w.partition != self.partition.fingerprint]
            if skipped:
                log.debug("recount skips windows read with another partition", extra={"count": len(skipped)})
            self.recount_last = RecountResult("nothing")
            self._publish_late(0)
            return
        log.info(
            "recount coverage",
            extra={"windows_checked": checked, "windows_not_yet_checked": eligible - checked, "late": late},
        )
        if late and self.recount_last is not None:
            self.recount_last = RecountResult("late", late, self.recount_last.window, self.recount_last.counted)
        self._publish_late(late)

    def _recount_window(self, window: WindowRecord, coverage: str) -> RecountResult | None:
        """Recount one window; None when the API call failed (task error)."""
        s = self.settings
        assert self.partition is not None
        self.recount_done.add((window.start, window.end))
        try:
            result = recount(
                self.cloud.audit, s.source_compartment, self.partition, window, s.page_limit, s.recount_max_pages
            )
        except ApiError as exc:
            self.counters.task_error("recount")
            log.error("recount failed", extra={"error": str(exc)})
            return None
        self.recount_last = result
        context = {
            "window": [window.start, window.end],
            "stored": window.count,
            "counted": result.counted,
            "coverage": coverage,
        }
        if result.result == "late":
            log.warning(
                "late records found in a closed window; consider a longer DSIEM_SETTLE_DELAY_SEC and rewind with "
                "state-set",
                extra={**context, "difference": result.difference},
            )
        elif result.result == "fewer":
            log.info("recount found fewer records (retention or target change, not a loss)", extra=context)
        elif result.result == "inconclusive":
            log.info("recount stopped at the page cap", extra=context)
        else:
            log.info("recount clean", extra=context)
        if result.result == "inconclusive":
            self.inconclusive_streak += 1
            if self.inconclusive_streak >= INCONCLUSIVE_LIMIT:
                self.counters.task_error("recount")
                self.inconclusive_streak = 0
        else:
            self.inconclusive_streak = 0
        return result

    def _publish_late(self, value: int) -> None:
        self._late_value = value

    # ------------------------------------------------------------------ trail check
    def run_trail_check(self) -> None:
        s = self.settings
        now = self.clock.now()
        try:
            trails = self.cloud.audit.list_trails(s.trail_check_compartment, s.list_limit)
        except ApiError as exc:
            self.counters.task_error("trail_check")
            log.error("audit trail listing failed", extra={"error": str(exc)})
            return
        if not trails:
            self.counters.task_error("trail_check")
            log.error(
                "audit trail listing returned no trail; missing permission is the likely cause",
                extra={"compartment": s.trail_check_compartment},
            )
            return
        names: dict[str, str] = {}
        try:
            names = {
                t["id"]: t.get("displayName", "")
                for t in self.cloud.audit.list_targets(s.trail_check_compartment, s.list_limit)
            }
        except ApiError as exc:
            log.warning("target names for trail notices unavailable", extra={"error": str(exc)})
        counts = {"trail_free_limit_stop": 0, "trail_not_started": 0, "trail_stopped": 0}
        for trail in trails:
            finding = classify_trail(trail, now)
            if finding is None:
                continue
            counts[finding] += 1
            event = {
                "notice": finding,
                "dsiem_env": self._trail_env(trail),
                "dsiem_forwarder": s.worker_name,
                "stack": s.stack_name,
                "trailId": trail.get("id"),
                "targetId": trail.get("targetId"),
                "trailState": trail.get("status"),
                "trailLifecycle": trail.get("lifecycleState"),
                "trailDetails": trail.get("lifecycleDetails"),
                "trailUpdatedAt": trail.get("timeUpdated"),
                "checked_at": format_ts(now),
            }
            target_name = names.get(str(trail.get("targetId")))
            if target_name:
                event["targetName"] = target_name
            envelope = self._envelope(s.sourcetype_notice, event, now)
            if target_name:
                envelope["host"] = target_name
            self.sender.add(envelope, event)
        try:
            self.sender.flush()
        except (ParkFailed, ShutdownRequested) as exc:
            self.sender.discard()
            self.counters.task_error("trail_check")
            log.error("trail notices not delivered", extra={"error": str(exc)})
            return
        self.trail_counts = counts
        log.info("audit trail check", extra={"trails": len(trails), **counts})

    def _trail_env(self, trail: dict[str, Any]) -> str:
        s = self.settings
        compartment = str(trail.get("compartmentId", ""))
        if compartment in s.trail_env_map:
            return s.trail_env_map[compartment]
        if s.trail_check_compartment == s.source_compartment:
            return s.environment
        return "unknown"

    # ------------------------------------------------------------------ heartbeat and metrics
    def tick(self, force: bool = False) -> None:
        """Send heartbeat and metrics when due. Called between pages, batches and during waits."""
        if self._in_heartbeat:
            return
        now = self.clock.monotonic()
        if not force and self._last_heartbeat is not None and now - self._last_heartbeat < self.settings.heartbeat_sec:
            return
        self._last_heartbeat = now
        self._in_heartbeat = True
        try:
            self._collect_interval()
            items = self.metric_items() if self.state is not None else []
            # Errors of this heartbeat and publication count into the next interval.
            self.counters.task_errors_interval = dict.fromkeys(TASKS, 0)
            self.counters.forwarded_interval = 0
            self.counters.rejected_interval = 0
            self.counters.retries_interval = 0
            self._send_heartbeat()
            self._publish_metrics(items)
        finally:
            self._in_heartbeat = False

    def _collect_interval(self) -> None:
        c = self.sender.counters
        self.counters.forwarded_interval += c.accepted - self._last_accepted
        self.counters.rejected_interval += c.rejected - self._last_rejected
        self.counters.retries_interval += c.retries - self._last_retries
        self._last_accepted, self._last_rejected, self._last_retries = c.accepted, c.rejected, c.retries
        if self.shipper is not None and self.shipper.errors > self._last_shipper_errors:
            for _ in range(self.shipper.errors - self._last_shipper_errors):
                self.counters.task_error("log_export")
            self._last_shipper_errors = self.shipper.errors

    def heartbeat_event(self) -> dict[str, Any]:
        assert self.state is not None
        s = self.settings
        now = self.clock.now()
        horizon = self.horizon()
        lag = max(0.0, (horizon - self.state.position).total_seconds())
        idle = None if self.newest_collected is None else round((now - self.newest_collected).total_seconds(), 3)
        partition = self.partition
        trails = self.trail_counts
        return {
            "dsiem_env": s.environment,
            "dsiem_forwarder": s.worker_name,
            "stack": s.stack_name,
            "version": __version__,
            "started_at": format_ts(self.started_at),
            "position": format_ts(self.state.position),
            "horizon": format_ts(horizon),
            "lag_sec": round(lag, 3),
            "source_idle_sec": idle,
            "read_total": self.counters.read_total,
            "delivered_total": self.state.delivered_total,
            "rejected_total": self.state.rejected_total,
            "passes": self.counters.passes,
            "window_sec": self.width.value,
            "deepest_group_pages": self.deepest_pages,
            "query_groups": len(partition.groups) if partition else 0,
            "partition_mode": s.partition_mode,
            "partition_targets": partition.size if partition else None,
            "hec_retry_total": self.sender.counters.retries,
            "recount_last": self.recount_last.to_json() if self.recount_last else None,
            "trails_free_limit": trails["trail_free_limit_stop"] if trails else None,
            "trails_not_started": trails["trail_not_started"] if trails else None,
            "trails_stopped": trails["trail_stopped"] if trails else None,
            "task_errors": dict(self.counters.task_errors_total),
            "log_dropped": self.shipper.dropped if self.shipper is not None else 0,
            "time_missing_total": self.counters.time_missing_total,
            "fresh_start": self.fresh_start,
            "catch_up_targets": len(self.catch_up.targets) if self.catch_up else 0,
        }

    def _send_notice(self, notice: str, fields: dict[str, Any]) -> None:
        """One forwarder notice (sourcetype notice), single attempt like the heartbeat."""
        s = self.settings
        event = {"notice": notice, "dsiem_env": s.environment, "dsiem_forwarder": s.worker_name, "stack": s.stack_name}
        event.update(fields)
        result = self.sender.send_once(self._envelope(s.sourcetype_notice, event, self.clock.now()))
        if not result.accepted:
            context = {"notice": notice, "hec_status": result.status, "hec_body": result.text[:300]}
            log.warning("notice not delivered", extra=context)

    def _send_heartbeat(self) -> None:
        event = self.heartbeat_event()
        result = self.sender.send_once(self._envelope(self.settings.sourcetype_heartbeat, event, self.clock.now()))
        if not result.accepted:
            self.counters.task_error("heartbeat")
            log.warning("heartbeat not delivered", extra={"hec_status": result.status, "hec_body": result.text[:300]})

    def metric_items(self) -> list[dict[str, Any]]:
        assert self.state is not None
        now = self.clock.now()
        dims = {"stack": self.settings.stack_name, "forwarder": self.settings.worker_name}
        values: dict[str, float] = {
            "heartbeat": 1,
            "lag_behind_horizon_sec": max(0.0, (self.horizon() - self.state.position).total_seconds()),
            "events_forwarded": self.counters.forwarded_interval,
            "events_rejected": self.counters.rejected_interval,
            "query_pages": self.deepest_pages,
            "query_groups": len(self.partition.groups) if self.partition else 0,
            "window_width_sec": self.width.value,
            "hec_retry_count": self.counters.retries_interval,
            "log_records_dropped": self.shipper.dropped if self.shipper is not None else 0,
        }
        if self.newest_collected is not None:
            values["source_idle_sec"] = max(0.0, (now - self.newest_collected).total_seconds())
        if self.recount_last is not None:
            values["late_events_found"] = self._late_value
        if self.trail_counts is not None:
            values["trails_free_limit"] = self.trail_counts["trail_free_limit_stop"]
            values["trails_not_started"] = self.trail_counts["trail_not_started"]
            values["trails_stopped"] = self.trail_counts["trail_stopped"]
        items = [{"name": n, "value": v, "dimensions": dims, "timestamp": now} for n, v in values.items()]
        items.extend(
            {"name": "task_errors", "value": count, "dimensions": {**dims, "task": task}, "timestamp": now}
            for task, count in self.counters.task_errors_interval.items()
        )
        return items

    def _publish_metrics(self, items: list[dict[str, Any]]) -> None:
        s = self.settings
        if self.cloud.metrics is None or not s.metrics_compartment or not items:
            return
        try:
            self.cloud.metrics.post(s.metrics_namespace, s.metrics_compartment, items)
        except Exception as exc:  # noqa: BLE001 - metrics never stop delivery
            self.counters.task_error("metrics")
            log.warning("metric publication failed", extra={"error": str(exc)})
