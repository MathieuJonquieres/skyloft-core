// Runtime tabs: drawn from /api/shell/tabs, each module bundle loaded only when its tab
// is opened. A bundle that fails to load or throws while rendering blanks its own panel,
// never the shell: the import is caught here and rendering sits behind an error boundary.
import { Component, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { icon } from './menu.f49075d4.js';

export async function loadTabs() {
  const response = await fetch('/api/shell/tabs', { headers: { accept: 'application/json' } });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

export function tabHref(tab) {
  return `#/m/${tab.module}/${tab.tab}`;
}

// Tabs of the "instance" group sit with the instance's own pages, above the Inbox.
const INSTANCE = 'instance';

function navLink(tab) {
  const link = document.createElement('a');
  const label = document.createElement('span');
  label.className = 'sky-label';
  label.textContent = tab.label;
  link.dataset.tab = tab.id;
  const badge = document.createElement('span');
  badge.dataset.badge = '';
  badge.hidden = true;
  link.append(icon(tab.icon), label, badge);
  if (tab.allowed) {
    link.href = tabHref(tab);
  } else {
    link.setAttribute('aria-disabled', 'true');
    link.title = `Needs the ${tab.audience} role`;
  }
  return link;
}

export function renderNav(nav, tools, tabs) {
  for (const old of tools.querySelectorAll('a[data-tab]')) old.remove();
  tools.prepend(...tabs.filter((tab) => tab.group === INSTANCE).map(navLink));
  nav.replaceChildren();
  let group = null;
  let list = null;
  for (const tab of tabs.filter((t) => t.group !== INSTANCE)) {
    if (tab.group !== group) {
      group = tab.group;
      list = document.createElement('details');
      list.className = 'tab-group';
      list.open = true;
      const heading = document.createElement('summary');
      const name = document.createElement('span');
      name.textContent = group;
      heading.append(name, icon('chevron-right'));
      list.append(heading);
      nav.append(list);
    }
    list.append(navLink(tab));
  }
}

// The home page: one tile per tab the visitor may open, or how to get a first one.
export function renderTiles(place, tabs, principal) {
  const tiles = tabs.filter((tab) => tab.allowed).map((tab) => {
    const tile = document.createElement('a');
    tile.className = 'sky-card';
    tile.href = tabHref(tab);
    const label = document.createElement('span');
    label.textContent = tab.label;
    tile.append(icon(tab.icon), label);
    return tile;
  });
  if (tiles.length === 0 && ['owner', 'admin'].includes(principal?.role)) {
    const empty = document.createElement('section');
    empty.className = 'sky-card';
    const title = document.createElement('h2');
    title.textContent = 'No module yet';
    const how = document.createElement('p');
    const command = document.createElement('code');
    command.textContent = 'skyloft module install <module>';
    how.append('Modules add the pages. On the server: ', command);
    empty.append(title, how);
    tiles.push(empty);
  }
  place.replaceChildren(...tiles);
}

// { 'runner:main': 3 } → a counter next to the tab; a tab that is absent has none.
export function showBadges(badges) {
  for (const link of document.querySelectorAll('a[data-tab]')) {
    const count = badges[link.dataset.tab] ?? 0;
    const badge = link.querySelector('[data-badge]');
    badge.hidden = count === 0;
    badge.textContent = count > 99 ? '99+' : count || '';
  }
}

class TabBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error) {
    console.error(`tab ${this.props.tab.id} crashed`, error);
  }

  componentDidUpdate(previous) {
    // A broken object must not lock the tab: another link gets a fresh try.
    if (this.state.error && previous.path !== this.props.path) this.setState({ error: null });
  }

  render() {
    if (this.state.error) return failure(this.props.tab, this.state.error);
    return this.props.children;
  }
}

function failure(tab, error) {
  return createElement(
    'div',
    { role: 'alert', 'data-tab-error': tab.id },
    createElement('strong', null, `${tab.label} failed`),
    createElement('p', null, String(error?.message ?? error)),
    createElement('small', null, `module '${tab.module}' — the rest of Skyloft keeps working`),
  );
}

// Mounts a tab into `panel`. `update(path)` hands it another object, `unmount()` ends it.
export async function mountTab(panel, tab, path = '') {
  const root = createRoot(panel);
  let view; // (path) → element
  try {
    if (!tab.entry) throw new Error('the module declares no UI entry');
    const bundle = await import(tab.entry);
    if (typeof bundle.default !== 'function') {
      throw new Error(`${tab.entry} has no default export (a React component)`);
    }
    view = (at) => createElement(bundle.default, { tab: tab.tab, module: tab.module, path: at });
  } catch (error) {
    view = () => failure(tab, error);
  }
  const update = (at) => root.render(createElement(TabBoundary, { tab, path: at }, view(at)));
  update(path);
  return { update, unmount: () => root.unmount() };
}
