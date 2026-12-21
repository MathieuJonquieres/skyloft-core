// Runtime tabs: drawn from /api/shell/tabs, each module bundle loaded only when its tab
// is opened. A bundle that fails to load or throws while rendering blanks its own panel,
// never the shell: the import is caught here and rendering sits behind an error boundary.
import { Component, createElement } from 'react';
import { createRoot } from 'react-dom/client';

export async function loadTabs() {
  const response = await fetch('/api/shell/tabs', { headers: { accept: 'application/json' } });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

export function tabHref(tab) {
  return `#/m/${tab.module}/${tab.tab}`;
}

export function renderNav(nav, tabs) {
  nav.replaceChildren();
  let group = null;
  for (const tab of tabs) {
    if (tab.group !== group) {
      group = tab.group;
      const heading = document.createElement('span');
      heading.className = 'tab-group';
      heading.textContent = group;
      nav.append(heading);
    }
    const link = document.createElement('a');
    link.textContent = tab.label;
    link.dataset.tab = tab.id;
    if (tab.allowed) {
      link.href = tabHref(tab);
    } else {
      link.setAttribute('aria-disabled', 'true');
      link.title = `Needs the ${tab.audience} role`;
    }
    nav.append(link);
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

// Mounts a tab into `panel`; returns a function that unmounts it.
export async function mountTab(panel, tab) {
  const root = createRoot(panel);
  let view;
  try {
    if (!tab.entry) throw new Error('the module declares no UI entry');
    const bundle = await import(tab.entry);
    if (typeof bundle.default !== 'function') {
      throw new Error(`${tab.entry} has no default export (a React component)`);
    }
    view = createElement(bundle.default, { tab: tab.tab, module: tab.module });
  } catch (error) {
    view = failure(tab, error);
  }
  root.render(createElement(TabBoundary, { tab }, view));
  return () => root.unmount();
}
