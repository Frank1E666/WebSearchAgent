import {readFileSync} from 'node:fs';
import {review} from './review.mjs';
const evidence=JSON.parse(readFileSync(new URL('./sources.json',import.meta.url),'utf8'));
try{
  const input=readFileSync(0);
  if(input.length>1048576)throw new RangeError();
  const report=review(JSON.parse(input.toString('utf8')),evidence);
  console.log(JSON.stringify(report));
}catch{
  console.error('Review failed. Check input JSON, file count, size and evidence pack.');
  process.exitCode=2;
}
