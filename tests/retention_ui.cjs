// Offline, rendered UI tests. No API keys, user sessions or internet access.
const assert=require("node:assert/strict");
const path=require("node:path");
const fs=require("node:fs");
const {pathToFileURL}=require("node:url");
const {chromium}=require("playwright");
const out=process.argv[2] || "artifacts/my-retention-report";
const src=path.resolve(process.argv[3] || "docs/research-v1/retention/overview.html");
fs.mkdirSync(out,{recursive:true});
(async()=>{
 const b=await chromium.launch({executablePath:process.env.PILOT_CHROME,headless:true});
 const receipt={widths:[1366,768,360],views:0,cases:0,external:[],errors:[],user_feedback:false};
 try {
  for (const width of receipt.widths){
   const p=await b.newPage({viewport:{width,height:925}});
   await p.route("**/*",r=>{
    if (r.request().url()===pathToFileURL(src).href) return r.continue();
    receipt.external.push(r.request().url()); return r.abort();
   });
   p.on("pageerror",e=>receipt.errors.push(e.message));
   await p.goto(pathToFileURL(src).href);
   const capture=async(stage)=>p.screenshot({path:path.join(out,width+"-"+stage+".png")});
   const fit=async()=>{
    const errors=await p.evaluate(()=>[...document.querySelectorAll("body,.panel,.graphic,.notice,.rail,.coords,.compare,.filters,.plot,.nums")]
     .filter(el=>el.scrollWidth>el.clientWidth+1).map(el=>el.className+" "+el.scrollWidth+"/"+el.clientWidth));
    assert.deepEqual(errors,[]);
   };
   assert.equal(await p.innerText("#from"),"61.22%");
   assert.equal(await p.innerText("#to"),"70.76%");
   assert.equal(await p.innerText("#net"),"+9.54");
   await capture("overview");
   for(const key of await p.locator("#group option").evaluateAll(nodes=>nodes.map(n=>n.value))){
    await p.selectOption("#group",key);
    if(key==="recheck/technical") assert.equal(await p.innerText("#net"),"-5.00");
    if(key==="recheck/replication")assert.equal(await p.innerText("#net"),"+9.64");
    for(const method of await p.locator("#arm option").evaluateAll(nodes=>nodes.map(n=>n.value))){
     await p.selectOption("#arm",method);
     await fit(); receipt.views++;
     assert.equal(await p.locator(".plot").count(),3);
     assert.doesNotMatch(await p.innerText("#metric"),/undefined|NaN|Infinity/);
    }
   }
   for(let i=0;i<5;i++){
    await p.locator("#casebar button").nth(i).click();
    await p.locator(".examples").evaluate(n=>n.scrollIntoView({block:"center"}));
    await fit(); receipt.cases++;
    assert.equal(await p.locator(".gold").count(),i===3?1:2);
    assert.equal(await p.locator(".coords").count(),3);
    if(i===0 || i===4)await capture("case"+i);
   }
   await p.close();
  }
  assert.deepEqual(receipt.errors,[]);assert.deepEqual(receipt.external,[]);
  fs.writeFileSync(path.join(out,"receipt.json"),JSON.stringify(receipt,null,2)+"\n");
  console.log(receipt);
 } finally {await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
