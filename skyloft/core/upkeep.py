"""What the core does for the operator on its own: daily backups and reminders.

One pass every quarter of an hour, off the event loop:

- a snapshot when the latest one is a day old, then the automatic ones beyond
  ``backup_keep`` are deleted. Snapshots taken by hand or before an update are never touched;
- a notification to the owner when that fails, when no backup was restored for
  ``restore_test_days``, and when a secret expires within ``secret_expiry_warning_days``.
  The same message waits a week before it is repeated.

The settings are read on every pass, so a change applies without a restart.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from skyloft.contracts.notifications import Notification
from skyloft.core.authz import TRUSTED_PRINCIPAL
from skyloft.core.backup import (
    AUTOMATIC,
    last_snapshot,
    meta_get,
    meta_set,
    prune,
    restore_test_due,
    snapshot,
)
from skyloft.core.notifications import CoreNotifications
from skyloft.core.secrets import expiring_secrets
from skyloft.core.settings import INSTANCE, SettingsRegistry

log = logging.getLogger(__name__)

BACKUP_EVERY = timedelta(days=1)
REPEAT_AFTER = timedelta(days=7)
TOLD = "upkeep.told"  # message key → when it was last sent


class Upkeep:
    def __init__(
        self,
        state_root: Path,
        backup_root: Path,
        settings: SettingsRegistry,
        notifications: CoreNotifications,
    ) -> None:
        self.state_root = state_root
        self.backup_root = backup_root
        self.settings = settings
        self.notifications = notifications

    def run(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        values = self.settings.get(INSTANCE)
        self._backup(values["backup_keep"], now)
        self._restore_reminder(timedelta(days=values["restore_test_days"]), now)
        self._secrets(timedelta(days=values["secret_expiry_warning_days"]), now)

    def _backup(self, keep: int, now: datetime) -> None:
        if keep < 1:
            return
        last = last_snapshot(self.state_root)
        if last and now - datetime.fromisoformat(last) < BACKUP_EVERY:
            return
        try:
            made = snapshot(self.state_root, self.backup_root, reason=AUTOMATIC)
            removed = prune(self.backup_root, keep, reason=AUTOMATIC)
        except Exception as exc:  # disk full, disk gone, no permission: say it, try again later
            log.warning("backup: the daily snapshot failed: %s", exc)
            self._tell("backup", "The daily backup failed", str(exc), now, level="warning")
            return
        self._forget("backup")
        log.info("backup: daily snapshot %s, %d old one(s) removed", made.id, len(removed))

    def _restore_reminder(self, period: timedelta, now: datetime) -> None:
        if last_snapshot(self.state_root) and restore_test_due(self.state_root, period, now):
            self._tell(
                "restore-test",
                "Check that a backup can be restored",
                f"No restore test for {period.days} days. In the instance's directory, run: "
                "skyloft backup verify",
                now,
            )

    def _secrets(self, within: timedelta, now: datetime) -> None:
        for info in expiring_secrets(self.state_root / "core.db", within, now):
            state = "has expired" if info.expired(now) else "expires soon"
            self._tell(
                f"secret:{info.scope}/{info.name}:{info.expires_at}",
                f"Secret {info.name} {state}",
                f"Scope {info.scope}, expiry {info.expires_at}. Replace it with: "
                f"skyloft secret set {info.name}",
                now,
                level="warning",
            )

    # -- one message per problem, not one per pass ------------------------------------

    def _told(self) -> dict[str, str]:
        return json.loads(meta_get(self.state_root, TOLD) or "{}")

    def _tell(self, key: str, title: str, body: str, now: datetime, *, level: str = "info") -> None:
        told = {
            k: at
            for k, at in self._told().items()
            if now - datetime.fromisoformat(at) < REPEAT_AFTER
        }
        if key in told:
            return
        self.notifications.send(
            Notification(TRUSTED_PRINCIPAL.id, title, body, level=level, link="#/system")
        )
        meta_set(self.state_root, TOLD, json.dumps(told | {key: now.isoformat()}))

    def _forget(self, key: str) -> None:
        told = self._told()
        if told.pop(key, None):
            meta_set(self.state_root, TOLD, json.dumps(told))
