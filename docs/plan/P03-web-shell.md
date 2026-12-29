# P03 — Web shell

Goal: the browser is the only client. The shell loads module bundles at runtime, with one
React instance and no rebuild when a module is added.

### P03-01 ✅ Serve the shell from the core, same origin (deps: P02-06)
- **Do**: static SPA at `/`, history fallback, cache headers for hashed assets.
- **Verify**: `GET /` returns the shell; no CORS in the response.
- **Notes**: No separate front-end host, ever. Shell lives in `skyloft/web`; hashed assets are immutable, `index.html` revalidates.

### P03-02 ✅ Import map with pinned singletons (deps: P03-01)
- **Do**: `react`, `react-dom`, `@skyloft/sdk` pinned; module bundles mark them external.
- **Verify**: a fixture importing React twice still runs one instance.
- **Notes**: The import map is generated, not hand-edited. Built by `shell.py` from the hashed assets;
  React 19.1.0 vendored by `scripts/vendor_ui.py`; Playwright test in `test_import_map.py`.

### P03-03 ✅ Runtime tabs and per-tab error boundary (deps: P03-02)
- **Do**: read `/api/system/modules`, group/order/audience, lazy ESM load per tab.
- **Verify**: adding `hello` shows a tab without rebuilding the shell.
- **Notes**: A broken bundle blanks its tab only, never the shell. `GET /api/shell/tabs` (role → `allowed`);
  bundle default export = React component; `tabs.js` boundary; Playwright test.

### P03-04 ✅ UI SDK: hooks and API client (deps: P03-03, P02-03)
- **Do**: `usePrincipal`, `usePermission`, `api`, `useSettings`, toast/dialog primitives.
- **Verify**: `hello` uses the SDK and a non-owner sees the tab disabled correctly.
- **Notes**: Modules never import shell internals. `skyloft-sdk.js` + `/api/shell/{me,permissions,settings}`;
  Playwright fixture covers it; `hello` adopts it in P03-06.

### P03-05 ✅ PWA manifest, offline banner, mobile layout (deps: P03-01)
- **Do**: installable shell, service worker caching the shell only, safe areas; a new
  shell build is detected and the user is offered a reload, never swapped silently.
- **Verify**: Lighthouse installability; offline shows a banner, not stale data.
- **Notes**: HTTPS required; `doctor` reports degraded features in P08. Lighthouse replaced by CDP
  `Page.getInstallabilityErrors` (empty) in `test_pwa.py`; offline and update flows tested.

### P03-06 ✅ Render the `hello` tab and test it (deps: P03-03, P03-04)
- **Do**: ship `modules/hello/ui/dist/index.js`, add a browser test.
- **Verify**: `uv run pytest` plus one Playwright test, tab visible on a phone viewport.
- **Notes**: Closes M1b; the first visual proof of the module contract. Hand-written ESM bundle;
  `test_hello_tab.py` runs it on a 390×844 touch viewport, member and guest.

### P03-07 ✅ UI SDK completion and system page (deps: P03-06, P05-06, P05-07)
- **Do**: `useEvent`, `useJob`, upload helper (camera roll), design tokens and layout
  primitives, audience-filtered bundles, theme + accessibility baseline, a system page
  with modules (health, last error), jobs and schedules.
- **Verify**: browser tests on a phone viewport; a guest cannot fetch a hidden tab bundle.
- **Notes**: Done: SDK `useEvent`/`useJob`/`upload`/primitives/theme, `#/system`, inbox,
  bundles refused below the tab audience, module `health` + `last_error`.

### P03-08 ✅ Tab badges, links to an object, copy button (deps: P03-07)
- **Do**: `ctx.badge(tab, value, to=…)` shown live in the menu; `#/m/<id>/<tab>/<path>` opens
  the tab with `path`; `copyText` and `CopyButton` in the UI SDK.
- **Verify**: a badge changes without a reload; a guest never sees a member tab's badge; a
  notification link opens its object.
- **Notes**: From the v1 delta up to 2026-12-27. `core/badges.py`, `/api/shell/badges`; also fixes a
  slow view replacing the one opened after it.

### P03-09 ✅ The look of the hub (deps: P03-08)
- **Do**: the private hub's colours, shapes and menu: sidebar with icons and groups, a drawer
  on a phone, tiles at home, cards, switches; `PageTitle`, `Badge`, `Icon` in the UI SDK.
- **Verify**: contrast of every token pair in both themes; the drawer by keyboard and finger.
- **Notes**: Asked by the owner before the freeze: tokens and primitives are part of 1.0.
