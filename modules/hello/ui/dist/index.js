// Hello tab: the reference UI bundle. Plain ES module, no build step: React and the SDK
// are external, resolved by the shell's import map. A real module would compile JSX to
// this shape (`react` and `@skyloft/sdk` marked external).
import { createElement as h, useEffect, useState } from 'react';
import {
  Button, Card, Field, PageTitle, Stack, api, toast, usePermission, usePrincipal,
} from '@skyloft/sdk';

const hello = api.module('hello');

export default function HelloTab() {
  const { principal } = usePrincipal();
  const canWrite = usePermission('hello:write');
  const [message, setMessage] = useState(null);
  const [text, setText] = useState('');
  const [echo, setEcho] = useState(null);

  useEffect(() => {
    hello.get('/greeting').then((body) => setMessage(body.message), toast);
  }, []);

  async function send(event) {
    event.preventDefault();
    try {
      const body = await hello.post('/echo', { text });
      setEcho(body.echo.text);
      toast('Echoed');
    } catch (error) {
      toast(error);
    }
  }

  return h(
    Stack,
    { className: 'hello' },
    h(PageTitle, null, 'Hello'),
    h(
      Card,
      null,
      h('p', { 'data-hello-message': '' }, message ?? 'Loading…'),
      h('small', null, principal ? `Signed in as ${principal.name} (${principal.role})` : ''),
    ),
    h(
      Card,
      null,
      h(
        'form',
        { onSubmit: send, className: 'sky-stack' },
        h(
          Field,
          { label: 'Echo', hint: canWrite === false ? 'Echo needs the member role.' : undefined },
          h('input', {
            name: 'text',
            value: text,
            onChange: (event) => setText(event.target.value),
            disabled: canWrite !== true,
          }),
        ),
        h(Button, { type: 'submit', kind: 'primary', disabled: canWrite !== true }, 'Send'),
      ),
      echo === null ? null : h('p', { 'data-hello-echo': '' }, echo),
    ),
  );
}
