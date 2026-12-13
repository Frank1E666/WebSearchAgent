import assert from 'node:assert/strict';
import test from 'node:test';
import { inspect } from './engine.mjs';

const marks = (pkg, source) => inspect(source, pkg).map(({ id, line }) => [id, line]);

test('httpx aliases, multiline keywords and nested argument lists', () => {
  const source = [
    'import httpx as h',
    'from httpx import (Client as Legacy, AsyncClient)',
    'c = Legacy(',
    '    transport=custom(proxies=px),',
    '    proxies = px,',
    '    app=my_app,',
    ')',
    'async with h.AsyncClient(app=api) as c:',
    '    pass',
    'c = AsyncClient(proxies={"http://": proxy})'
  ].join('\r\n');
  assert.deepEqual(marks('httpx',source), [
    ['httpx-proxies',3],['httpx-app',3],['httpx-app',8],['httpx-proxies',10]
  ]);
  assert.deepEqual(inspect(source,'httpx')[0],{id:'httpx-proxies',line:3,snippet:'c = Legacy('});
  assert.deepEqual(inspect(source,'openai'),[]);
});

test('httpx excludes nested keywords, comparisons and current spellings', () => {
  const code = `import httpx
httpx.Client(proxy=url, transport=httpx.ASGITransport(app=app))
httpx.Client(headers=fn(proxies=legacy), params={'app': 'x'})
httpx.Client(proxies == data)
httpx.AsyncClient(**kwargs)
custom.httpx.Client(app=api)
foo.Client(proxies=url)
httpx.Client(proxies=url  # broken input`;
  assert.deepEqual(inspect(code,'httpx'),[]);
});

test('openai class imports, aliases, parentheses, await and semicolons', () => {
  const code = `import openai as oa, os
from openai import (
    ChatCompletion as Chat,
    Embedding,
)
x = oa.ChatCompletion.create(model="x")
result = (oa.Embedding
    .create(input=text))
Chat.create(); Embedding.create()
oa.chat.completions.create()
oa.ChatCompletion.acreate()
OpenAI().ChatCompletion.create()
fake.oa.ChatCompletion.create()`;
  assert.deepEqual(marks('openai',code), [
    ['openai-chat',6],['openai-embedding',7],['openai-chat',9],['openai-embedding',9]
  ]);
});

test('strings, triple quoted examples, comments and escaped quotes never count', () => {
  const lines = [
    'import openai, httpx',
    '"""Example: openai.ChatCompletion.create()',
    'from pydantic import BaseSettings',
    'httpx.Client(proxies=px)"""',
    "a = 'it\\'s openai.Embedding.create()'",
    'b = r"httpx.Client(app=b)"',
    'c = f"openai.ChatCompletion.create()"',
    '# openai.ChatCompletion.create()',
    'x = httpx.Client(timeout=2) # proxies=px',
    'test = openai.ChatCompletion.create()'
  ].join('\n');
  assert.deepEqual(marks('openai',lines),[['openai-chat',10]]);
  assert.deepEqual(inspect(lines,'httpx'),[]);
  assert.deepEqual(inspect(lines,'pydantic'),[]);
});

test('pydantic tracks model classes, typed values and direct call chains', () => {
  const code = `from pydantic import (
    BaseModel as BM,
    BaseSettings as Settings,
)
class Payload(BM):
    id: int
class Special(Payload):
    pass
obj = Payload.parse_obj(data)
view = obj.dict(exclude_none=True)
cfg = Settings()
cfg.dict()
Special(id=2).dict()
Payload.parse_obj(data).dict()
def pack(value: Special, other: dict):
    return value.dict(), other.dict()
p: Payload
p.dict()`;
  assert.deepEqual(marks('pydantic',code), [
    ['pydantic-settings',3],['pydantic-validate',9],['pydantic-dump',10],
    ['pydantic-dump',12],['pydantic-dump',13],['pydantic-validate',14],
    ['pydantic-dump',14],['pydantic-dump',16],['pydantic-dump',18]
  ]);
});

test('qualified pydantic alias and instance methods', () => {
  const code = `import pydantic as p
class User(p.BaseModel):
    def serialize(self):
        return self.dict()
    @classmethod
    def load(cls, attrs):
        return cls.parse_obj(attrs)
def show(u: p.BaseModel):
    return u.dict()`;
  assert.deepEqual(marks('pydantic',code),[
    ['pydantic-dump',4],['pydantic-validate',7],['pydantic-dump',9]
  ]);
});

test('unbound, v1 compatibility imports, relative imports and unrelated receivers are ignored', () => {
  const code = `from pydantic.v1 import BaseModel, BaseSettings
from .openai import ChatCompletion
from vendor.httpx import Client
class OldModel(BaseModel): pass
OldModel.parse_obj(x).dict()
User.parse_obj(x)
data.dict()
client.dict()
Client(proxies=bad)
ChatCompletion.create()
openai.Embedding.create()
httpx.Client(app=app)`;
  for (const pkg of ['httpx','openai','pydantic']) assert.deepEqual(inspect(code,pkg),[]);
});

test('scope exit restores imports, while same-scope reassignment stops matching', () => {
  const source = `import httpx as h
def fn(h):
    h.Client(app=app)
def fn2():
    from httpx import Client as C
    return C(app=a)
C(proxies=px)
h.AsyncClient(app=api)
h = fake
h.Client(app=ignored)`;
  assert.deepEqual(marks('httpx',source),[['httpx-app',6],['httpx-app',8]]);
});

test('replacing an inferred instance drops the old type', () => {
  const code = `from pydantic import BaseModel
class User(BaseModel): pass
u = User()
u.dict()
u = unknown()
u.dict()
class Unrelated:
    def f(self):
        self.dict()
Unrelated.parse_obj(x)
d = something(User())
d.dict()`;
  assert.deepEqual(marks('pydantic',code),[['pydantic-dump',4]]);
});

test('line continuations and nested calls on one line', () => {
  const code = ['import httpx', 'x = httpx.Client(transport=httpx.AsyncClient(app=api), proxies=px)',
    'x = httpx.\\','    Client(\\','        proxies=px)'].join('\n');
  assert.deepEqual(marks('httpx',code),[['httpx-proxies',2],['httpx-app',2],['httpx-proxies',4]]);
});
