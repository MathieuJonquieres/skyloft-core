// Settings forms generated from /api/system/settings: four field kinds, no module code.
// Each field description comes from the core (skyloft/core/settings.py: describe()).

const INPUTS = {
  string(field) {
    const input = document.createElement('input');
    input.type = 'text';
    if (field.secret) input.placeholder = 'secret name';
    if (field.max != null) input.maxLength = field.max;
    if (field.min != null) input.minLength = field.min;
    input.value = field.value ?? '';
    return [input, () => (input.value === '' ? null : input.value)];
  },
  number(field) {
    const input = document.createElement('input');
    input.type = 'number';
    input.step = field.type === 'integer' ? '1' : 'any';
    if (field.min != null) input.min = field.min;
    if (field.max != null) input.max = field.max;
    input.value = field.value ?? '';
    return [input, () => (input.value === '' ? null : Number(input.value))];
  },
  boolean(field) {
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.checked = Boolean(field.value);
    return [input, () => input.checked];
  },
  enum(field) {
    const select = document.createElement('select');
    for (const option of field.options) {
      const element = document.createElement('option');
      element.value = JSON.stringify(option);
      element.textContent = String(option);
      element.selected = option === field.value;
      select.append(element);
    }
    return [select, () => JSON.parse(select.value)];
  },
};

export function renderForm(description, save) {
  const form = document.createElement('form');
  form.className = 'settings-form sky-card';
  form.dataset.scope = description.scope;
  const title = document.createElement('h2');
  title.textContent = description.scope === 'instance' ? 'Instance' : description.scope.replace('module:', '');
  form.append(title);
  const readers = {};
  for (const field of description.fields) {
    const label = document.createElement('label');
    const caption = document.createElement('span');
    caption.textContent = field.label + (field.required ? ' *' : '');
    const [input, read] = INPUTS[field.kind](field);
    input.name = field.key;
    input.required = field.required && field.kind !== 'boolean';
    label.append(caption, input);
    if (field.help) {
      const help = document.createElement('small');
      help.textContent = field.help;
      label.append(help);
    }
    form.append(label);
    readers[field.key] = read;
  }
  const status = document.createElement('p');
  status.setAttribute('role', 'status');
  const button = document.createElement('button');
  button.type = 'submit';
  button.textContent = 'Save';
  button.className = 'sky-button';
  button.dataset.kind = 'primary';
  form.append(button, status);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(Object.entries(readers).map(([key, read]) => [key, read()]));
    status.textContent = await save(description.scope, values);
  });
  return form;
}

export async function mountSettings(container) {
  const response = await fetch('/api/system/settings', { headers: { accept: 'application/json' } });
  if (!response.ok) {
    container.textContent = `Settings unavailable (HTTP ${response.status}).`;
    return;
  }
  const { scopes } = await response.json();
  const save = async (scope, values) => {
    const reply = await fetch(`/api/system/settings/${encodeURIComponent(scope)}`, {
      method: 'PUT',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(values),
    });
    if (reply.ok) return 'Saved.';
    const { detail } = await reply.json();
    return detail?.field ? `${detail.field}: ${detail.message}` : 'Not saved.';
  };
  const title = document.createElement('h1');
  title.textContent = 'Settings';
  const forms = document.createElement('div');
  forms.className = 'sky-stack';
  forms.append(...scopes.map((scope) => renderForm(scope, save)));
  container.replaceChildren(title, forms);
}
