# Secrets: storing, expiring, rotating

Secrets live encrypted in the core database (AES-256-GCM, bound to their scope and name).
Values are never listed, logged, audited or put in an error message.

## Scopes

| Scope | Who sets it | Who reads it |
|---|---|---|
| `instance` | the operator: `skyloft secret set <name>` | the core |
| `module:<id>` | the operator: `skyloft secret set <name> --module <id>` | the module: `ctx.secret(name)` |
| `user:<user>:module:<id>` | the user, through the module's tab: `ctx.set_user_secret` | the module, for that user: `ctx.user_secret(name)` |

A module only reads names it declares in `[permissions] secrets`. In `trusted` mode (no
accounts) the only user is the instance, so `user_secret` reads and writes the
`module:<id>` value. Once `accounts` is installed, each user gets their own.

## Expiry

```sh
skyloft secret set forge-token --module github --expires 2027-06-30
```

The core warns at start from 14 days before the date, and `skyloft doctor` reports it:
a warning while it is upcoming, an error once it has expired. `skyloft secret list` marks
expired names.

## Rotating a value

Set it again: same name, new value, new expiry. Modules read secrets fresh on every call,
so no restart is needed. Revoke the old value at its issuer afterwards.

## Rotating the master key

The master key is `state/secrets.key` (mode 0600), or `SKYLOFT_SECRET_KEY` if set.

```sh
skyloft backup now
systemctl stop skyloft
skyloft secret rotate-key        # re-encrypts every secret, all or nothing
systemctl start skyloft
```

The new key is written to `secrets.key.next`, the database is re-encrypted in one
transaction, then the file replaces the old key. If the process dies in between,
`secrets.key.next` holds the key the database uses: rename it to `secrets.key`. A key that
comes from `SKYLOFT_SECRET_KEY` is rotated where it is defined.

Back the key up apart from the instance: snapshots leave it out unless `--include-key`.
