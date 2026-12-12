# Cloud drive (`drive`)

The user-facing file manager: upload a file from a phone, find it on a laptop, download it
later. Google Drive in shape, self-hosted in substance.

This document is the product spec. It fixes what the user sees, what the module stores,
and which decisions are already made. It complements
[ADR-014](../adr/ADR-014-storage-and-cloud.md): the drive is a module, the contents can
live on a remote backend, the metadata never leaves the instance.

## 1. What the user can do

| Action | Detail |
|---|---|
| Browse | folders, breadcrumb, grid or list view, sort by name/date/size/type |
| Upload | button, drag and drop, phone camera roll, folder upload; resumable |
| Download | single file, several files as a zip, whole folder |
| Preview | images, video (ranged), audio, PDF, text, Markdown; no editing |
| Organise | new folder, rename, move, copy, star, colour-free tags later |
| Delete | move to trash, restore, empty trash; permanent delete is explicit |
| Share | link with expiry, optional password, optional download limit, read-only |
| Search | name, type, date, size, owner; content search later |
| Recover | version history per file, default last 10 versions, restore in one click |
| Quota | instance and per-user usage, warning at 90 %, backend free space |

Everything works on a phone, one-handed, without a keyboard. No desktop client, no sync
folder (ADR-013): the browser uploads and downloads.

## 2. Screens

```
┌──────────────┬────────────────────────────────────────────────────┐
│ Skyloft      │  My files / Photos / 2026            [Upload]  ⋯   │
│              ├────────────────────────────────────────────────────┤
│ ▸ My files   │  □ Name              Size     Modified    Shared   │
│   Recent     │  □ IMG_0421.jpg      4.2 MB   today       —        │
│   Starred    │  □ invoice.pdf       88 KB    yesterday   link     │
│   Shared     │  □ backup/           —        last week   —        │
│   Trash      │                                                    │
│              │                                                    │
│ ───────────  │                                                    │
│ 12.4 / 50 GB │                                                    │
└──────────────┴────────────────────────────────────────────────────┘
```

- **Sidebar** (desktop) / **bottom bar** (phone): My files, Recent, Starred, Shared,
  Trash, quota. In `trusted` mode there is one space and no "Shared with me".
- **Main pane**: grid or list, breadcrumb, drag-and-drop overlay, multi-select with a
  contextual action bar.
- **Preview**: full-screen modal, keyboard arrows, download and share from there.
- **Share dialog**: link, expiry, password, limit, copy button, list of active links.
- **Settings** (operator only): active backend, quota, trash retention, version count.
- **Upload tray**: progress per file, pause/resume, retry, "continue in background" while
  navigating other tabs.

## 3. Data model (module SQLite)

```sql
spaces    (id, name, kind, owner_id NULL, created_at)          -- personal | shared | module
nodes     (id, space_id, parent_id NULL, name, kind,            -- kind: folder | file
           size, mime, checksum, owner_id NULL,
           created_at, updated_at, deleted_at NULL, starred)
versions  (node_id, version, blob_key, size, checksum, created_at)
blobs     (key, backend_id, size, checksum, refcount)           -- content-addressed
shares    (id, node_id, token_hash, password_hash NULL,
           expires_at NULL, max_downloads NULL, downloads, created_at, revoked_at NULL)
backends  (id, kind, label, config_json)                        -- no secret in config_json
```

- A file's **content** is a blob keyed by `sha256`, so uploading the same file twice costs
  one copy and refcounts decide deletion.
- The **tree** is metadata only. It is always local, so listing and searching work even
  when the backend is unreachable.
- Secrets (S3 keys, WebDAV password) go to the core secret store, never to `config_json`.
- `owner_id` is nullable on purpose: an instance with no account must work (ADR-012).
  In `accounts` mode, personal spaces get an owner and quotas become per user.

## 4. Upload pipeline

```
browser ── POST /uploads (name, size, checksum, parent) ──▶ upload id + chunk size
        ── PUT /uploads/{id}?offset=N (binary chunks) ──▶ progress
        ── POST /uploads/{id}/complete ──▶ node created, version 1
```

