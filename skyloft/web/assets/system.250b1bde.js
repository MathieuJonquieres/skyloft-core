// System page (operators): modules with health and last error, recent jobs, schedules.
// Jobs refresh live from core.job.* events; nothing polls.
import { ApiError, api, confirm, subscribe, toast } from '@skyloft/sdk';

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
    : [el('tr', {}, el('td', { colSpan: headers.length }, 'Nothing yet.'))];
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
  return table('Modules', ['Module', 'Version', 'Health', 'Last error'], modules.map((m) => {
    const last = m.error
      ? el('span', {}, m.error)
      : m.last_error
        ? el('span', {}, `${m.last_error.where} · ${when(m.last_error.at)}: ${m.last_error.message}`)
        : '—';
    return [m.id, m.version ?? '—', badge(m.health ?? m.state), last];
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

export async function mountSystem(panel) {
  panel.replaceChildren(el('h2', {}, 'System'), el('p', { role: 'status' }, 'Loading…'));
  const parts = { modules: null, jobs: null, schedules: null };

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
      panel.replaceChildren(el('h2', {}, 'System'), parts.modules, parts.jobs, parts.schedules);
    } catch (error) {
      const text = error instanceof ApiError && error.status === 403
        ? 'The system page is for the instance operators.'
        : `Could not load the system state: ${error.message}`;
      panel.replaceChildren(el('h2', {}, 'System'), el('p', { role: 'alert' }, text));
    }
  }

  await load();
  let pending = null;
  const unsubscribe = subscribe('core.job.*', () => {
    clearTimeout(pending);
    pending = setTimeout(() => load(['jobs', 'modules']), 250); // coalesce bursts
  });
  const resync = subscribe('resync', () => load());
  return () => {
    clearTimeout(pending);
    unsubscribe();
    resync();
  };
}
