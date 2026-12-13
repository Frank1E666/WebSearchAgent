// Local QA only. Use a separate output directory so test votes never enter a pilot.
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { chromium } = require("playwright");
const root = process.argv[2] || "http://127.0.0.1:18765/";
const out = process.argv[3] || "artifacts/my-ui-check";
assert(/^http:\/\/127\.0\.0\.1:\d+\/$/.test(root));
fs.mkdirSync(out,{recursive:true});
(async()=>{
 const b=await chromium.launch({executablePath:process.env.PILOT_CHROME,headless:true});
 const errors=[], external=[], checks=[];
 try{
  for(const width of [1366,768,360]){
   const p=await b.newPage({viewport:{width,height:width===1366?920:815},acceptDownloads:true});
   p.setDefaultTimeout(5500);
   p.on("pageerror",e=>errors.push(e.message));
   await p.route("**/*",r=>{
     if(r.request().url().startsWith(root)) return r.continue();
     external.push(new URL(r.request().url()).origin);
     return r.abort();
   });
   async function check(step) {
     const content = await p.evaluate(()=>({
       width:document.documentElement.scrollWidth,
       labels:[...document.querySelectorAll("input,select,textarea")].filter(e=>e.offsetWidth && !e.labels?.length).length
     }));
     assert(content.width<=width+1, step+" overflow "+content.width);
     assert.equal(content.labels,0);
     checks.push({width,step});
     if(width!==768)await p.screenshot({path:path.join(out,width+"-"+step+".png")});
   }
   await p.goto(root);
   await p.waitForSelector("#examples button");
   await check("workbench");
   await p.click("#clear"); assert.equal(await p.inputValue("#question"),"");
   await p.click("#clear"); assert((await p.inputValue("#question")).length>0);
   await p.click("#submit");await p.waitForSelector(".ref");
   await check("report");
   await p.locator(".ref").first().click();
   await p.locator(".card summary").first().click();
   assert((await p.locator(".card mark").first().textContent()).length>0);
   await check("evidence");
   if(width===1366) {
     for (const ext of ["html","md"]) {
       const [d]=await Promise.all([p.waitForEvent("download"),p.locator('.toolbar a[href$=".'+ext+'"]').click()]);
       const data=fs.readFileSync(await d.path(),"utf8");
       assert(data.includes("LangGraph"));
       assert(d.suggestedFilename().endsWith("."+ext));
     }
   }
   await p.selectOption("#library","screen");
   assert.equal(await p.inputValue("#strategy"),"linked");
   await p.click("#submit");
   await p.waitForSelector("#brief h1:has-text('screenwriter')");
   assert((await p.locator(".trace").textContent()).includes("The Family Man"));
   await check("linked");
   await p.selectOption("#excerpts","multi");
   await p.click("#submit"); await p.waitForSelector(".byline:has-text('跨窗多片段')");
   assert.match(await p.locator(".byline").textContent(),/摘录正文 [\d,]+ \/ 1,040 字符/);
   await check("multi");
   await p.selectOption("#excerpts","compare_cards");
   await p.click("#submit"); await p.waitForSelector(".review");
   assert.doesNotMatch(await p.locator("#result").textContent(),/跨窗多片段|原滑窗/);
   await check("blind-cards");
   await p.locator(".picks input[value=neither]").check();
   await p.click(".review button"); await p.waitForSelector("#reveal");
   const reveal=await p.locator("#reveal").textContent();
   assert(reveal.includes("原滑窗") && reveal.includes("跨窗多片段"));
   await check("reveal-cards");
   await p.selectOption("#strategy","compare_link");await p.click("#submit");await p.waitForSelector(".review");
   assert(await p.isDisabled("#excerpts"));
   assert.equal(await p.inputValue("#excerpts"),"sliding");
   assert.equal(await p.locator(".duo>div").count(),2);
   await check("compare");
   await p.locator(".picks input[value=tie]").check();
   await p.fill(".review textarea","Automated local smoke test");
   await p.click(".review button");
   await p.waitForSelector("#reveal");
   assert.equal(await p.locator("#reveal a").count(),4);
   await check("reveal");
   await p.selectOption("#library","supplied"); await p.click("#add");
   await p.fill("#question","Who is Atlas? What is Beacon?");
   const blocks=p.locator("#texts fieldset");
   for(let i=0;i<2;i++){
     const entry=blocks.nth(i);
     await entry.locator("input[type=text]").fill(i?"Beacon":"Atlas");
     await entry.locator("input[type=url]").fill("https://example.org/"+i);
     await entry.locator("textarea").fill(i?"Beacon has changed.":"Atlas is a product. <svg onload=bad>");
   }
   await p.click("#submit");
   await p.waitForSelector("#brief h1:has-text('Atlas')");
   assert.equal(await p.locator("#brief svg").count(),0);
   await check("custom");
   await p.selectOption("#library","python");await p.fill("#question","zxcvbnmasdfg");await p.click("#submit");
   await p.waitForSelector(".notice:has-text('没有可供引用')");
   assert.equal(await p.locator(".ref").count(),0);
   await check("empty");
   await p.close();
  }
  assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
  const receipt = {kind:"synthetic_browser_tests", engine:b.version(), widths:[1366,768,360],
    states:checks, consoleErrors:errors, external, downloads:["html","md"], user_feedback:false};
  fs.writeFileSync(path.join(out,"receipt.json"),JSON.stringify(receipt,null,2)+"\n");
  console.log(checks.length+" checks; external requests "+external.length+"; errors "+errors.length);
 } finally {await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
