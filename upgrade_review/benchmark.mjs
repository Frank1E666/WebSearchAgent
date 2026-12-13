// Usage: node upgrade_review/benchmark.mjs fixtures.json result.json
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { inspect } from './engine.mjs';

// Both methods know the package under review. Grep reports the physical line
// containing the matched keyword, without resolving imports or joining lines.
const patterns = {
  pydantic: [
    ['pydantic-dump', /\.\s*dict\s*\(/],
    ['pydantic-validate', /\.\s*parse_obj\s*\(/],
    ['pydantic-settings', /(?:\bimport\s+[^#]*|^\s*)\bBaseSettings\b/],
  ],
  httpx: [
    ['httpx-proxies', /(?:^|[(,])\s*proxies\s*=(?!=)/],
    ['httpx-app', /(?:^|[(,])\s*app\s*=(?!=)/],
  ],
  openai: [
    ['openai-chat', /\bChatCompletion\s*\.\s*create\s*\(/],
    ['openai-embedding', /\bEmbedding\s*\.\s*create\s*\(/],
  ],
};

function grep(source, pkg) {
  const hits = [];
  const lines = source.split(/\r\n?|\n/);
  for (const [index, text] of lines.entries()) {
    for (const [id, pattern] of patterns[pkg]) {
      if (pattern.test(text)) hits.push({ id, line: index + 1 });
    }
  }
  return hits;
}

// Preserve only coordinates, never source snippets returned by the inspector.
function coordinates(samples, method) {
  const points = new Map();
  for (const { name, source, pkg, expected } of samples) {
    for (const { id, line } of method ? method(source, pkg) : expected) {
      const point = { file: name, id, line };
      points.set(JSON.stringify(point), point);
    }
  }
  return points;
}

const difference = (left, right) =>
  [...left].filter(([key]) => !right.has(key)).map(([, point]) => point);
const ratio = (a, b) => b ? a / b : null;

function score(actual, gold) {
  const falsePositives = difference(actual, gold);
  const falseNegatives = difference(gold, actual);
  const fp = falsePositives.length;
  const fn = falseNegatives.length;
  const tp = actual.size - fp;
  return {
    tp, fp, fn,
    precision: ratio(tp, tp + fp),
    recall: ratio(tp, tp + fn),
    f1: ratio(2 * tp, 2 * tp + fp + fn),
    falsePositives, falseNegatives,
  };
}

if (process.argv.length !== 4) {
  throw new Error('Usage: node upgrade_review/benchmark.mjs fixtures.json result.json');
}
const [, , input, output] = process.argv;
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const bytes = readFileSync(input);
const samples = JSON.parse(bytes.toString('utf8').replace(/^\uFEFF/, ''));
const gold = coordinates(samples);
const report = {
  samplesSha256: sha256(bytes),
  engineSha256: sha256(readFileSync(new URL('./engine.mjs', import.meta.url))),
  benchmarkSha256: sha256(readFileSync(new URL(import.meta.url))),
  files: new Set(samples.map(item => item.name)).size,
  expected: gold.size,
  unit: 'Unique (file, rule id, 1-based line), micro-averaged. Undefined ratios are null.',
  grep: score(coordinates(samples, grep), gold),
  inspect: score(coordinates(samples, inspect), gold),
};
writeFileSync(output, JSON.stringify(report, null, 2) + '\n', { flag: 'wx' });
