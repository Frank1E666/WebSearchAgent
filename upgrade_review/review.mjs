import {inspect} from './engine.mjs';

const lanes = {
  httpx: ['0.27.2','0.28.1'],
  pydantic: ['1.10.13','2.7.4'],
  openai: ['0.28.1','1.30.5'],
};
export const transitions=lanes;
const cases={
  'sdk-default':['conditional','SDK 默认客户端可能无法初始化',
    'openai 1.30.5 允许安装这个 HTTPX 版本，但默认构造器仍转发已删除的 proxies。只在使用默认同步或异步客户端时按阻断项处理。自带 http_client 的对照通过。',
    '先保留原 HTTPX，或另评估已复测的 SDK 1.55.3 组合。分别构造 OpenAI 和 AsyncOpenAI，随后关闭，再验证业务请求。',
    ['constraints','default','forward','async','proxies','fix']],
  'httpx-proxies':['breaking','HTTPX 移除了 proxies 参数',
    'Client 和 AsyncClient 不再接收 proxies。仅更新上层 SDK 无法修复业务代码中的直接调用。',
    '单代理改用 proxy=。分协议配置需改为 mounts 并验证路由，不要直接替换字典参数。',['proxies']],
  'httpx-app':['breaking','HTTPX 移除了 app 参数',
    '旧形式会在初始化客户端时抛出 TypeError。',
    '已有自定义 transport 时先核对它是否已接管应用路由，避免重复传参。否则同步 WSGI 用 WSGITransport，异步 ASGI 用 ASGITransport。复测一次应用内请求。',['app']],
  'openai-chat':['breaking','旧版对话入口已移除',
    'ChatCompletion.create 旧调用在 1.x 会抛 APIRemovedInV1。',
    '显式构造客户端，改用 client.chat.completions.create(...)，并检查响应字段是否按属性读取。',['old-chat','removed','chat']],
  'openai-embedding':['breaking','旧版向量入口已移除',
    'Embedding.create 不再是 1.x 的有效调用方式。',
    '改用 client.embeddings.create(...)，用固定返回样本验证 data[0].embedding 的读取与维度。',['old-embedding','removed','embedding']],
  'pydantic-settings':['breaking','BaseSettings 更换了导入位置',
    '直接从 pydantic 导入 BaseSettings 会触发迁移错误。',
    '单独声明兼容的 pydantic-settings 依赖，从 pydantic_settings 导入。复测环境变量和默认值解析。',['settings']],
  'pydantic-validate':['deprecated','parse_obj 已弃用',
    'Pydantic 2.7.4 保留了旧入口，暂时可用。',
    '换成 model_validate(...)，对比相同输入的类型转换和校验错误。',['validate']],
  'pydantic-dump':['deprecated','模型的 dict 方法已弃用',
    'Pydantic 2.7.4 仍提供兼容方法。普通字典不属于这项迁移。',
    '换成 model_dump(...)，对比别名、空字段及嵌套字段的输出。',['dump']]
};
function pins(text){
  const known=new Map(), ambiguous=new Set();
  let ignored=0;
  for(const raw of text.split(/\r?\n/)){
    const s=raw.split('#')[0].trim().toLowerCase();
    if(!s)continue;
    const key=s.match(/^([\w.-]+)/)?.[1];
    if(!Object.hasOwn(lanes,key)){ignored++;continue}
    const value=s.match(/^[\w.-]+\s*==\s*(\d+\.\d+\.\d+)$/)?.[1];
    if(!value||known.has(key)&&known.get(key)!==value)ambiguous.add(key);
    else known.set(key,value);
  }
  for(const k of ambiguous)known.delete(k);
  return {known,ambiguous,ignored};
}

export function review({before,after,files},evidence){
  if(typeof before!=='string'||typeof after!=='string'||!Array.isArray(files)||files.length>40 ||
     !files.every(f=>typeof f?.name==='string'&&typeof f.source==='string'&&f.name.length<=200))
    throw Error('请提供两份依赖清单和不超过 40 个 Python 文件。');
  const size=new TextEncoder().encode(before+after+files.map(f=>f.source).join('')).length;
  if(size>524288)throw Error('输入超过 512 KiB，请分批检查。');
  const a=pins(before), b=pins(after);
  const old=a.known, target=b.known;
  const gaps=[],findings=[],checks=[];
  const append=(id,file=null,line=null)=>{
    const [level,title,reason,action,keys]=cases[id];
    findings.push({id,level,title,file,line,reason,action,sources:keys.map(k=>{
      const source=evidence[k];
      if(!source?.evidence_id)throw Error('缺少已核对的来源，已停止生成报告。');
      const {url,evidence_id,quote,snapshot_sha256,start,end}=source;
      return {url,evidence_id,quote,snapshot_sha256,start,end};
    })});
  };
  const combo=target.get('openai')==='1.30.5' && target.get('httpx')==='0.28.1';
  if(combo){
    checks.push('OpenAI SDK × HTTPX 默认客户端构造');
    append('sdk-default');
  }
  for(const [pkg,[from,to]] of Object.entries(lanes)){
    if(a.ambiguous.has(pkg)||b.ambiguous.has(pkg)){
      gaps.push(pkg+' 版本范围、条件或重复约束不明确，请提供唯一的精确版本。');continue;
    }
    if(old.get(pkg)===target.get(pkg))continue;
    if(old.get(pkg)!==from||target.get(pkg)!==to){
      gaps.push(pkg+' 超出当前验证的迁移路径 '+from+' → '+to+'。');continue;
    }
    if(!files.length){gaps.push(pkg+' 缺少源文件，未检查调用位置。');continue}
    checks.push(pkg+' '+from+' → '+to);
    for(const f of files)
      for(const {id,line} of inspect(f.source,pkg))append(id,f.name,line);
  }
  if(a.ignored+b.ignored)gaps.push('两份清单共跳过 '+(a.ignored+b.ignored)+' 行其他依赖或指令。');
  if(!checks.length)gaps.push('没有可执行的检查，请核对支持的版本组合。');
  const decision=findings.some(f=>f.level==='breaking')?'block':
    findings.some(f=>f.level==='conditional')?'verify':findings.length?'migrate':'inconclusive';
  return {schema:1,decision,files:files.length,checks,gaps,findings,
    scope:'仅检查已覆盖的参数和导入方式。单文件静态推断有边界，未执行输入代码。未命中不能证明兼容。'};
}
