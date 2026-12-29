"""Long-running tasks of modules, supervised by the core (``ctx.background``).

A job has an end: it is queued, retried, recorded. A sampler, a watcher or a connection kept
open has none, and a module must not start a thread of its own for it: nobody would restart
it, stop it or see it fail. Here each task is an ``async`` function the core starts once it
serves, restarts with a growing delay when it raises, and cancels on shutdown.

A crash marks the module ``degraded``, never the core; the mark goes away once the task has
run for a while. A function that returns is finished and is not started again.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from skyloft.core.errors import SkyloftError
from skyloft.core.logs import module_var, request_id_var
from skyloft.core.manifest import KEBAB

log = logging.getLogger(__name__)

FIRST_DELAY_S = 1.0
MAX_DELAY_S = 60.0
HEALTHY_AFTER_S = 60.0  # running this long: earlier crashes are forgiven
STOP_GRACE_S = 10.0

Handler = Callable[[], Awaitable[None]]


@dataclass(slots=True)
class BackgroundTask:
    module: str
    name: str
    handler: Handler
    state: str = "waiting"  # waiting, running, restarting, done, stopped
    restarts: int = 0
    last_error: str | None = None
    since: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "state": self.state,
            "restarts": self.restarts,
            "last_error": self.last_error,
            "since": self.since,
        }

    def enter(self, state: str) -> None:
        self.state = state
        self.since = datetime.now(UTC).isoformat(timespec="seconds")


class BackgroundTasks:
    def __init__(
        self,
        *,
        first_delay: float = FIRST_DELAY_S,
        max_delay: float = MAX_DELAY_S,
        healthy_after: float = HEALTHY_AFTER_S,
        stop_grace: float = STOP_GRACE_S,
    ) -> None:
        self.first_delay = first_delay
        self.max_delay = max_delay
        self.healthy_after = healthy_after
        self.stop_grace = stop_grace
        self.on_failure: Callable[[str, str], None] | None = None  # (module, message)
        self.on_recovery: Callable[[str], None] | None = None
        self._specs: dict[tuple[str, str], BackgroundTask] = {}
        self._running: list[asyncio.Task[None]] = []

    def register(self, module: str, name: str, handler: Handler) -> None:
        where = f"background task '{name}' of module '{module}'"
        if not KEBAB.match(name):
            raise SkyloftError(f"{where}: the name must be kebab-case, e.g. 'sampler'")
        if not inspect.iscoroutinefunction(handler):
            raise SkyloftError(
                f"{where}: not an async function\n"
                "  hint: declare it with `async def`; run blocking calls in asyncio.to_thread()"
            )
        if (module, name) in self._specs:
            raise SkyloftError(f"{where}: declared twice\n  hint: give each task its own name")
        self._specs[module, name] = BackgroundTask(module, name, handler)

    def forget(self, module: str) -> None:
        """Drop the tasks of a module that did not load."""
        for key in [key for key in self._specs if key[0] == module]:
            del self._specs[key]

    def describe(self, module: str) -> list[dict[str, object]]:
        return [task.to_dict() for key, task in sorted(self._specs.items()) if key[0] == module]

    # -- lifecycle -------------------------------------------------------

    def start(self) -> None:
        self._running = [
            asyncio.create_task(self._supervise(task), name=f"skyloft-{task.module}-{task.name}")
            for task in self._specs.values()
        ]

    async def stop(self) -> None:
        """Cancel every task and give each the same few seconds to clean up."""
        running, self._running = self._running, []
        for task in running:
            task.cancel()
        if not running:
            return
        _, late = await asyncio.wait(running, timeout=self.stop_grace)
        for task in late:
            log.warning("%s ignored the shutdown for %g s", task.get_name(), self.stop_grace)

    async def _supervise(self, task: BackgroundTask) -> None:
        # Its own asyncio task: these values cover the handler, its logs and notifications.
        module_var.set(task.module)
        request_id_var.set(f"bg:{task.name}")
        current = asyncio.current_task()
        assert current is not None
        delay = self.first_delay

        def healthy() -> None:
            nonlocal delay
            delay = self.first_delay
            if task.last_error is not None:
                task.last_error = None
                if self.on_recovery is not None and not self._failing(task.module):
                    self.on_recovery(task.module)

        while True:
            task.enter("running")
            timer = asyncio.get_running_loop().call_later(self.healthy_after, healthy)
            try:
                await task.handler()
            except asyncio.CancelledError:
                if current.cancelling():
                    task.enter("stopped")
                    raise
                error = "cancelled itself"
            except (Exception, SystemExit) as exc:
                log.warning("background task '%s' failed", task.name, exc_info=True)
                error = f"{type(exc).__name__}: {exc}"
            else:
                task.enter("done")
                return
            finally:
                timer.cancel()

            task.last_error = error[:500]
            task.restarts += 1
            task.enter("restarting")
            if self.on_failure is not None:
                self.on_failure(task.module, f"{task.name}: {task.last_error}")
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                task.enter("stopped")
                raise
            delay = min(delay * 2, self.max_delay)

    def _failing(self, module: str) -> bool:
        return any(t.last_error for key, t in self._specs.items() if key[0] == module)
