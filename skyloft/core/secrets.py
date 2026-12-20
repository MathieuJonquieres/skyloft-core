"""Encrypted secret store, scoped by module.

Values are encrypted with AES-256-GCM. The associated data is ``scope\\0name``, so a
ciphertext copied to another scope or renamed no longer decrypts: the scope is bound to
the ciphertext, not only to a column. Metadata (names, dates) stays readable; values are
never listed, logged or put in an error message.

The master key comes from ``SKYLOFT_SECRET_KEY`` (base64, 32 bytes) or from
``state/secrets.key``, created on first use with mode 0600. Losing it loses every secret:
back it up apart from the instance.
"""

from __future__ import annotations

import base64
import binascii
import os
import secrets as stdlib_secrets
import stat
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from skyloft.core.audit import SYSTEM, AuditLog
from skyloft.core.db import connect
from skyloft.core.errors import SecretUnavailable, SkyloftError

KEY_ENV = "SKYLOFT_SECRET_KEY"
KEY_FILE = "secrets.key"
KEY_BYTES = 32
NONCE_BYTES = 12
INSTANCE = "instance"
EXPIRY_WARNING = timedelta(days=14)


class SecretStoreError(SkyloftError):
    pass


def module_scope(module_id: str) -> str:
    return f"module:{module_id}"


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise SecretStoreError(
            "secret: expires_at: naive datetime\n  hint: pass an aware datetime (UTC)"
        )
    return value.astimezone(UTC).isoformat(timespec="seconds")


