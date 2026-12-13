import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {review} from './review.mjs';

const sources = JSON.parse(readFileSync(new URL('./sources.json', import.meta.url), 'utf8'));
const upgrade = {
  before: 'httpx==0.27.2\nopenai==1.30.5',
  after: 'httpx==0.28.1\nopenai==1.30.5',
  files: [{name:'src/a.py',source:'import httpx\nhttpx.Client(proxies="internal-xyz")'}],
};

test('direct call blocks merge independently of a conditional SDK risk', () => {
  const result = review(upgrade, sources);
  assert.equal(result.decision, 'block');
  assert.deepEqual(result.findings.map(f=>[f.id,f.file,f.line]), [
    ['sdk-default',null,null], ['httpx-proxies','src/a.py',2],
  ]);
  assert.equal(result.findings[0].sources.length,6);
  assert(!JSON.stringify(result).includes('internal-xyz'));
  const fixed = review({...upgrade,after:'openai==1.55.3\nhttpx==0.28.1'},sources);
  assert.deepEqual(fixed.findings.map(f=>f.id),['httpx-proxies']);
  assert.equal(fixed.decision,'block');
  assert(fixed.gaps.some(g=>g.includes('openai')));
});

test('a version pair alone warrants verification, never an invented call site', () => {
  const result = review({...upgrade,files:[]},sources);
  assert.equal(result.decision,'verify');
  assert.equal(result.findings[0].line,null);
  assert(result.gaps.some(g=>g.includes('缺少源文件')));
});

test('ambiguous or unsupported versions cannot trigger the pinned rules', () => {
  for (const after of [upgrade.after+'\nHTTPX==0.27.2', 'httpx>=0.28', 'httpx==0.28.2']) {
    const result=review({...upgrade,after},sources);
    assert.equal(result.decision,'inconclusive');
    assert(result.gaps.length>0);
    assert.equal(result.findings.length,0);
  }
});

test('deprecated methods are not misrepresented as runtime failures', () => {
  const result=review({before:'pydantic==1.10.13',after:'pydantic==2.7.4',
    files:[{name:'order.py',source:'from pydantic import BaseModel\nclass Order(BaseModel): pass\nOrder.parse_obj(data)'}]},sources);
  assert.equal(result.decision,'migrate');
  assert.equal(result.findings[0].level,'deprecated');
});

test('no evidence means no report and no matches do not mean safe', () => {
  assert.throws(()=>review(upgrade,{...sources,proxies:null}),/来源/);
  const result=review({...upgrade,before:'httpx==0.27.2',after:'httpx==0.28.1',
    files:[{name:'client.py',source:'client = make_client(**opts)'}]},sources);
  assert.equal(result.decision,'inconclusive');
});

test('count and UTF-8 size limits apply before scanning', () => {
  assert.throws(()=>review({...upgrade,files:Array(41).fill(upgrade.files[0])},sources),/40/);
  assert.throws(()=>review({...upgrade,files:[{name:'x.py',source:'云'.repeat(180000)}]},sources),/512/);
});
