const app = document.querySelector('#app');
const status = document.querySelector('[data-status]');

async function probe() {
  try {
    const response = await fetch('/api/health', { headers: { accept: 'application/json' } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const { version } = await response.json();
    status.textContent = `Core ${version} is running.`;
  } catch {
    status.textContent = 'Core unreachable — is the server running?';
  }
}

async function route() {
  if (location.hash === '#/settings') {
    const { mountSettings } = await import('./settings.2268eec1.js');
    const panel = document.createElement('section');
    panel.dataset.view = 'settings';
    app.querySelector('[data-view]')?.remove();
    app.append(panel);
    await mountSettings(panel);
  } else {
    app.querySelector('[data-view]')?.remove();
  }
}

probe();
route();
addEventListener('hashchange', route);
