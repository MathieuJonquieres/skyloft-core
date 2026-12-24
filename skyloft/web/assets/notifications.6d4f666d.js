// Inbox: the principal's notifications, live via core.notification; actions answer the
// sending module, a reply action asks for text first.
import { api, subscribe, toast } from '@skyloft/sdk';

function el(tag, { dataset = {}, ...props } = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  Object.assign(node.dataset, dataset);
  for (const child of children) {
    if (child != null) node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

// Unread count on the header link; returns an unsubscribe.
export function watchUnread(link) {
  const count = link.querySelector('[data-unread]');
  async function refresh() {
    try {
      const { unread } = await api.get('/api/notifications?unread=true');
      count.textContent = String(unread);
      count.hidden = unread === 0;
      link.setAttribute('aria-label', unread ? `Notifications, ${unread} unread` : 'Notifications');
    } catch {
      count.hidden = true;
    }
  }
  refresh();
  window.addEventListener('skyloft:inbox', refresh);
  const off = subscribe('core.notification', (event) => {
    refresh();
    if (!location.hash.startsWith('#/notifications')) toast(event.data.title);
  });
  return () => {
    off();
    window.removeEventListener('skyloft:inbox', refresh);
  };
}

function item(note, reload) {
  const actions = el('div', { className: 'sky-row' });
  for (const action of note.actions) {
    actions.append(el('button', {
      type: 'button',
      className: 'sky-button',
      textContent: action.label,
      disabled: Boolean(note.answered),
      onclick: async () => {
        let reply;
        if (action.reply) {
          reply = window.prompt(action.label);
          if (!reply) return;
        }
        try {
          await api.post(`/api/notifications/${note.id}/actions/${action.id}`, { reply });
          reload();
        } catch (error) {
          toast(error);
        }
      },
    }));
  }
  const title = note.link
    ? el('a', {
        href: note.link,
        textContent: note.title,
        onclick: () => api.post(`/api/notifications/${note.id}/read`).catch(() => {}),
      })
    : el('strong', {}, note.title);
  const read = note.read ? null : el('button', {
    type: 'button',
    className: 'sky-button',
    dataset: { kind: 'plain' },
    textContent: 'Mark read',
    onclick: async () => {
      await api.post(`/api/notifications/${note.id}/read`);
      reload();
    },
  });
  return el('li', { className: 'sky-card', dataset: { level: note.level, read: String(note.read) } },
    el('div', {}, title, el('small', {}, ` · ${note.module} · ${new Date(note.created_at).toLocaleString()}`)),
    note.body ? el('p', {}, note.body) : null,
    note.answered ? el('small', {}, `Answered: ${note.answered}`) : null,
    note.actions.length || read ? el('div', { className: 'sky-row' }, actions, read) : null);
}

export async function mountNotifications(panel) {
  async function load() {
    const { notifications } = await api.get('/api/notifications');
    panel.replaceChildren(
      el('h2', {}, 'Notifications'),
      notifications.length
        ? el('ul', { className: 'sky-stack sky-inbox' }, ...notifications.map((n) => item(n, load)))
        : el('p', {}, 'No notifications.'),
    );
    window.dispatchEvent(new Event('skyloft:inbox'));
  }
  try {
    await load();
  } catch (error) {
    panel.replaceChildren(el('h2', {}, 'Notifications'), el('p', { role: 'alert' }, error.message));
  }
  const off = subscribe('core.notification', () => load().catch(() => {}));
  return off;
}
