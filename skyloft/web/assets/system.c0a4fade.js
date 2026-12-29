// System page (operators): modules with health and last error, recent jobs, schedules.
// Jobs refresh live from core.job.* events; nothing polls.
import { ApiError, api, confirm, copyText, subscribe, toast } from '@skyloft/sdk';

function el(tag, { dataset = {}, ...props } = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  Object.assign(node.dataset, dataset);
  for (const child of children) {
    if (child != null) node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

function table(caption, headers, rows) {
  const head = el('tr', {}, ...headers.map((name) => el('th', { scope: 'col' }, name)));
  const body = rows.length
    ? rows.map((cells) => el('tr', {}, ...cells.map((cell) => el('td', {}, cell))))
    : [el('tr', {}, el('td', { colSpan: headers.length }, el('small', {}, 'Nothing yet.')))];
  return el('div', { className: 'sky-table' },
    el('table', {}, el('caption', {}, caption), el('thead', {}, head), el('tbody', {}, ...body)));
}

function badge(text) {
  return el('span', { className: 'sky-badge', dataset: { state: text } }, text);
}

function when(iso) {
  return iso ? new Date(iso).toLocaleString() : '—';
}

function modulesTable(modules) {
  return table('Modules', ['Module', 'Version', 'Health', 'Background', 'Last error'], modules.map((m) => {
    const last = m.error
      ? el('span', {}, m.error)
      : m.last_error
        ? el('span', {}, `${m.last_error.where} · ${when(m.last_error.at)}: ${m.last_error.message}`)
        : '—';
    const tasks = m.background?.length
      ? el('span', {}, m.background.map((t) => `${t.name}: ${t.state}${t.restarts ? ` (${t.restarts} restarts)` : ''}`).join(', '))
      : '—';
    return [m.id, m.version ?? '—', badge(m.health ?? m.state), tasks, last];
  }));
}

function jobsTable(jobs, reload) {
  return table('Recent jobs', ['Job', 'State', 'Progress', 'Error', ''], jobs.map((job) => {
    const cancel = ['queued', 'running'].includes(job.state)
      ? el('button', {
          type: 'button',
          className: 'sky-button',
          textContent: 'Cancel',
          onclick: async () => {
            if (!(await confirm({ title: `Cancel ${job.kind}?`, ok: 'Cancel job', cancel: 'Keep' }))) return;
            try {
              await api.post(`/api/system/jobs/${job.id}/cancel`);
              reload();
            } catch (error) {
              toast(error);
            }
          },
        })
      : '';
    const progress = job.progress == null ? '—' : `${job.progress}%${job.progress_message ? ` ${job.progress_message}` : ''}`;
    return [`${job.module} · ${job.kind}`, badge(job.state), progress, job.last_error ?? '—', cancel];
  }));
}

function schedulesTable(schedules) {
  return table('Schedules', ['Schedule', 'Rule', 'Next run', 'Last run'], schedules.map((s) => [
    `${s.module} · ${s.id}`, `${s.kind} ${s.spec}`, when(s.next_run), when(s.last_run),
  ]));
}

// Admins update the core from here: the request is a file the host's updater picks up
// (snapshot, new image, health gate, automatic rollback). Polled while it runs.
function instanceCard(update, reload) {
  const card = el('section', { className: 'sky-card', dataset: { instance: update.state } },
    el('h2', {}, 'Instance'),
    el('p', {}, `Core ${update.current} · update ${update.state}${update.version ? ` (${update.version})` : ''}`));
  if (update.steps?.length) {
    card.append(el('ol', { className: 'sky-steps' }, ...update.steps.map((s) => el('li', {}, s))));
  }
  const todo = update.deployment;
  if (todo?.changes.length) {
    const copy = el('button', {
      type: 'button',
      className: 'sky-button',
      textContent: 'Copy',
      onclick: () => copyText(todo.command).then(() => toast('Copied'), toast),
    });
    card.append(el('div', { dataset: { outdated: '' } },
      el('strong', {}, 'Not applied yet'),
      el('ul', {}, ...todo.changes.map((change) => el('li', {}, change))),
      el('p', {}, 'Run this on the host:'),
      el('div', { className: 'sky-row' }, el('code', {}, todo.command), copy)));
  }
  if (!update.deployed) {
    card.append(el('small', {}, 'Not deployed with skyloft start: update it the way it was installed.'));
    return card;
  }
  if (['pending', 'running'].includes(update.state)) return card;
  const input = el('input', { id: 'update-version', placeholder: 'e.g. 1.0.1', inputMode: 'decimal' });
  const label = el('label', { htmlFor: 'update-version' }, 'Version');
  const button = el('button', {
    type: 'button',
    className: 'sky-button',
    textContent: 'Update',
    dataset: { kind: 'primary' },
    onclick: async () => {
      const version = input.value.trim();
      if (!version) return;
      const sure = await confirm({
        title: `Update to ${version}?`,
        message: 'A snapshot is taken first; if the new version is not healthy, everything is put back.',
        ok: 'Update',
      });
      if (!sure) return;
      try {
        await api.post('/api/system/update', { version });
        reload();
      } catch (error) {
        toast(error);
      }
    },
  });
  card.append(el('div', { className: 'sky-field' }, label, input), el('div', { className: 'sky-row' }, button));
  return card;
}

export async function mountSystem(panel) {
  panel.replaceChildren(el('h1', {}, 'System'), el('p', { role: 'status' }, 'Loading…'));
  const parts = { instance: null, modules: null, jobs: null, schedules: null };
  let polling = null;

  async function loadInstance() {
    try {
      const update = await api.get('/api/system/update');
      parts.instance = instanceCard(update, loadInstance);
      clearTimeout(polling);
      if (['pending', 'running'].includes(update.state)) polling = setTimeout(loadInstance, 3000);
    } catch {
      parts.instance = null; // not an admin: no card
    }
    render();
  }

  function render() {
    const cards = Object.values(parts).filter(Boolean);
    panel.replaceChildren(el('h1', {}, 'System'), el('div', { className: 'sky-stack' }, ...cards));
  }

  async function load(which = ['modules', 'jobs', 'schedules']) {
    try {
      const [modules, jobs, schedules] = await Promise.all([
        which.includes('modules') ? api.get('/api/system/modules') : null,
        which.includes('jobs') ? api.get('/api/system/jobs?limit=20') : null,
        which.includes('schedules') ? api.get('/api/system/schedules') : null,
      ]);
      if (modules) parts.modules = modulesTable(modules.modules);
      if (jobs) parts.jobs = jobsTable(jobs.jobs, () => load(['jobs']));
      if (schedules) parts.schedules = schedulesTable(schedules.schedules);
      render();
    } catch (error) {
      const text = error instanceof ApiError && error.status === 403
        ? 'The system page is for the instance operators.'
        : `Could not load the system state: ${error.message}`;
      panel.replaceChildren(el('h1', {}, 'System'), el('p', { role: 'alert' }, text));
    }
  }

  await load();
  await loadInstance();
  let pending = null;
  const unsubscribe = subscribe('core.job.*', () => {
    clearTimeout(pending);
    pending = setTimeout(() => load(['jobs', 'modules']), 250); // coalesce bursts
  });
  const resync = subscribe('resync', () => load());
  return () => {
    clearTimeout(pending);
    clearTimeout(polling);
    unsubscribe();
    resync();
  };
}
