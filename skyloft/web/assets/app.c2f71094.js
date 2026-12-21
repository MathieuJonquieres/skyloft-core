import { probeOnline, startPwa } from './pwa.d64b2f5e.js';
import { loadTabs, mountTab, renderNav } from './tabs.7e7364f1.js';

const app = document.querySelector('#app');
const nav = document.querySelector('[data-tabs]');
const status = document.querySelector('[data-status]');
let tabs = [];
let unmount = null;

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
  try {
    ({ tabs } = await loadTabs());
  } catch {
    tabs = [];
  }
  renderNav(nav, tabs);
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
  return panel;
}

async function route() {
  for (const link of nav.querySelectorAll('a')) {
    link.toggleAttribute('aria-current', link.getAttribute('href') === location.hash);
  }
  const match = location.hash.match(/^#\/m\/([a-z0-9-]+)\/([a-z0-9-]+)$/);
  if (location.hash === '#/settings') {
    const { mountSettings } = await import('./settings.2268eec1.js');
    await mountSettings(view('settings'));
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
addEventListener('hashchange', route);
