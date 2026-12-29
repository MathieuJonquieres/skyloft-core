# Threat model — core 1.0

What the core defends, against whom, and where it stops. Every threat has a test that
proves the defence, or an accepted limit stated plainly. `tests/test_threat_model.py`
checks that each test named here exists.

## Assets and boundaries

- **State**: `state/` (core database, module databases, encrypted secrets, uploads) and
  the master key `state/secrets.key`.
- **Authority**: the principal on each request (synthetic owner in `trusted` mode, users
  once `accounts` is installed) and the permission floors in `[access]`.
- **Code**: the core and installed modules. In-process modules run in the core's Python
  process with its privileges. This is the largest accepted limit (U5 below).

Attackers considered: a stranger on the network, a guest or member exceeding their role,
the author of an untrusted module, a compromised registry, and a stolen link or token.

## Untrusted module

| ID | Threat | Defence | Proof |
|---|---|---|---|
| U1 | Tampered or re-signed artifact | checksums of every file + Ed25519 signature, before anything is written | `tests/test_artifacts.py::test_a_tampered_file_is_rejected_before_anything_is_written`, `tests/test_artifacts.py::test_re_signed_by_a_stranger_is_rejected` |
| U2 | Unsigned or community module installed silently | `official` only by default; `--trust community` is explicit; local keys are never official | `tests/test_artifacts.py::test_unsigned_or_community_needs_explicit_trust`, `tests/test_artifacts.py::test_local_keys_are_never_official` |
| U3 | Archive escape (`..`, absolute paths, links, devices) | members checked before extraction | `tests/test_artifacts.py::test_extra_and_unsafe_members_are_rejected` |
| U4 | Module reaching core internals or another module | lint refuses `skyloft.*` outside the SDK and `modules.*`, at install too | `tests/test_lint.py::test_forbidden_python_imports`, `tests/test_lint.py::test_install_refuses_an_artifact_that_fails_lint` |
| U5 | Malicious in-process Python code | — | Accepted: an in-process module can do anything the core process can. Installation is the trust decision (U1, U2); `[permissions] net/exec` are declarations until container modules enforce them (P08-07). |
| U6 | Module crash or hang takes the core down | load, health and register failures mark the module `failed` | `tests/test_loader.py::test_a_failing_healthcheck_does_not_kill_the_core`, `tests/test_conformance.py::test_crash_and_container_fixtures` |
| U7 | Module reads another module's secrets | secret scope fixed to the module, names limited to declared patterns | `tests/test_secrets.py::test_module_reads_only_its_declared_scope`, `tests/test_secrets.py::test_scope_isolation` |
| U8 | Module UI calls other modules' APIs as the user | — | Accepted: every bundle runs in the shell's origin with the user's session. Floors limit what that user can do; a module is trusted code (U5). |
| U9 | A module's own React or remote script | manifest refuses a bundled React; lint flags remote imports; CSP blocks them | `tests/test_manifest.py::test_module_may_not_ship_its_own_react`, `tests/test_lint.py::test_ui_imports_outside_the_import_map`, `tests/test_edge.py::test_every_response_carries_the_security_headers` |

## Authority and stolen credentials

| ID | Threat | Defence | Proof |
|---|---|---|---|
| A1 | Guest or member calls a route above their role | floors enforced by the core on every route | `tests/test_api.py::test_guest_is_denied_a_member_permission`, `tests/test_api.py::test_a_route_without_permission_is_denied_to_non_owners` |
| A2 | Operator endpoints reached by a non-owner | `/api/system/*` is owner-only | `tests/test_api.py::test_system_endpoints_are_operator_only` |
| A3 | Forged `X-Forwarded-*` to look local or secure | honoured only from listed proxies | `tests/test_edge.py::test_forwarded_headers_from_anyone_else_are_ignored` |
| A4 | Stolen session keeps live streams | revocation closes the principal's sockets | `tests/test_websocket.py::test_revoked_session_closes_the_socket` |
| A5 | Stolen share link brute-forced or abused | module validates its token; the core throttles per token | `tests/test_public_routes.py::test_same_token_is_throttled`, `tests/test_public_routes.py::test_undeclared_public_path_fails_the_module` |
| A6 | Replayed or forged webhook | HMAC over timestamp + body, 5-minute window, replay cache that survives restarts | `tests/test_webhooks.py::test_altered_payload_or_wrong_secret`, `tests/test_webhooks.py::test_replay_survives_a_restart` |
| A7 | Flooding a principal's routes | per-principal token bucket | `tests/test_public_routes.py::test_principal_rate_limit` |
| A8 | The instance, which has no login in `trusted` mode, reached from the Internet | private listen address only; public visitors, foreign host names and changes asked by other sites refused by the core (ADR-016) | `tests/test_private_network.py::test_a_public_listen_address_is_refused`, `tests/test_private_network.py::test_a_visitor_from_the_internet_is_refused`, `tests/test_private_network.py::test_a_foreign_domain_pointed_at_the_instance_is_refused` |
| A9 | Cross-site requests | CORS off, CSP `frame-ancestors 'self'` and `form-action 'self'`; changes and sockets with a foreign `Origin` refused | `tests/test_private_network.py::test_another_site_cannot_change_anything`, `tests/test_edge.py::test_cors_is_off`, `tests/test_edge.py::test_every_response_carries_the_security_headers` |
| A10 | A browser session runs commands on the host through the instance update | the API only writes a request file; the host's updater runs the fixed transaction; admin-only; versions validated, downgrades refused | `tests/test_instance_update.py::test_an_admin_requests_an_update_and_nothing_runs_in_the_core`, `tests/test_instance_update.py::test_bad_or_older_versions_are_refused` |
| A13 | Someone on the same private network | — | Accepted: until `accounts` exists, everybody who reaches the instance owns it. Restrict access with the VPN's or firewall's rules; `init` warns when it listens beyond loopback. |
| A11 | Spoofed identity sent to a container module | the core drops client `X-Skyloft-*` headers and sets the principal after its guard; container services have no host port | `tests/test_container_runtime.py::test_requests_reach_the_container_with_the_principal` |
| A12 | A container module reaches the host (bind mount in any syntax, host namespace, root) | the fragment is refused: no `volumes`, no root, a list of refused keys; two directories are mounted by the core itself | `tests/test_deploy.py::test_unsafe_fragments_are_refused` |

