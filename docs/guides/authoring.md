# Writing a Skyloft module

From an empty folder to a signed release. You need Python 3.13 and
[uv](https://docs.astral.sh/uv/). You do not need a running Skyloft instance: the tests
boot a throwaway core with your module only.

Reference while you read: [module format](../planning/module-format.md) for every
manifest field, [SDK reference](../reference/sdk.md) for every import.

## 1. Scaffold

```sh
uv tool install "skyloft @ git+https://github.com/MathieuJonquieres/skyloft-core"
skyloft module new weather --template tab-job
cd weather
uv sync
uv run pytest
```

`minimal` gives one route; `tab-job` adds a tab, a settings form, a background job and an
hourly schedule. The tests pass before you change anything. What you get:

| Path | What it is | Shipped |
|---|---|---|
| `module.toml` | the manifest: id, version, SDK range, entry, tabs, jobs, access | yes |
| `backend/main.py` | `register(ctx)` returns the router mounted at `/api/m/<id>` | yes |
| `ui/dist/index.js` | the tab, a plain ES module default-exporting a React component | yes |
| `settings.json` | JSON Schema; the core renders the form | yes |
| `tests/` | `skyloft.testing.module_client` over HTTP | no |
| `pyproject.toml`, `.github/` | dev dependencies and CI | no |

## 2. The rules the core enforces

1. **Import from `skyloft.sdk` (and `skyloft.contracts`) only.** Anything else under
   `skyloft.` is internal and may change in a minor release. If you miss something, the
   SDK is incomplete: open an issue rather than reaching inside.
2. **Never import another module.** Talk to it through a contract: declare
   `[requires] contracts = ["devices.inventory@^1.0"]`, then `ctx.contract("devices.inventory")`.
   If nothing provides it, your module is marked `failed` and the core keeps serving.
3. **Every route is denied by default.** Put `@permission("<id>:<action>")` under the route
   decorator and give it a floor in `[access]` (`"weather:read" = "member"`). A route
   without a permission, or a permission without a floor, is reachable by the owner only.
4. **Do not bundle React.** `react`, `react-dom` and `@skyloft/sdk` come from the shell's
   import map; mark them external in your bundler. Everything else, bundle.
5. **Your state lives in `ctx.state_dir` and `ctx.db()`.** You never see the core database
   or another module's files. Uninstall keeps your state; `--purge` removes it. What you can
   rebuild (thumbnails, builds, downloads) goes to `ctx.cache_dir`: never in a backup, and
   the operator may empty it at any time.
6. **A failure stays yours.** An exception in `register` or `health` marks the module
   `failed` with your message; it never takes the core down.

`uv run skyloft module lint .` checks all of this, plus the SDK range and sizes. The CI
runs it, and so does `skyloft module install` on the operator's side: an error blocks.

## 3. No account exists

The default instance has **no users**: one synthetic owner, no login. Accounts are an
optional module installed later. So:

- every route must work for that owner: never look up "the current user" in your own
  table and fail when it is absent;
- persistent data must be valid with no user id; anything per user is an optional column
  or a key that may be the owner's id;
- settings and secrets have an instance-level value; per-user preferences are extra.

The principal is still there when you need it: `ctx.principal` during a request or a
socket (or `caller_from(request)` for the network too) gives `id`, `name` and `role`.
Treat the id as an opaque string. A job remembers who queued it: check permissions for
that principal with `ctx.require("<id>:write", job.principal)`; a denial fails the job
without retry. Personal tokens go through `ctx.set_user_secret` / `ctx.user_secret`
([secrets guide](secrets.md)).

```python
from skyloft.sdk import Request, caller_from, permission


@router.post("/notes")
@permission("notes:write")
def add(request: Request, body: dict) -> dict:
    owner = caller_from(request).principal.id  # the synthetic owner by default
    ...
```

## 4. Public routes

A route reachable without a session (a share link, a webhook) is declared, never
implied. It still answers on the private network only: an Internet service cannot call it
([ADR-016](../adr/ADR-016-private-network-only.md)).

```toml
[public]
paths = ["/s/{token}", "/hooks/forge"]
```

The core mounts these patterns without the guard, throttles them per token (the first
path parameter) or per client address, and the module **validates its own token**:

```python
from skyloft.sdk import HTTPException


@router.get("/s/{token}")
def shared(token: str) -> dict:
    link = find_link(token)  # your table, constant-time compare
    if link is None:
        raise HTTPException(status_code=404, detail="unknown link")
    return {"file": link.name}
```

Before fetching a URL a user gave you (a feed, an avatar, a webhook target), call
`check_url(url)` from the SDK: it refuses loopback, link-local and private addresses
unless you pass them in `allow=[...]`, and returns the addresses it checked.

For webhooks, check the signature with `ctx.webhooks` before acting; a replayed delivery
is refused for you. A pattern listed in `[public]` that no route matches fails the module
at load, with the exact pattern to use.

## 5. Jobs, schedules, events

```toml
[[jobs]]
id = "refresh"
timeout = 60

[[schedules]]
id = "hourly"
job = "refresh"
every = 3600
```

```python
@ctx.job("refresh")
def refresh(job):
    job.progress(50, "fetching")
    ...


ctx.enqueue("refresh", {"city": "Lyon"})
ctx.publish("weather.refreshed", {"at": now}, permission="weather:read")  # SSE to the tab
```

One-shot and dynamic schedules come from code: `ctx.schedule_once`, `ctx.schedule_every`,
`ctx.schedule_cron`.

A job ends; a sampler or a watcher does not. Declare that as a background task instead of a
thread: the core starts it once it serves, restarts it with a growing delay when it raises
(the module shows as `degraded` meanwhile) and cancels it on shutdown.

```python
@ctx.background("sampler")
async def sampler():
    while True:
        await asyncio.to_thread(measure)  # never block the core's event loop
        await asyncio.sleep(10)
```

Notify a person through the core: require `notifications.transport`, send a
`Notification` with a shell link and optional actions, and take the answers. The core
keeps the inbox, delivers live, and holds non-critical messages during quiet hours.

```python
from skyloft.contracts.notifications import Action, Notification

ctx.contract("notifications.transport").send(
    Notification(
        recipient=job.principal,
        title="Forecast ready",
        link="#/m/weather/main",
        actions=(Action("thanks", "Thanks"), Action("note", "Reply", reply=True)),
    )
)
ctx.on_notification_action(lambda answer: ...)  # answer.action, answer.reply
```

**Link to an object.** What follows the tab in a link is handed to your component as
`path`: `#/m/weather/main/lyon` renders `<Main path="lyon" />`, and moving to another object
of the same tab changes the prop without losing the tab's state. Encode ids with
`encodeURIComponent`; it is decoded once for you.

**Badge.** `ctx.badge("main", 3)` shows a counter next to the tab in the menu, live, for
everyone who may open it; `ctx.badge("main", 1, to=principal)` for one person; 0 or `None`
hides it. It lives in memory: set it again when your module starts.

**Files.** `ctx.file_response` and `stream_response` sandbox what they serve: an uploaded
page is displayed but never runs a script. Your own pages belong in the tab bundle.

In the tab, `@skyloft/sdk` covers the rest: `useJob(id)` follows a job live,
`useEvent('weather.*', handler)` receives the module's events, `pickFile` and `upload`
send a photo from the camera roll in resumable chunks. `CopyButton` and `copyText` copy a
command, on plain HTTP too. A tab bundle is only served to roles that may open one of its tabs.

**Look.** Build the page from `PageTitle`, `Stack`, `Row`, `Card`, `Button`, `Field`, `Badge`
and `Icon`: they follow the shell, light or dark, mouse or finger. A checkbox in a `Field` is
drawn as a switch. For your own rules, use the tokens and never a fixed colour:

| Tokens | For |
|---|---|
| `--sky-bg`, `--sky-surface`, `--sky-hover` | the page, a card, what is hovered or selected |
| `--sky-text`, `--sky-muted`, `--sky-link` | text, secondary text, links and icons |
| `--sky-accent` with `--sky-accent-text` | the main button; not a text colour |
| `--sky-success`, `--sky-warning`, `--sky-danger` | text that states a result |
| `--sky-border`, `--sky-input`, `--sky-focus` | lines, the edge of a control, focus |
| `--sky-radius`, `--sky-radius-card`, `--sky-shadow`, `--sky-space`, `--sky-touch` | shapes and sizes |

The tab's `icon` in `module.toml` is one of [these names](../planning/module-format.md#icons).

**Data.** Tables go in `backend/migrations/`, one numbered file per change. The core applies
them at install and update; a file that shipped is never edited, add the next one instead.

```sql
-- backend/migrations/0001_cities.sql
CREATE TABLE cities (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
```

`ctx.db()` opens SQLite with rows readable by name. Close it, and open one per request or
job. Each statement is saved at once; put `BEGIN` and `COMMIT` around those that go together.

```python
from contextlib import closing


@router.post("/cities")
@permission("weather:write")
def add_city(body: dict) -> dict:
    with closing(_ctx.db()) as db:
        new = db.execute("INSERT INTO cities (name) VALUES (?)", (body["name"],)).lastrowid
    _ctx.publish("weather.changed", {"id": new}, permission="weather:read")
    return {"id": new}


@router.get("/cities")
@permission("weather:read")
def cities() -> list[dict]:
    with closing(_ctx.db()) as db:
        return [dict(row) for row in db.execute("SELECT id, name FROM cities ORDER BY name")]
```

`_ctx` is the context the scaffold keeps when the core calls `register`.

## 6. Settings and secrets

`settings.json` is a JSON Schema (string, integer, boolean, enum). Read the effective
values with `ctx.settings`, fresh on every access. Secrets are never in settings: declare
`[permissions] secrets = ["api-key"]`, read with `ctx.secret("api-key")`; the operator
stores it with `skyloft secret set api-key --module weather`.

## 7. Test

```python
from pathlib import Path

from skyloft.testing import assert_conforms, module_client

MODULE = Path(__file__).resolve().parents[1]


def test_status() -> None:
    with module_client(MODULE, role="member") as client:
        assert client.module.state == "ok", client.module.error
        assert client.get("/api/m/weather/status").status_code == 200
```

`role` is `owner`, `admin`, `member` or `guest`: test the denial too. A module that
provides a contract also runs `assert_conforms("<contract>", Provider())`.

## 8. Sign and release

```sh
uv run skyloft module keygen --out ~/.skyloft/weather.key   # once; keep it secret
uv run skyloft module lint .
uv run skyloft module pack . --key ~/.skyloft/weather.key --out dist
```

To see it run, install it in an instance as in the next section.

Publish the public key `keygen` printed, next to your releases. In CI, store the private
key in the repository secret `SKYLOFT_SIGNING_KEY`: the scaffolded workflow signs with it.
`pack` never ships `tests/`, `dist/`, `.github/`, `pyproject.toml` or any `*.key`.

Bump `version` in `module.toml` for every release. Schema changes go in
`backend/migrations/NNNN_name.sql`; they run at install and update, and a failed update
rolls back to the previous version and its data.

## 9. What the operator does

In the instance's directory (`~/skyloft` after [install.sh](deploy.md)):

```sh
skyloft trust add weather-author <public-key>
skyloft module verify weather-0.1.0.tar.gz --trust community    # optional: install does it too
skyloft module install weather-0.1.0.tar.gz --trust community
skyloft start                                                   # the tab appears
skyloft module update weather --from weather-0.2.0.tar.gz --trust community
skyloft module rollback weather
skyloft module uninstall weather
```

`skyloft start` applies an update, a rollback or an uninstall too.

Install verifies the signature and checksums, runs your linter and migrations, calls your
`health`, and only then moves the module into place: complete, or nothing.