def _decode_key(raw: str, origin: str) -> bytes:
    try:
        key = base64.b64decode(raw.strip(), validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != KEY_BYTES:
        raise SecretStoreError(
            f"{origin}: master key: not {KEY_BYTES} bytes of base64\n"
            f'  hint: generate one with python -c "import base64,os;'
            f'print(base64.b64encode(os.urandom(32)).decode())"'
        )
    return key


def load_key(state_root: Path) -> bytes:
    """Return the master key from the environment, else from ``state/secrets.key``."""
    env = os.environ.get(KEY_ENV)
    if env:
        return _decode_key(env, KEY_ENV)

    path = state_root / KEY_FILE
    if path.exists():
        if os.name == "posix":
            mode = stat.S_IMODE(path.stat().st_mode)
            if mode & 0o077:
                raise SecretStoreError(
                    f"{path}: mode {mode:o} lets other users read the master key\n"
                    f"  hint: chmod 600 {path}"
                )
        return _decode_key(path.read_text(encoding="ascii"), str(path))

    state_root.mkdir(parents=True, exist_ok=True)
    key = os.urandom(KEY_BYTES)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(base64.b64encode(key).decode("ascii") + "\n")
    return key


@dataclass(frozen=True, slots=True)
class SecretInfo:
    """What a listing may show. There is deliberately no value field."""

    scope: str
    name: str
    created_at: str
    updated_at: str
    expires_at: str | None

    def expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        return datetime.fromisoformat(self.expires_at) <= (now or _now())


class SecretStore:
    def __init__(self, db_path: Path, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise SecretStoreError(f"master key must be {KEY_BYTES} bytes")
        self.db_path = db_path
        self._aead = AESGCM(key)
        self.audit: AuditLog | None = None  # set by the app; tests may leave it off

    def _record(self, action: str, scope: str, name: str | None, outcome: str) -> None:
        if self.audit is not None:
            self.audit.record(
                principal=SYSTEM,
                module=scope.removeprefix("module:") if scope.startswith("module:") else "core",
                action=action,
                target=f"{scope}/{name}" if name else scope,
                outcome=outcome,
            )

    @classmethod
    def open(cls, state_root: Path) -> SecretStore:
        from skyloft.core.db import core_db_path

        return cls(core_db_path(state_root), load_key(state_root))

    @staticmethod
    def _aad(scope: str, name: str) -> bytes:
        return f"{scope}\0{name}".encode()

    def set(self, scope: str, name: str, value: str, *, expires_at: datetime | None = None) -> None:
        if not name or not scope:
            raise SecretStoreError("secret: name: empty\n  hint: give the secret a name")
        nonce = stdlib_secrets.token_bytes(NONCE_BYTES)
        ciphertext = self._aead.encrypt(nonce, value.encode("utf-8"), self._aad(scope, name))
        now = _iso(_now())
        conn = connect(self.db_path)
        try:
            conn.execute(
                "INSERT INTO secrets (scope, name, nonce, ciphertext, created_at, updated_at, "
                "expires_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (scope, name) DO UPDATE SET nonce = excluded.nonce, "
                "ciphertext = excluded.ciphertext, updated_at = excluded.updated_at, "
                "expires_at = excluded.expires_at",
                (scope, name, nonce, ciphertext, now, now, _iso(expires_at)),
            )
        finally:
            conn.close()
        self._record("secret.write", scope, name, "ok")

    def get(self, scope: str, name: str) -> str:
        """Decrypt one secret. Every attempt is audited (name only, never the value)."""
        try:
            value = self._get(scope, name)
        except SecretUnavailable:
            self._record("secret.read", scope, name, "missing")
            raise
        except SecretStoreError:
            self._record("secret.read", scope, name, "error")
            raise
        self._record("secret.read", scope, name, "ok")
        return value

    def _get(self, scope: str, name: str) -> str:
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT nonce, ciphertext FROM secrets WHERE scope = ? AND name = ?",
                (scope, name),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            hint_scope = "" if scope == INSTANCE else f" --module {scope.removeprefix('module:')}"
            raise SecretUnavailable(
                f"secret '{name}' is not set in scope '{scope}'.\n"
                f"  hint: skyloft secret set {name}{hint_scope}"
            )
        try:
            plain = self._aead.decrypt(row["nonce"], row["ciphertext"], self._aad(scope, name))
        except InvalidTag:
            raise SecretStoreError(
                f"secret '{name}' in scope '{scope}' cannot be decrypted: wrong master key or "
                f"tampered record.\n"
                f"  hint: check {KEY_ENV} or state/{KEY_FILE}; otherwise set the secret again"
            ) from None
        return plain.decode("utf-8")

    def delete(self, scope: str, name: str) -> bool:
        conn = connect(self.db_path)
        try:
            cur = conn.execute("DELETE FROM secrets WHERE scope = ? AND name = ?", (scope, name))
        finally:
            conn.close()
        self._record("secret.delete", scope, name, "ok" if cur.rowcount else "missing")
        return cur.rowcount > 0

    def purge(self, scope: str) -> int:
        """Remove every secret of a scope (``uninstall --purge``)."""
        conn = connect(self.db_path)
        try:
            count = conn.execute("DELETE FROM secrets WHERE scope = ?", (scope,)).rowcount
        finally:
            conn.close()
        self._record("secret.purge", scope, None, "ok")
        return count

    def list(self, scope: str | None = None) -> list[SecretInfo]:
        query = "SELECT scope, name, created_at, updated_at, expires_at FROM secrets"
        params: tuple[str, ...] = ()
        if scope is not None:
            query += " WHERE scope = ?"
            params = (scope,)
        conn = connect(self.db_path)
        try:
            rows = conn.execute(query + " ORDER BY scope, name", params).fetchall()
        finally:
            conn.close()
        return [SecretInfo(**dict(row)) for row in rows]

    def expiring(
        self, within: timedelta = EXPIRY_WARNING, now: datetime | None = None
    ) -> list[SecretInfo]:
        """Secrets already expired or expiring within ``within``, soonest first."""
        limit = (now or _now()) + within
        due = [
            info
            for info in self.list()
            if info.expires_at and datetime.fromisoformat(info.expires_at) <= limit
        ]
        return sorted(due, key=lambda info: info.expires_at or "")
