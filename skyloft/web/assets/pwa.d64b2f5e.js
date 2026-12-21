// Installable shell: registers the service worker, shows an offline banner, and offers
// a reload when a new shell build is waiting. Nothing is swapped without the user.
const offline = document.querySelector('[data-offline]');
const update = document.querySelector('[data-update]');

function showOffline() {
  offline.hidden = navigator.onLine;
}

export async function probeOnline() {
  try {
    const response = await fetch('/api/health', { cache: 'no-store' });
    offline.hidden = response.ok;
  } catch {
    offline.hidden = false;
  }
}

function offerReload(worker) {
  update.hidden = false;
  update.querySelector('button').onclick = () => worker.postMessage('activate');
}

export async function startPwa() {
  addEventListener('online', () => {
    showOffline();
    probeOnline();
  });
  addEventListener('offline', showOffline);
  showOffline();
  if (!('serviceWorker' in navigator)) return null; // plain HTTP: see `skyloft doctor`

  const registration = await navigator.serviceWorker.register('/sw.js', { scope: '/' });
  const hadController = Boolean(navigator.serviceWorker.controller);
  if (registration.waiting && hadController) offerReload(registration.waiting);
  registration.addEventListener('updatefound', () => {
    const worker = registration.installing;
    worker?.addEventListener('statechange', () => {
      // First install: nothing to replace. Later builds wait for the user.
      if (worker.state === 'installed' && navigator.serviceWorker.controller) offerReload(worker);
    });
  });
  let reloading = false;
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (hadController && !reloading) {
      reloading = true;
      location.reload();
    }
  });
  return registration;
}
