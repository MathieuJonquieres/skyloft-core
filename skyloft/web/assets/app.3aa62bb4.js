import { getTheme, setTheme } from '@skyloft/sdk';
import { watchUnread } from './notifications.6d4f666d.js';
import { probeOnline, startPwa } from './pwa.d64b2f5e.js';
import { loadTabs, mountTab, renderNav } from './tabs.7e7364f1.js';

const app = document.querySelector('#app');
const nav = document.querySelector('[data-tabs]');
const status = document.querySelector('[data-status]');
const systemLink = document.querySelector('[data-system]');
const themeButton = document.querySelector('[data-theme-toggle]');
const OPERATORS = new Set(['owner', 'admin']);
const THEMES = ['system', 'light', 'dark'];
let tabs = [];
let unmount = null;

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
  systemLink.hidden = !OPERATORS.has(principal?.role);
}

function clearView() {
  unmount?.();
  unmount = null;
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

async function route() {
  for (const link of document.querySelectorAll('[data-tabs] a, [data-tools] a')) {
    link.toggleAttribute('aria-current', link.getAttribute('href') === location.hash);
  }
  const match = location.hash.match(/^#\/m\/([a-z0-9-]+)\/([a-z0-9-]+)$/);
  if (location.hash === '#/settings') {
    const { mountSettings } = await import('./settings.2268eec1.js');
    await mountSettings(view('settings'));
  } else if (location.hash === '#/system') {
    const { mountSystem } = await import('./system.b3d92662.js');
    unmount = await mountSystem(view('system'));
  } else if (location.hash === '#/notifications') {
    const { mountNotifications } = await import('./notifications.6d4f666d.js');
    unmount = await mountNotifications(view('notifications'));
  } else if (match) {
    const tab = tabs.find((t) => t.module === match[1] && t.tab === match[2] && t.allowed);
    const panel = view('tab');
    if (tab) {
      panel.dataset.tab = tab.id;
      unmount = await mountTab(panel, tab);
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
addEventListener('hashchange', route);
