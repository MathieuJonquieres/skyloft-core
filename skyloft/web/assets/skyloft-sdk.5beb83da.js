// @skyloft/sdk: the only shell surface a module bundle may import. The import map gives
// the page one instance, so the caches below are shared by every tab.
//
//   import { api, usePrincipal, usePermission, useSettings, toast, confirm } from '@skyloft/sdk';
//
// Every request is same-origin and carries the session; errors arrive as ApiError with
// the core's envelope ({code, message, hint, request_id}).
import { useCallback, useEffect, useState } from 'react';

// Version of the SDK contract, same as skyloft.sdk.SDK_VERSION.
export const SDK_VERSION = '1.0.0';

// A failed request: status, code, message, hint and requestId from the core's envelope.
export class ApiError extends Error {
  constructor(status, body) {
    super(body?.message ?? `HTTP ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.code = body?.code ?? 'http_error';
    this.hint = body?.hint ?? null;
    this.requestId = body?.request_id ?? null;
    this.body = body ?? null;
  }
}

async function request(method, path, body, init = {}) {
  const headers = { accept: 'application/json', ...(init.headers ?? {}) };
  const options = { ...init, method, headers, credentials: 'same-origin' };
  if (body !== undefined) {
    headers['content-type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const type = response.headers.get('content-type') ?? '';
  const data = type.includes('json') ? await response.json() : await response.text();
  if (!response.ok) throw new ApiError(response.status, typeof data === 'object' ? data : null);
  return data;
}

function client(base) {
  const url = (path) => (path.startsWith('/') && base ? `${base}${path}` : path);
  return {
    get: (path, init) => request('GET', url(path), undefined, init),
    post: (path, body, init) => request('POST', url(path), body, init),
    put: (path, body, init) => request('PUT', url(path), body, init),
    patch: (path, body, init) => request('PATCH', url(path), body, init),
    delete: (path, init) => request('DELETE', url(path), undefined, init),
  };
}

// api.get('/api/health'); api.module('hello').get('/greeting') → /api/m/hello/greeting
export const api = { ...client(''), module: (id) => client(`/api/m/${id}`) };

// One request per key for the whole page, whichever tab asks first.
const cache = new Map();
function once(key, load) {
  if (!cache.has(key)) {
    cache.set(key, load().catch((error) => {
      cache.delete(key); // a failure is retried on the next use
      throw error;
    }));
  }
  return cache.get(key);
}

function useLoad(key, load) {
  const [state, setState] = useState({ data: undefined, error: null, loading: true });
  useEffect(() => {
    let live = true;
    setState((s) => ({ ...s, loading: true }));
    once(key, load).then(
      (data) => live && setState({ data, error: null, loading: false }),
      (error) => live && setState({ data: undefined, error, loading: false }),
    );
    return () => {
      live = false;
    };
  }, [key]);
  return state;
}

// { principal, error, loading }: who is using the page.
export function usePrincipal() {
  const { data, error, loading } = useLoad('me', () => api.get('/api/shell/me'));
  return { principal: data ?? null, error, loading };
}

// true / false once known, null while loading. The server still checks every route.
export function usePermission(name) {
  const key = `perm:${name}`;
  const { data } = useLoad(key, () =>
    api.get(`/api/shell/permissions?name=${encodeURIComponent(name)}`),
  );
  return data === undefined ? null : Boolean(data[name]);
}

// { values, error, loading, save }: this module's settings (secrets left out); save is operator-only.
export function useSettings(module) {
  const key = `settings:${module}`;
  const { data, error, loading } = useLoad(key, () =>
    api.get(`/api/shell/settings/${encodeURIComponent(module)}`),
  );
  const [saved, setSaved] = useState(null);
  const save = useCallback(
    async (values) => {
      // Operator only: a member gets the 403 envelope as an ApiError.
      const reply = await api.put(`/api/system/settings/module:${module}`, values);
      const fresh = Object.fromEntries(
        reply.fields.filter((f) => !f.secret).map((f) => [f.key, f.value]),
      );
      cache.set(key, Promise.resolve({ module, values: fresh }));
      setSaved(fresh);
      return fresh;
    },
    [module, key],
  );
  return { values: saved ?? data?.values ?? null, error, loading, save };
}

function layer(name) {
  let node = document.querySelector(`[data-sdk-${name}]`);
  if (!node) {
    node = document.createElement('div');
    node.setAttribute(`data-sdk-${name}`, '');
    document.body.append(node);
  }
  return node;
}

// toast('Saved') · toast(error) shows the message and the request id to quote.
export function toast(message, { kind = 'info', timeout = 5000 } = {}) {
  const item = document.createElement('div');
  item.className = 'sdk-toast';
  if (message instanceof Error) {
    kind = 'error';
    item.textContent = message.message;
    if (message.requestId) {
      const id = document.createElement('small');
      id.textContent = `request ${message.requestId}`;
      item.append(id);
    }
  } else {
    item.textContent = String(message);
  }
  item.dataset.kind = kind;
  item.setAttribute('role', kind === 'error' ? 'alert' : 'status');
  layer('toasts').append(item);
  if (timeout) setTimeout(() => item.remove(), timeout);
  return () => item.remove();
}

// await confirm({ title: 'Delete?', message: 'This cannot be undone.' }) → true / false
export function confirm({ title, message = '', ok = 'OK', cancel = 'Cancel' }) {
  return new Promise((resolve) => {
    const dialog = document.createElement('dialog');
    dialog.className = 'sdk-dialog';
    const form = document.createElement('form');
    form.method = 'dialog';
    const heading = document.createElement('h2');
    heading.textContent = title;
    const text = document.createElement('p');
    text.textContent = message;
    const no = Object.assign(document.createElement('button'), { value: 'no', textContent: cancel });
    const yes = Object.assign(document.createElement('button'), { value: 'yes', textContent: ok });
    form.append(heading, text, no, yes);
    dialog.append(form);
    dialog.addEventListener('close', () => {
      resolve(dialog.returnValue === 'yes');
      dialog.remove();
    });
    layer('dialogs').append(dialog);
    dialog.showModal();
  });
}
