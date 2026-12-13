// Loosen the scoring unit for both arms: the right file and rule are sufficient.
import {readFileSync,writeFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
const read=name=>readFileSync(new URL(name,import.meta.url));
const rows=read('holdout.json');
const report=JSON.parse(read('first-run.json'));
if(createHash('sha256').update(rows).digest('hex')!==report.samplesSha256)throw Error('Fixtures changed');
const key=({file,id})=>JSON.stringify([file,id]);
const point=r=>JSON.stringify([r.file,r.id,r.line]);
const gold=JSON.parse(rows).flatMap(s=>s.expected.map(r=>({...r,file:s.name})));
const target=new Set(gold.map(key));
function result({falsePositives,falseNegatives}){
 const missed=new Set(falseNegatives.map(point));
 const detected=new Set([...gold.filter(r=>!missed.has(point(r))),...falsePositives].map(key));
 const tp=[...detected].filter(k=>target.has(k)).length;
 return {tp,fp:detected.size-tp,fn:target.size-tp,f1:2*tp/(target.size+detected.size)};
}
const summary={unit:'file + rule, ignore line',expected:target.size,grep:result(report.grep),inspect:result(report.inspect)};
console.log(summary);
writeFileSync(process.argv[2],JSON.stringify(summary,null,2)+'\n',{flag:'wx'});
