// @skyloft/sdk: the only shell surface a module bundle may import. The import map gives
// the page one instance, so the caches below are shared by every tab.
//
//   import { api, usePrincipal, usePermission, useSettings, useEvent, useJob, upload,
//            pickFile, toast, confirm, copyText, PageTitle, Stack, Row, Card, Button,
//            Field, Badge, Icon, CopyButton } from '@skyloft/sdk';
//
// Every request is same-origin and carries the session; errors arrive as ApiError with
// the core's envelope ({code, message, hint, request_id}).
import {
  cloneElement,
  createElement as h,
  isValidElement,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from 'react';
import { ICONS } from './icons.656bef40.js';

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
    no.className = yes.className = 'sky-button';
    yes.dataset.kind = 'primary';
    const buttons = document.createElement('div');
    buttons.className = 'sky-row';
    buttons.append(no, yes);
    form.append(heading, text, buttons);
    dialog.append(form);
    dialog.addEventListener('close', () => {
      resolve(dialog.returnValue === 'yes');
      dialog.remove();
    });
    layer('dialogs').append(dialog);
    dialog.showModal();
  });
}

// -- live events ---------------------------------------------------------------------
// One EventSource for the whole page, opened on first use (`plain` mode: every topic
// arrives as `message`). Topics are exact ('hello.updated') or a prefix ending in '.*'
// ('core.job.*'). After a reconnect the browser resumes from the last event id.
const listeners = new Set();
let source = null;

function connect() {
  if (source || typeof EventSource === 'undefined') return;
  source = new EventSource('/api/events?plain=true');
  source.onmessage = (message) => {
    let event;
    try {
      event = JSON.parse(message.data);
    } catch {
      return;
    }
    for (const entry of listeners) {
      if (entry.matches(event.topic)) entry.handler(event);
    }
  };
}

// subscribe(topic, handler) → unsubscribe. handler gets {id, topic, source, data, created_at};
// 'resync' tells a view it missed events and should reload its data.
export function subscribe(topic, handler) {
  const prefix = topic.endsWith('.*') ? topic.slice(0, -1) : null;
  const entry = { handler, matches: (t) => (prefix ? t.startsWith(prefix) : t === topic) };
  connect();
  listeners.add(entry);
  return () => listeners.delete(entry);
}

// useEvent('hello.updated', (event) => ...) — the handler may change between renders.
export function useEvent(topic, handler) {
  const latest = useRef(handler);
  latest.current = handler;
  useEffect(() => subscribe(topic, (event) => latest.current(event)), [topic]);
}

// { job, error } for a job id, kept current by core.job.* events (no polling).
export function useJob(id) {
  const [job, setJob] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    if (!id) return undefined;
    let live = true;
    setJob(null);
    api.get(`/api/shell/jobs/${encodeURIComponent(id)}`).then(
      (data) => live && setJob(data),
      (err) => live && setError(err),
    );
    return () => {
      live = false;
    };
  }, [id]);
  useEvent('core.job.*', (event) => {
    if (event.data?.id !== id) return;
    setJob((current) => ({ ...(current ?? {}), ...event.data }));
    if (['done', 'failed', 'cancelled'].includes(event.data.state)) {
      api.get(`/api/shell/jobs/${encodeURIComponent(id)}`).then(setJob, () => {});
    }
  });
  return { job, error };
}

// -- uploads -------------------------------------------------------------------------
// Let the user pick files; on a phone `capture` opens the camera, `accept: 'image/*'`
// the camera roll. Resolves to an array of File (empty when cancelled).
export function pickFile({ accept = '', multiple = false, capture } = {}) {
  return new Promise((resolve) => {
    const input = Object.assign(document.createElement('input'), { type: 'file', accept, multiple });
    if (capture) input.setAttribute('capture', capture);
    input.hidden = true;
    input.addEventListener('change', () => {
      resolve([...(input.files ?? [])]);
      input.remove();
    });
    input.addEventListener('cancel', () => {
      resolve([]);
      input.remove();
    });
    document.body.append(input);
    input.click();
  });
}

// await upload(file, { module: 'photos', onProgress }) → the finished upload record.
// Resumable: chunks are retried from the server's offset after a network error.
export async function upload(file, { module, space = 'default', chunk = 4 * 1024 * 1024, onProgress } = {}) {
  const created = await api.post('/api/uploads', { module, filename: file.name, size: file.size, space });
  let offset = 0;
  let record = created;
  let retries = 0;
  while (offset < file.size || file.size === 0) {
    const body = file.slice(offset, offset + chunk);
    try {
      const response = await fetch(`/api/uploads/${created.id}`, {
        method: 'PATCH',
        credentials: 'same-origin',
        headers: { 'Upload-Offset': String(offset), 'content-type': 'application/offset+octet-stream' },
        body,
      });
      const data = await response.json();
      if (!response.ok) {
        if (data?.code === 'offset_mismatch' && response.headers.get('Upload-Offset')) {
          offset = Number(response.headers.get('Upload-Offset'));
          continue;
        }
        throw new ApiError(response.status, data);
      }
      record = data;
      offset = Number(response.headers.get('Upload-Offset') ?? offset + body.size);
      retries = 0;
      onProgress?.(file.size ? offset / file.size : 1);
      if (file.size === 0) break;
    } catch (error) {
      if (error instanceof ApiError || retries >= 3) throw error;
      retries += 1;
      await new Promise((r) => setTimeout(r, 500 * retries));
      const head = await fetch(`/api/uploads/${created.id}`, { method: 'HEAD', credentials: 'same-origin' });
      offset = Number(head.headers.get('Upload-Offset') ?? offset);
    }
  }
  return record;
}

