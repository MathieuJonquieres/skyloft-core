import { api, getTheme, setTheme, subscribe } from '@skyloft/sdk';
import { watchUnread } from './notifications.6d4f666d.js';
import { probeOnline, startPwa } from './pwa.d64b2f5e.js';
import { loadTabs, mountTab, renderNav, showBadges } from './tabs.1dc85017.js';

const app = document.querySelector('#app');
const nav = document.querySelector('[data-tabs]');
const status = document.querySelector('[data-status]');
const operatorLinks = document.querySelectorAll('[data-system], [data-settings]');
const themeButton = document.querySelector('[data-theme-toggle]');
const OPERATORS = new Set(['owner', 'admin']);
const THEMES = ['system', 'light', 'dark'];
let tabs = [];
let unmount = null;
let open = null; // the mounted tab: { id, update(path) }
let turn = 0; // a view that finishes loading after a newer navigation is dropped

function showTheme() {
  const theme = getTheme();
  themeButton.textContent = `Theme: ${theme}`;
  if (theme !== 'system') document.documentElement.dataset.theme = theme;
}

themeButton.addEventListener('click', () => {
  setTheme(THEMES[(THEMES.indexOf(getTheme()) + 1) % THEMES.length]);
  showTheme();
});
showTheme();

async function probe() {
  try {
    const response = await fetch('/api/health', { headers: { accept: 'application/json' } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const { version } = await response.json();
    status.textContent = `Core ${version} is running.`;
  } catch {
    status.textContent = 'Core unreachable — is the server running?';
    probeOnline();
  }
}

async function refreshTabs() {
  let principal = null;
  try {
    ({ tabs, principal } = await loadTabs());
  } catch {
    tabs = [];
  }
  renderNav(nav, tabs);
  for (const link of operatorLinks) link.hidden = !OPERATORS.has(principal?.role);
  await refreshBadges();
}

async function refreshBadges() {
  try {
    showBadges(nav, (await api.get('/api/shell/badges')).badges);
  } catch {
    // The menu works without its counters.
  }
}

function clearView() {
  unmount?.();
  unmount = null;
  open = null;
  app.querySelector('[data-view]')?.remove();
}

function view(name) {
  clearView();
  const panel = document.createElement('section');
  panel.dataset.view = name;
  app.append(panel);
  app.focus({ preventScroll: true }); // screen readers land on the new view
  return panel;
}

// Keeps the view's cleanup, or runs it at once when the user has already moved on.
async function show(mine, mounting) {
  const cleanup = await mounting;
  if (mine === turn) unmount = cleanup ?? null;
  else cleanup?.();
  return mine === turn;
}

function decoded(path) {
  try {
    return decodeURIComponent(path);
  } catch {
    return path; // a stray '%' is kept as typed
  }
}

// #/m/<module>/<tab>/<path>: what follows the tab goes to the module as `path`.
async function route() {
  turn += 1;
  const mine = turn;
  for (const link of document.querySelectorAll('[data-tabs] a, [data-tools] a')) {
    const href = link.getAttribute('href');
    const current = href !== null && (location.hash === href || location.hash.startsWith(`${href}/`));
    link.toggleAttribute('aria-current', current);
  }
  const match = location.hash.match(/^#\/m\/([a-z0-9-]+)\/([a-z0-9-]+)(?:\/(.*))?$/);
  if (location.hash === '#/settings') {
    const { mountSettings } = await import('./settings.2268eec1.js');
    if (mine !== turn) return;
    await show(mine, mountSettings(view('settings')).then(() => null));
  } else if (location.hash === '#/system') {
    const { mountSystem } = await import('./system.953b6af2.js');
    if (mine !== turn) return;
    await show(mine, mountSystem(view('system')));
  } else if (location.hash === '#/notifications') {
    const { mountNotifications } = await import('./notifications.6d4f666d.js');
    if (mine !== turn) return;
    await show(mine, mountNotifications(view('notifications')));
  } else if (match) {
    const tab = tabs.find((t) => t.module === match[1] && t.tab === match[2] && t.allowed);
    const path = decoded(match[3] ?? '');
    if (tab && open?.id === tab.id) {
      open.update(path); // same tab, another object: its state survives
      return;
    }
    const panel = view('tab');
    if (tab) {
      panel.dataset.tab = tab.id;
      const mounting = mountTab(panel, tab, path);
      if (await show(mine, mounting.then((mounted) => mounted.unmount))) {
        open = { id: tab.id, update: (await mounting).update };
      }
    } else {
      panel.textContent = 'No such tab, or not for your role.';
    }
  } else {
    clearView();
  }
}

probe();
window.skyloftPwa = startPwa().catch((error) => console.warn('service worker', error));
refreshTabs().then(route);
watchUnread(document.querySelector('[data-bell]'));
subscribe('core.tab.badge', refreshBadges);
subscribe('resync', refreshBadges);
addEventListener('hashchange', route);
