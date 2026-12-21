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

`ui/dist/index.js` is the tab: a plain ES module whose default export is a React
component. React and `@skyloft/sdk` stay external (the shell's import map provides them).
It reads the greeting with `api.module('hello')`, shows the principal, and disables the
echo form when `usePermission('hello:write')` is false (a guest).
