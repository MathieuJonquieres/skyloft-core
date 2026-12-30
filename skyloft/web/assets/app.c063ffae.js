import { api, getTheme, setTheme, subscribe } from '@skyloft/sdk';
import { closeDrawer, drawIcons, startMenu } from './menu.f49075d4.js';
import { watchUnread } from './notifications.6b9d50a9.js';
import { probeOnline, startPwa } from './pwa.d64b2f5e.js';
import { loadTabs, mountTab, renderNav, renderTiles, showBadges } from './tabs.5e55a05d.js';

const app = document.querySelector('#app');
const nav = document.querySelector('[data-tabs]');
const tools = document.querySelector('[data-tools]');
const home = document.querySelector('[data-home]');
const status = document.querySelector('[data-status]');
const operatorLinks = document.querySelectorAll('[data-system], [data-settings]');
const themeButtons = document.querySelectorAll('[data-theme-toggle] button');
const OPERATORS = new Set(['owner', 'admin']);
let tabs = [];
let unmount = null;
let open = null; // the mounted tab: { id, update(path) }
let turn = 0; // a view that finishes loading after a newer navigation is dropped

function showTheme() {
  const theme = getTheme();
  for (const button of themeButtons) button.setAttribute('aria-pressed', button.value === theme);
  if (theme !== 'system') document.documentElement.dataset.theme = theme;
}

for (const button of themeButtons) {
  button.addEventListener('click', () => {
    setTheme(button.value);
    showTheme();
  });
}
showTheme();
drawIcons(document);
startMenu();
home.hidden = /^#\/./.test(location.hash); // a link to a view does not flash the home page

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
    let instance;
    ({ tabs, principal, instance } = await loadTabs());
    for (const place of document.querySelectorAll('[data-instance]')) place.textContent = instance;
    document.title = instance;
  } catch {
    tabs = [];
  }
  renderNav(nav, tools, tabs);
  renderTiles(document.querySelector('[data-tiles]'), tabs, principal);
  for (const link of operatorLinks) link.hidden = !OPERATORS.has(principal?.role);
  await refreshBadges();
}

async function refreshBadges() {
  try {
    showBadges((await api.get('/api/shell/badges')).badges);
  } catch {
    // The menu works without its counters.
  }
}

function clearView() {
  unmount?.();
  unmount = null;
  open = null;
  app.querySelector('[data-view]')?.remove();
  home.hidden = false;
}

function view(name) {
  clearView();
  const panel = document.createElement('section');
  panel.dataset.view = name;
  home.hidden = true;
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
  closeDrawer();
  const mine = turn;
  for (const link of document.querySelectorAll('[data-tabs] a, [data-tools] a')) {
    const href = link.getAttribute('href');
    const current = href !== null && (location.hash === href || location.hash.startsWith(`${href}/`));
    link.toggleAttribute('aria-current', current);
  }
  const match = location.hash.match(/^#\/m\/([a-z0-9-]+)\/([a-z0-9-]+)(?:\/(.*))?$/);
  if (location.hash === '#/settings') {
    const { mountSettings } = await import('./settings.34f3675c.js');
    if (mine !== turn) return;
    await show(mine, mountSettings(view('settings')).then(() => null));
  } else if (location.hash === '#/system') {
    const { mountSystem } = await import('./system.c0a4fade.js');
    if (mine !== turn) return;
    await show(mine, mountSystem(view('system')));
  } else if (location.hash === '#/notifications') {
    const { mountNotifications } = await import('./notifications.6b9d50a9.js');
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