- Chunks of 8 MiB, resumable after a reconnect: the server keeps received offsets for 24 h.
- Checksum verified server-side before the node is published; a mismatch rejects the upload
  and keeps the tree unchanged.
- Deduplication by checksum: a second upload of the same content creates a node and a
  version pointing at the existing blob.
- Maximum file size is a setting (default 5 GB); uploads over the limit are refused before
  the first byte is stored.
- Nothing is written to the backend without a metadata row in a `pending` state, so a
  crash leaves an orphan blob to garbage-collect, never a node pointing at nothing.

## 5. Download and preview

- Content is streamed **through the core**, same origin, with the guard applied. Provider
  URLs, signed or not, never reach the browser.
- `Range` requests are supported: seeking in a video works without downloading it.
- `Content-Disposition: attachment` for downloads, `inline` for preview.
- Zip on the fly for multi-selection; a folder download streams a zip built server-side.
- Thumbnails are generated on first request (image, video frame, PDF first page) and cached
  in the module state directory, never in the backend.

## 6. Sharing

- A share is a **capability**: a random 32-byte token, hashed at rest, scoped to one node
  (file or folder tree), read-only.
- Options: expiry date, password, maximum downloads. Every option is server-enforced;
  revoking a link is immediate.
- Public link page is minimal: file name, size, preview, download button. No listing of the
  parent folder, no metadata leak.
- Folder shares grant read on the subtree at the moment of the request; a file added later
  is visible through the same link (documented, so nobody is surprised).
- Behind `accounts`: a "Shared with me" view and per-user grants. In `trusted` mode only
  links exist.

Open point for M2: the core guard currently treats every module route as authenticated.
Public share routes need a declared exemption in `module.toml` (for example
`[public] paths = ["/s/{token}"]`), mounted without the principal guard, with the module
validating the token and the core applying rate limiting. To be specified with the SDK,
not improvised in the module.

## 7. Backends

| Backend | Module | Status |
|---|---|---|
| Local disk | built into `drive` | default, zero configuration |
| S3-compatible (R2, B2, MinIO, Scaleway) | `storage-s3` | P3 |
| WebDAV / Nextcloud | `storage-webdav` | later |
| Google Drive | `storage-gdrive` | later, OAuth per instance |

Switching backend is a background migration: copy blobs, verify every checksum, flip the
active backend, keep the old one read-only until the operator deletes it. The tree and the
share links never change, because they reference blob keys, not provider paths.

The local backend is not a toy: it is what most solo instances will use, and what makes the
drive work with no cloud account at all.

## 8. Permissions

| Permission | Floor | Used by |
|---|---|---|
| `drive:read` | guest | browse, preview, download |
| `drive:write` | member | upload, rename, move, delete to trash |
| `drive:share` | member | create and revoke links |
| `drive:admin` | admin | backend settings, quotas, empty trash |

A file owned by another user is not readable unless shared, once `accounts` exists. In
`trusted` mode there is one space and every permission is satisfied by the synthetic owner.

## 9. Non-goals

- A desktop sync folder or a mobile background sync agent (ADR-013).
- Real-time collaborative editing: that is the `sync` module (CRDT), not the drive.
- Google-Docs-style online editors: preview only.
- Media transcoding, EXIF editing, photo AI: later modules, if ever.
- Full-text content search at 1.0: name and metadata search first.
- Being a backup: deleting a file is immediate; `backup-restic` protects the instance.

## 10. Acceptance criteria (P2)

1. Upload a 1 GB file from a phone, interrupt the connection at 60 %, reconnect: the upload
   resumes and the checksum matches.
2. The file appears on a laptop without a refresh, downloads with the same checksum.
3. Delete it, restore it from the trash, download it again: identical.
4. Create a link with a password and an expiry, open it in a private window, revoke it: the
   next request is refused.
5. Move a folder, rename a file: an existing link still resolves, because it points at a
   node id, not a path.
6. Switch the backend from local disk to S3: every checksum verifies, the tree is
   unchanged, the browser never saw a bucket name or a key.
7. A guest can read a shared file and cannot list the parent folder.
