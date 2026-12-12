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

### 2. Three distinct concerns, three contracts

| Concern | Contract | Nature |
|---|---|---|
| **Backups** | `backup.target` | consistent snapshot of core + module state, uploaded as an immutable artifact |
| **User files** | `files.storage` | the product's "cloud drive": folders, uploads, downloads, sharing |
| **Blob backends** | `files.backend` | where file *contents* physically live: local disk, S3-compatible, WebDAV, Google Drive |

A backup is not a file sync, and a file sync is not a backup: a sync propagates
deletions, a backup preserves history. The drive and the backup engine may point at the
same provider, but never at the same bucket or repository: a backup archive must not be
browsable from the drive, and a deleted file must not delete a snapshot.

### 2b. The drive is the product's cloud interface

"Cloud like Google Drive" means one thing in the UI and three things underneath:

```
browser  ──  drive (module)  ──  files.storage  ──  metadata (local SQLite)
                                     │
                                     └── files.backend ── local disk
                                                        S3 / R2 / B2 / MinIO
                                                        WebDAV / Nextcloud
                                                        Google Drive
```

The user sees folders, upload, download, preview, search, trash and share links. They
never see a bucket, a key or an endpoint. Uploading a photo from a phone, closing the
browser, and downloading it the next day is the acceptance test — not "an object exists
in a bucket".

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

| Module | Role | Mechanism |
|---|---|---|
| `drive` | the file UI; provides `files.storage` | FastAPI + React; local-disk backend built in |
| `storage-s3` | blob backend: S3, R2, B2, MinIO | SDK, presigned-free (proxied) |
| `storage-webdav` | blob backend: WebDAV, Nextcloud | HTTP |
| `backup-restic` | instance backups to S3, B2, R2, MinIO, SFTP, USB | `restic` CLI (already used in v1) |
| `backup-rclone` | instance backups to ~70 providers | `rclone` CLI |

**Why a CLI for backups and an SDK for the drive**: backups need encryption,
deduplication, retention and verification over an opaque repository — `restic` is that
product. The drive needs random access to individual files, ranged reads for video and
per-file sharing — a repository format is the wrong tool there. Two concerns, two
mechanisms, deliberately.

### 4. Encrypt before upload, and prove the restore

- The client (the server) encrypts backups: `restic` repositories are encrypted with a key
  that never leaves the instance. A backup module without encryption must not be the
  default.
- Drive contents are encrypted at rest by the backend (S3 SSE, provider-side encryption) and
  in transit by HTTPS. A per-folder "vault" with client-side keys is a later opt-in, not a
  reason to block v1.
- Keys are scoped secrets (`secret("backup:restic:password")`,
  `secret("storage:s3:secret_key")`), declared in the manifest, never readable by another
  module.
- A backup that has never been restored is a rumour: `skyloft backup verify` restores the
  latest snapshot into a scratch directory and checks the hashes. It runs in the schedule,
  not only on demand.
- Retention is explicit: `keep-daily`, `keep-weekly`, `keep-monthly`, with a visible
  estimated size before the first run.

### 5. B is allowed for user files, never for databases

A drive may keep file **contents** remote, with these constraints:

- metadata (names, folders, ownership, shares, versions) stays in the module's local
  SQLite; only blobs go remote, so the tree is always listable and searchable;
- the local disk keeps a bounded cache, and a missing network degrades to "this file is
  unavailable right now", never to "this file is deleted";
- no live multi-writer editing over the network; conflicts are the sync module's problem,
  not the storage layer's;
- latency and upload progress are visible in the UI, and the backend is a per-instance
  setting the operator can change without losing files.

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
- The drive is the one place where network latency is user-visible. It shows progress and
  degrades per file, and the backend is swappable without touching the tree.
- Restore must be tested on a real machine before 1.0, not assumed.
- A drive does not replace backups: deleting a folder is instant and permanent. The backup
  module protects the instance, the drive protects nothing by itself.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Cloud as primary database store | SQLite over object storage or NFS corrupts; latency is unacceptable. |
| Mounting S3 as a filesystem (`s3fs`, `rclone mount`) for the data directory | locking and consistency are not guaranteed; failures look like data loss. |
| One hand-written SDK per provider | three clients to maintain, no encryption, no dedup, no verification. |
| `rsync` to a remote host | no deduplication, no encryption, no history, deletion propagation. |
| File sync as backup | a sync propagates deletions; it is not a backup. |
| A desktop sync folder (Drive/Dropbox style) | violates ADR-013: it is a client to install and a second source of truth. Upload and download stay in the browser. |
| Database replication between instances | out of scope: one instance, one authoritative disk (no federation). |

## Follow-ups

- P2: `drive` with its local-disk backend first (it unblocks `ide`, `projects`, `agents`,
  `chat`), then `storage-s3` as the first remote backend.
- P6: `backup-restic` as the first backup target, plus `skyloft backup verify`.
- Later modules (optional): `storage-webdav`, `storage-gdrive`, per-folder encryption ("vault").
- ADR-012 interaction: a backup password is an instance secret, not a per-user secret;
  drive quotas and shares are per user once `accounts` exists.
