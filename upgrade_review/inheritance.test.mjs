import assert from 'node:assert/strict';
import test from 'node:test';
import {inspect} from './engine.mjs';

test('report super constructor forwarding for an imported HTTPX client', () => {
  const src = [
    'import httpx',
    'from httpx import AsyncClient as AsyncBase',
    'class Gateway(httpx.Client):',
    '    def __init__(self, handler):',
    '        super().__init__(',
    '            app=handler,',
    '            transport=transport,',
    '        )',
    'class Other(AsyncBase):',
    '    def __init__(self):',
    '        super().__init__(proxies=config)',
  ].join('\n');
  assert.deepEqual(inspect(src,'httpx').map(x=>[x.id,x.line]),[['httpx-app',5],['httpx-proxies',11]]);
});

test('do not infer super from multiple bases, unrelated classes or shadowed names', () => {
  const src = [
    'import httpx',
    'class Service(Mixin, httpx.Client):',
    '    def __init__(self):',
    '        super().__init__(app=app)',
    'class Gateway(httpx.Client):',
    '    def __init__(self):',
    '        super().__init__(transport=mk(app=app))',
    '        other.super().__init__(proxies=c)',
    '        def nested(self):',
    '            super().__init__(app=app)',
    '    def setup(self, super):',
    '        super().__init__(app=app)',
    'class Other(Client):',
    '    def __init__(self):',
    '        super().__init__(proxies=c)',
  ].join('\n');
  assert.deepEqual(inspect(src,'httpx'),[]);
});
