# Releasing the core

## Once: the official signing key

Done for `skyloft-project`. To create another one, on a trusted machine, never in CI:

```sh
skyloft module keygen --out official.key
```

1. Add the printed public key to `skyloft/trust/official.keys` as
   `skyloft-project <public key>` and commit it. Artifacts signed with it install as
   `official`.
2. Store the private key as the repository secret `SKYLOFT_OFFICIAL_KEY`, keep an offline
   copy, then delete `official.key`.

## Each release

1. `docs/plan/STATUS.md` has nothing in progress for the release; CI is green on `main`.
2. Bump `version` in `pyproject.toml` (and `SDK_VERSION` in `skyloft/__init__.py` if the
   SDK changed: minor for additions, major for removals). Describe the version in
   `CHANGELOG.md`: its section becomes the text of the release.
3. `uv run python scripts/scan_personal_data.py --history` is clean.
4. Tag `vX.Y.Z` and push the tag. `.github/workflows/release.yml` then:
   - refuses a tag that is not the version in the code, or has no changelog section;
   - runs the tests and the personal-data scan;
   - builds the wheel and sdist;
   - packs `hello` with the official key, checks that the core accepts it as `official`, and
     publishes it into a static registry (`registry.tar.gz`). Without the secret it stops
     here, before anything is public: add it and run the job again;
   - pushes `ghcr.io/<owner>/skyloft:<tag>`;
   - attaches everything to the GitHub release.
5. Unpack `registry.tar.gz` into the `skyloft-registry` repository and push it. Its
   `registry.json` URL is the core's default `registry_url`.
6. The first time, make the `skyloft` package public (GitHub, **Packages**, package
   settings): a new package may start private, and `skyloft start` could not pull it.
7. On a machine that is not yours: `install.sh` from the release, then
   `skyloft module install hello`.

## A static registry by hand

```sh
uv run skyloft module pack modules/hello --key official.key --out dist
uv run skyloft registry publish dist/hello-0.1.0.tar.gz --dir registry
python -m http.server --directory registry 8080   # SKYLOFT_REGISTRY_URL=http://127.0.0.1:8080/registry.json
```

Published versions are immutable: the same version with other bytes is refused.

## Rotating the official key

Add the new public key to `skyloft/trust/official.keys` next to the old one and release.
Sign the following releases with the new key. Remove the old line one major later. A
compromised key is removed at once, in a patch release, and its artifacts must be
re-signed.

## Offline installs

The registry client caches the last `registry.json` and every artifact by sha256 under
`state/cache/`. Without network it resolves from that copy, and a re-install needs no
download. On an air-gapped host, install from a file:
`skyloft module install hello-0.1.0.tar.gz`.
