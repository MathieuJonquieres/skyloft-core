# ADR-014 — Storage, backup and the cloud

- **Status**: Accepted (2026-12-12)
- **Date**: 2026-12-12
- **Depends on**: [ADR-009](ADR-009-core-modules-and-sdk.md), [ADR-011](ADR-011-distribution-and-security.md)

## Context

The core and its modules produce state that must survive a dead disk: the core database,
one SQLite file per module, user documents, chat history, agent workspaces.

Users want that state somewhere else too — an S3 bucket, Backblaze, a NAS, OneDrive, a
VPS. "Cloud for the data" can mean three very different things, and conflating them is
how people lose data:

| Meaning | What it implies | Risk |
|---|---|---|
| **A. Offsite copy** (backup) | local stays authoritative, cloud holds snapshots | low |
| **B. Cloud as primary storage** | the live files live remotely, the host is stateless | high |
| **C. Cloud-hosted instance** | Skyloft runs on a VPS instead of a home server | none, it is just a location |

This ADR accepts A unconditionally, B only for user documents, and notes that C changes
nothing in the architecture.

## Decision

### 1. Local disk is the source of truth

The core database and every module database live on local storage. Not on NFS, not on
SMB, not on a mounted object store, not on a synced folder.

SQLite on a network filesystem corrupts under concurrent access, and POSIX locking over
object storage does not exist. This is not a preference, it is a correctness rule.

### 2. Two distinct concerns, two contracts

| Concern | Contract | Nature |
|---|---|---|
| **Backups** | `backup.target` | consistent snapshot of core + module state, uploaded as an immutable artifact |
| **User documents** | `files.storage` | arbitrary files, content-addressed, may be replicated |

A backup is not a file sync, and a file sync is not a backup: a sync propagates
deletions, a backup preserves history.

### 3. Cloud is reached through a module, never hardcoded

The core provides `backup.engine` (snapshot, retention policy, verification). A module
provides a destination:

```toml
[module]
id = "backup-restic"

[provides]
contracts = ["backup.target"]
```

First-party candidates, in build order:

| Module | Backends covered | Mechanism |
|---|---|---|
| `backup-restic` | S3, B2, R2, MinIO, SFTP, REST, local USB | `restic` CLI (already used in v1) |
| `backup-rclone` | ~70 providers: Drive, OneDrive, Dropbox, WebDAV, S3… | `rclone` CLI |
| `storage-cloud` | user documents on S3-compatible or WebDAV | SDK or CLI, optional |

**Why a CLI and not an SDK per provider**: `restic` gives encryption, deduplication,
retention and verification; `rclone` gives breadth. Both are the source of truth for
their own formats. Writing an S3 client, a WebDAV client and a Drive client by hand would
be three times the work for a worse result.

### 4. Encrypt before upload, and prove the restore

- The client (the server) encrypts: `restic` repositories are encrypted with a key that
  never leaves the instance. A `backup-s3` module without encryption must not be the
  default.
- Keys are scoped secrets (`secret("backup:restic:password")`), declared in the manifest,
  never readable by another module.
- A backup that has never been restored is a rumour: `skyloft backup verify` restores the
  latest snapshot into a scratch directory and checks the hashes. It runs in the schedule,
  not only on demand.
- Retention is explicit: `keep-daily`, `keep-weekly`, `keep-monthly`, with a visible
  estimated size before the first run.

### 5. B is allowed only for user documents, never for databases

`storage-cloud` may keep user documents remote, with these constraints:

- the local cache stays authoritative for the session;
- no live multi-writer editing over the network (conflicts are resolved by the sync
  module, not by the storage layer);
- a missing network degrades to "documents unavailable", never to "documents deleted";
- the module is off by default and its latency is shown in the UI.

Module databases, agent workspaces and the core DB always stay local.

### 6. C changes nothing

Running Skyloft on a VPS is a deployment choice. The same rule applies: the VPS disk is
local storage; the cloud is a copy.

### 7. Restore is a product feature, not a runbook

```sh
skyloft backup now                # snapshot + upload, prints size and duration
skyloft backup list               # snapshots, remote and local
skyloft backup verify             # restore into a scratch dir and compare hashes
skyloft restore <snapshot>        # stop, restore, migrate, start
```

RPO and RTO are stated in the docs, not implied: default schedule is daily, RPO 24 h,
RTO target 30 min on the same hardware.

### 8. The 3-2-1 rule is the acceptance test

Two copies on different media, one of them offsite. The default `skyloft init` asks for a
local target (USB or second disk) and offers to add a remote one; `doctor` warns when only
one copy exists.

## Consequences

- The instance never depends on the network to boot. A dead internet link degrades
  features, never data.
- Bandwidth and cost are the operator's: a first full upload of a large workspace is
  slow, and incremental snapshots are deduplicated.
- Key management becomes critical: losing the restic password loses the backups. The
  password is part of the instance secret set and must be exported at `init`.
- `storage-cloud` is the only place where latency is user-visible, and it is opt-in.
- Restore must be tested on a real machine before 1.0, not assumed.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Cloud as primary database store | SQLite over object storage or NFS corrupts; latency is unacceptable. |
| Mounting S3 as a filesystem (`s3fs`, `rclone mount`) for the data directory | locking and consistency are not guaranteed; failures look like data loss. |
| One hand-written SDK per provider | three clients to maintain, no encryption, no dedup, no verification. |
| `rsync` to a remote host | no deduplication, no encryption, no history, deletion propagation. |
| File sync as backup | a sync propagates deletions; it is not a backup. |
| Database replication between instances | out of scope: one instance, one authoritative disk (no federation). |

## Follow-ups

- M5: `backup-restic` as the first target module, plus `skyloft backup verify`.
- M8 (optional): `storage-cloud` for user documents.
- ADR-012 interaction: a backup password is an instance secret, not a per-user secret.
