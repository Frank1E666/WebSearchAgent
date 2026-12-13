// Conservative, non-executing scan of direct Python imports and call sites.
// Dynamic dispatch, wildcard imports and cross-file types cannot prove a match.
const identifier = /^[\p{ID_Start}_][\p{ID_Continue}]*$/u;
const delimiters = new Map([['(', ')'], ['[', ']'], ['{', '}']]);
const modelTypes = new Set(['pydantic.BaseModel', 'pydantic.main.BaseModel',
  'pydantic.BaseSettings', 'pydantic.env_settings.BaseSettings', '@model']);
const clients = new Set(['httpx.Client','httpx.AsyncClient']);

// Keep physical line numbers while joining bracketed expressions, strings
// and backslash continuations. Skip incomplete statements in pasted snippets.
function* statements(lines) {
  let words = [], numbers = [], mates = [], stack = [], quote = '', indent = 0;
  const token = /[\p{ID_Start}_][\p{ID_Continue}]*|"""|'''|==|!=|<=|>=|:=|->|\S/gu;
  function take() {
    const result = {w: words, lines: numbers, mate: mates, indent};
    words = []; numbers = []; mates = [];
    return result;
  }
  for (let n = 0; n < lines.length; n++) {
    const text = lines[n];
    if (!words.length) indent = text.match(/^\s*/u)[0].replaceAll('\t', '        ').length;
    let continued = false;
    token.lastIndex = 0;
    while (token.lastIndex < text.length) {
      if (quote) {
        const i = token.lastIndex;
        if (text[i] === '\\') token.lastIndex += 2;
        else if (text.startsWith(quote, i)) { token.lastIndex += quote.length; quote = ''; }
        else token.lastIndex++;
        continue;
      }
      const next = token.exec(text);
      if (!next || next[0] === '#') break;
      const s = next[0];
      if (s === '\\' && token.lastIndex === text.length) { continued = true; break; }
      if (s === ';' && !stack.length) {
        if (words.length) yield take();
        continue;
      }
      if (s[0] === '"' || s[0] === "'") quote = s;
      if (delimiters.has(s)) stack.push(words.length);
      else if (s === ')' || s === ']' || s === '}') {
        const open = stack.pop();
        if (delimiters.get(words[open]) !== s) { words = []; numbers = []; mates = []; stack = []; break; }
        mates[open] = words.length;
        mates[words.length] = open;
      }
      words.push(quote ? '@str' : s);
      numbers.push(n + 1);
    }
    if (words.length && !continued && !quote && !stack.length) yield take();
  }
}

function* argumentsOf({ w, mate }, start, end) {
  // Only split top-level commas. A nested function's app= is not a Client option.
  for (let i = start; i < end; i++) {
    if (mate[i] > i) i = mate[i];
    else if (w[i] === ',') { if (i > start) yield [start, i]; start = i + 1; }
  }
  if (start < end) yield [start, end];
}

function imports(statement, env, emit) {
  const {w, mate} = statement;
  const pos = w.indexOf('import');
  if (pos < 0) return;
  const module = pos ? w.slice(1,pos).join('') : '';
  let begin = pos + 1, end = w.length;
  if (w[begin] === '(') end = mate[begin++];
  for (const [a,b] of argumentsOf(statement,begin,end)) {
    const alias = w[b-2] === 'as';
    const name = w.slice(a,alias ? b-2 : b).join('');
    if (name === '*') { env.clear(); continue; }
    const binding = alias ? w[b-1] : w[a];
    const qualified = module ? module+'.'+name : alias ? name : binding;
    env.set(binding, qualified);
    if (qualified === 'pydantic.BaseSettings') emit('pydantic-settings', a);
  }
}

function scan(statement, scopes, emit) {
  const {w,mate,indent} = statement;
  while (scopes.at(-1).indent >= indent) scopes.pop();
  const parent = scopes.at(-1);
  let env = parent.env;
  if (w[0] === 'import' || w[0] === 'from') return imports(statement,env,emit);

  // Resolve the entire receiver, never just a suffix of other.httpx.Client.
  const binding = i => w[i-1] === '.' ? undefined : env.get(w[i]);
  function resolve(i) {
    if (w[i-1] !== '.') return binding(i);
    const base = binding(i-2);
    return base ? base+'.'+w[i] : undefined;
  }
  function annotation(a,b) {
    if (w[a] !== ':') return;
    const last = w[a+2] === '.' ? a+3 : a+1;
    if ((last+1 === b || w[last+1] === '=') && modelTypes.has(resolve(last))) return '@instance';
  }

  const head = w[0] === 'async' ? 1 : 0;
  let superClient = parent.superClient;
  if (w[head] === 'class' || w[head] === 'def') {
    const name = w[head+1], parens = head+2;
    const args = w[parens] === '(' ? [...argumentsOf(statement,parens+1,mate[parens])] : [];
    const model = w[head] === 'class' && args.some(([a,b]) =>
      (b-a === 1 || (b-a === 3 && w[a+1] === '.')) && modelTypes.has(resolve(b-1)));
    // Only a sole, directly imported base gives us an unambiguous super target.
    let clientBase = false;
    if (w[head] === 'class' && args.length === 1) {
      const [[a,b]] = args;
      clientBase = (b-a === 1 || (b-a === 3 && w[a+1] === '.')) && clients.has(resolve(b-1));
    }
    superClient = w[head] === 'def' && parent.clientBase && args.length > 0;
    env.set(name,model ? '@model' : undefined);
    env = new Map(env);
    if (w[head] === 'def') {
      for (const [a,b] of args) {
        const arg = w[a];
        const self = parent.model && a === parens+1 && (arg === 'self' || arg === 'cls');
        env.set(arg, self ? (arg === 'self' ? '@instance' : '@model') : annotation(a+1,b));
      }
    }
    scopes.push({indent,env,model,clientBase,superClient});
  }

  const results = new Map();
  for (let i = 0; i < w.length; i++) {
    if (!identifier.test(w[i]) || w[i+1] !== '(') continue;
    const callee = resolve(i), end = mate[i+1];
    const forwarded = superClient && w[i] === '__init__' && w[i-1] === '.' &&
      w[i-2] === ')' && w[i-3] === '(' && w[i-4] === 'super' && w[i-5] !== '.' && !env.has('super');
    if (clients.has(callee) || forwarded) {
      for (const [a] of argumentsOf(statement,i+2,end)) {
        if (w[a+1] === '=' && (w[a] === 'proxies' || w[a] === 'app')) emit('httpx-'+w[a],i);
      }
    }
    if (modelTypes.has(callee)) results.set(end,'@instance');
    if (w[i-1] !== '.') continue;
    const receiver = results.get(i-2) || resolve(i-2);
    if (w[i] === 'create') {
      if (receiver === 'openai.ChatCompletion') emit('openai-chat',i-2);
      if (receiver === 'openai.Embedding') emit('openai-embedding',i-2);
    } else if (w[i] === 'dict' && receiver === '@instance') emit('pydantic-dump',i);
    else if (modelTypes.has(receiver)) {
      if (w[i] === 'parse_obj') emit('pydantic-validate',i);
      if (w[i] === 'parse_obj' || w[i] === 'model_validate') results.set(end,'@instance');
    }
  }

  // Track simple single-name bindings only. Unknown reassignment drops the type.
  if (identifier.test(w[0]) && (w[1] === '=' || w[1] === ':')) {
    const equals = w.indexOf('=');
    let kind = annotation(1,w.length);
    if (equals > 0) {
      const start = equals+1;
      const end = w.length-1;
      if (start === end) kind = env.get(w[start]) || kind;
      else if (w[end] === ')' && results.has(end)) {
        const call = mate[end];
        if (call === start+1 || (call === start+3 && w[start+1] === '.')) kind = results.get(end);
      }
    }
    env.set(w[0],kind);
  }
  if (w[0] === 'del') env.delete(w[1]);
  if (w[head] === 'for') env.delete(w[head+1]);
  if (['except','with'].includes(w[head])) {
    for (let i = 1; i < w.length; i++) if (w[i] === 'as') env.delete(w[i+1]);
  }
}

/** Return 1-based call sites for one package. Snippets belong on the local device. */
export function inspect(source, pkg) {
  const lines = source.split(/\r\n?|\n/);
  const out = [], scopes = [{indent:-1, env:new Map(), model:false}];
  for (const statement of statements(lines)) {
    scan(statement,scopes,(id,index)=>{
      if (!id.startsWith(pkg+'-')) return;
      const line = statement.lines[index];
      out.push({id,line,snippet:lines[line-1].trim()});
    });
  }
  return out;
}