## Malicious upload and traversal

| ID | Threat | Defence | Proof |
|---|---|---|---|
| T1 | Oversized body exhausts memory or disk | body limit before reading, chunk cap, declared size, quota | `tests/test_uploads.py::test_body_over_the_limit_is_refused_before_reading`, `tests/test_uploads.py::test_chunk_past_declared_size_is_refused_before_writing`, `tests/test_uploads.py::test_create_checks_size_permission_and_quota` |
| T2 | Reading or finishing someone else's upload | uploads are private to their principal | `tests/test_uploads.py::test_uploads_are_private_to_their_principal` |
| T3 | Claiming an upload outside the module's state | destination resolved inside `state/modules/<id>` | `tests/test_uploads.py::test_claim_cannot_leave_the_module_state` |
| T4 | Hostile file name | the name is metadata only; storage uses the upload id | `tests/test_uploads.py::test_a_hostile_filename_is_only_metadata` |
| T5 | Path traversal in served files | shell assets, module bundles and `ctx.file_response` resolve inside their root | `tests/test_shell.py::test_asset_traversal_is_refused`, `tests/test_edge.py::test_module_bundle_is_served_from_its_namespace`, `tests/test_streaming.py::test_download_disposition_and_traversal` |
| T6 | Uploaded HTML, SVG or script run in the origin | served files carry `Content-Security-Policy: sandbox` without any script source, and `nosniff` | `tests/test_user_files.py::test_an_uploaded_page_opened_inline_runs_no_script`, `tests/test_user_files.py::test_every_served_file_is_sandboxed_except_pdf` |
| T7 | Malicious backup archive on restore | `tarfile` data filter, every file's hash checked, newer schemas refused | `tests/test_backup.py::test_corrupted_archive_is_detected`, `tests/test_backup.py::test_future_core_schema_is_refused` |

## SSRF

| ID | Threat | Defence | Proof |
|---|---|---|---|
| S1 | Compromised registry index aims the core at internal addresses | artifact URLs must share the registry's origin, or be https to a public host | `tests/test_artifacts.py::test_a_registry_index_cannot_aim_the_core_at_internal_addresses`, `tests/test_artifacts.py::test_download_refuses_before_any_request` |
| S2 | A module fetching internal URLs on a user's behalf | `skyloft.sdk.check_url` resolves the host and refuses loopback, link-local, private and reserved addresses unless declared; contracts resolve addresses per caller network | `tests/test_outbound.py::test_internal_destinations_are_refused`, `tests/test_outbound.py::test_declared_exceptions_by_host_or_network`, `tests/test_contracts_versioned.py::test_caller_network_is_derived_by_the_core` |
| S3 | Redirects from an allowed host to an internal one | — | Accepted: `urllib` follows redirects. The downloaded bytes must still match the index's sha256 and signature, so nothing is installed, but the request happens. Revisit if the registry fetch gains credentials. |

## Exfiltration

| ID | Threat | Defence | Proof |
|---|---|---|---|
| E1 | Secrets readable on disk | AES-GCM per record, bound to its scope; key file `0600` | `tests/test_secrets.py::test_no_plaintext_on_disk`, `tests/test_secrets.py::test_record_moved_to_another_scope_does_not_decrypt`, `tests/test_secrets.py::test_readable_key_file_is_refused` |
| E2 | Secrets in logs, audit, CLI output or settings | values never written; secret fields hidden from settings reads | `tests/test_audit.py::test_secret_read_produces_a_row_without_the_value`, `tests/test_secrets.py::test_cli_set_list_rm_never_prints_value`, `tests/test_ui_sdk.py::test_module_settings_are_readable_without_their_secrets` |
| E3 | Backups carrying the master key | key excluded unless `--include-key` | `tests/test_backup.py::test_key_only_when_asked` |
| E4 | Fields above the caller's network or role | the core redacts every contract result | `tests/test_contracts_versioned.py::test_the_core_strips_fields_above_the_caller` |
| E5 | Stack traces or internals in errors | one error envelope, no traceback | `tests/test_error_envelope.py::test_unhandled_module_exception_returns_the_envelope` |
| E6 | Private key shipped inside an artifact | `pack` never includes `*.key` / `*.pem` | `tests/test_scaffold.py::test_scaffold_pack_install_on_a_clean_instance` |
| E7 | A module's database opened by another module | separate files per module | `tests/test_module_db.py::test_module_database_is_not_the_core_database` (in-process isolation is by convention: U5) |

## Supply chain

| ID | Threat | Defence | Proof |
|---|---|---|---|
| C1 | Drifting dependencies | `uv.lock` pinned, CI installs with `--frozen` | CI: `uv sync --extra dev --frozen` |
| C2 | Known-vulnerable dependency | `pip-audit` over every pinned package in CI | CI: "Dependency audit" step |
| C3 | Hand-edited lockfile or modules | `skyloft.lock` checksum, drift reported at boot and by `doctor` | `tests/test_lockfile.py::test_a_hand_edited_lock_is_refused`, `tests/test_lockfile.py::test_boot_warns_about_drift_and_keeps_serving` |
