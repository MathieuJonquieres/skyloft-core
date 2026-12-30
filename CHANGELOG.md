# Changelog

Versions follow the [compatibility policy](docs/guides/compatibility.md): within 1.x, a
module that works keeps working.

## Unreleased

- The daily backup is also handed to the module that keeps copies elsewhere.
- A module may require a contract the core itself provides.
- `skyloft module install` and `uninstall` take several modules, and `install` brings the ones
  they require after asking (`--yes` to accept in a script).
- Modules can be listed, installed and removed through the API by an admin
  (`/api/system/registry`, `/api/system/modules/install`, `/remove`): signed ones only, by a key the server
  already trusts. A module comes with everything it needs, or not at all. A removed module
  keeps its data.
- `skyloft registry publish` keeps the newest README next to each module, and says in the index
  what a module needs and has access to.
- A module with Python dependencies can be installed and updated from the browser: in its
  container, the core had nowhere to put the downloads.
- After a module changes from the browser, a core started by `skyloft start` restarts by itself;
  it waited for a restart by hand. An open page no longer holds the stop back.
- Two modules doing the same job: the second one is refused before it is installed.
- A tab in the `instance` group sits above the Inbox.

## 1.1.0

- `skyloft update` alone installs the latest release: it shows what changes, asks, updates the
  core, then the `skyloft` command itself. An instance installed from a clone can use it too.

## 1.0.0

First public release: the core, complete and frozen, without any feature module yet.

- **Install** in one command on Linux (`install.sh`), then `skyloft status`, `stop`, `start`,
  `logs`, `doctor`, `uninstall`.
- **Private by design**: an instance answers on this machine, a LAN or a VPN, never on the
  Internet. It has no login yet: whoever reaches it owns it.
- **Modules**: signed, checked before install, updated and rolled back with their data. One
  that fails never stops the core. `skyloft module new` starts yours, the
  [authoring guide](docs/guides/authoring.md) does the rest.
- **For modules**: a database each, encrypted secrets, jobs and schedules, live events,
  notifications, resumable uploads, generated settings, audit, versioned contracts.
- **Interface** for computer and phone, light and dark, installable.
- **Backups** every day (the last 7 are kept), with verification and restore; core updates
  undone when the new version is not healthy.

Known limits: the published image is for `amd64` only (on ARM, install from a clone); backups
stay on the machine until you copy them elsewhere; the interface is in English; accounts and feature modules come next.
