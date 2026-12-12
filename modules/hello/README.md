# Hello

The reference module. It is deliberately tiny, but it exercises every mechanism a real
module needs:

- a validated `module.toml`;
- a backend package imported by the core at boot;
- two endpoints with declared permissions (`[access]`);
- a tab declaration with an audience;
- a healthcheck.

```sh
skyloft serve
curl http://127.0.0.1:8000/api/m/hello/greeting
curl "http://127.0.0.1:8000/api/system/modules?pretty=1"
```

The `ui/dist` bundle referenced by `[ui].entry` ships with the web shell (milestone M1b).
Until then the tab is listed by `/api/system/modules` and rendered by nothing.
