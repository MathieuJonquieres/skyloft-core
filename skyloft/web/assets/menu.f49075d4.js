// The menu: always there on a wide screen (and it can be folded away), a drawer on a phone.
import { ICONS } from './icons.656bef40.js';

const wide = matchMedia('(min-width: 48rem)');
const root = document.documentElement;
const FOLDED = 'skyloft.menu'; // remembered on this device

// An <svg> for a name of icons.js; an unknown one gets the puzzle piece of any module.
export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const frame = { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 2,
    'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true', class: 'sky-icon' };
  for (const [key, value] of Object.entries(frame)) svg.setAttribute(key, value);
  svg.innerHTML = Object.hasOwn(ICONS, name) ? ICONS[name] : ICONS.puzzle;
  return svg;
}

export function drawIcons(node) {
  for (const place of node.querySelectorAll('[data-icon]')) place.replaceWith(icon(place.dataset.icon));
}

const page = document.querySelector('.sky-page');
const button = document.querySelector('[data-menu]');
const menu = document.querySelector('#menu');

function show() {
  const drawer = !wide.matches && 'drawer' in root.dataset;
  page.inert = drawer; // the keyboard and screen readers stay in the open drawer
  const open = wide.matches ? !('menuClosed' in root.dataset) : drawer;
  button.setAttribute('aria-expanded', String(open));
}

export function closeDrawer({ focus = false } = {}) {
  if (!('drawer' in root.dataset)) return;
  delete root.dataset.drawer;
  show();
  if (focus) button.focus();
}

export function startMenu() {
  if (localStorage.getItem(FOLDED) === 'closed') root.dataset.menuClosed = '';
  button.addEventListener('click', () => {
    if (wide.matches) {
      const closed = root.toggleAttribute('data-menu-closed');
      if (closed) localStorage.setItem(FOLDED, 'closed');
      else localStorage.removeItem(FOLDED);
      show();
    } else {
      root.dataset.drawer = '';
      show();
      menu.querySelector('a').focus();
    }
  });
  document.querySelector('[data-backdrop]').addEventListener('click', () => closeDrawer());
  // The link of the page already open changes no address: close all the same.
  menu.addEventListener('click', (event) => event.target.closest('a[href]') && closeDrawer());
  addEventListener('keydown', (event) => event.key === 'Escape' && closeDrawer({ focus: true }));
  wide.addEventListener('change', () => {
    delete root.dataset.drawer;
    show();
  });
  show();
}