// -- layout primitives ---------------------------------------------------------------
// Styled by the shell's design tokens (--sky-*), so a tab looks native without
// importing shell internals. All accept className and pass other props through.
function primitive(tag, base) {
  return ({ className = '', children, ...props }) =>
    h(tag, { ...props, className: `${base} ${className}`.trim() }, children);
}

export const Stack = primitive('div', 'sky-stack'); // vertical, spaced
export const Row = primitive('div', 'sky-row'); // horizontal, wraps on a phone
export const Card = primitive('section', 'sky-card');

// <PageTitle actions={<Button>Add</Button>}>Recipes</PageTitle>: the page's <h1>, once per tab.
export function PageTitle({ actions, children }) {
  return h('div', { className: 'sky-title' }, h('h1', null, children),
    actions && h('div', { className: 'sky-row' }, actions));
}

// <Icon name="server" />: the names a tab may use in module.toml; decorative, so say the
// same thing in text next to it. An unknown name draws a puzzle piece.
export function Icon({ name, className = '', ...props }) {
  return h('svg', {
    viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 2,
    strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true, ...props,
    className: `sky-icon ${className}`.trim(),
    dangerouslySetInnerHTML: { __html: Object.hasOwn(ICONS, name) ? ICONS[name] : ICONS.puzzle },
  });
}

// <Badge state="ok|warning|error|running">Ready</Badge>, grey without a state.
export function Badge({ state, className = '', children, ...props }) {
  return h('span', { ...props, className: `sky-badge ${className}`.trim(), 'data-state': state }, children);
}

// <Button kind="primary|danger|plain" busy={saving}>Save</Button>
export function Button({ kind = 'plain', busy = false, className = '', children, ...props }) {
  return h(
    'button',
    { type: 'button', ...props, className: `sky-button ${className}`.trim(), 'data-kind': kind,
      disabled: props.disabled || busy, 'aria-busy': busy || undefined },
    children,
  );
}

// <Field label="Name" hint="Shown to others" error={msg}><input /></Field>: the label,
// hint and error are tied to the control for screen readers.
export function Field({ label, hint, error, children }) {
  const generated = useId();
  const id = (isValidElement(children) && children.props.id) || generated;
  const described = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(' ');
  const control = isValidElement(children)
    ? cloneElement(children, {
        id,
        'aria-describedby': described || undefined,
        'aria-invalid': error ? true : undefined,
      })
    : children;
  return h(
    'div',
    { className: 'sky-field' },
    h('label', { htmlFor: id }, label),
    control,
    hint && h('small', { id: `${id}-hint` }, hint),
    error && h('small', { id: `${id}-error`, role: 'alert', className: 'sky-error' }, error),
  );
}

// await copyText('skyloft start') — also works on plain HTTP, where the clipboard API is off.
// Throws when the browser refuses.
export async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = Object.assign(document.createElement('textarea'), { value: text, readOnly: true });
  area.className = 'sky-offscreen';
  const focused = document.activeElement;
  // Inside an open dialog the rest of the page is inert: select from there.
  (focused?.closest?.('dialog[open]') ?? document.body).append(area);
  area.select();
  const copied = document.execCommand('copy');
  area.remove();
  focused?.focus?.();
  if (!copied) throw new Error('The browser refused to copy. Select the text and copy it by hand.');
}

// <CopyButton text={command} />: copies, then says so for two seconds.
export function CopyButton({ text, children = 'Copy', copied = 'Copied', ...props }) {
  const [done, setDone] = useState(false);
  useEffect(() => {
    if (!done) return undefined;
    const timer = setTimeout(() => setDone(false), 2000);
    return () => clearTimeout(timer);
  }, [done]);
  const copy = () => copyText(text).then(() => setDone(true), toast);
  return h(Button, { ...props, onClick: copy }, h('span', { 'aria-live': 'polite' }, done ? copied : children));
}

// -- theme ---------------------------------------------------------------------------
// 'system' (default), 'light' or 'dark'; remembered on this device.
export function getTheme() {
  return localStorage.getItem('skyloft.theme') ?? 'system';
}

export function setTheme(theme) {
  if (theme === 'system') {
    localStorage.removeItem('skyloft.theme');
    delete document.documentElement.dataset.theme;
  } else {
    localStorage.setItem('skyloft.theme', theme);
    document.documentElement.dataset.theme = theme;
  }
}
