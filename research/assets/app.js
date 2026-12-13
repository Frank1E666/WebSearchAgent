"use strict";
const $ = selector => document.querySelector(selector);
const labels = {
  frameworks: ["任务恢复", "人工干预", "任务委派"],
  python: ["超时与取消", "参数与约束", "资料不足时"]
};
const names = {frameworks: "开源 Agent", python: "Python 文档", supplied: "粘贴自己的材料"};
let catalogue, reviewing = false;
const guides = {
  plan:"按问号、分号和换行拆分问题，轮流为各个问题查找原文。",
  adaptive:"先分别阅读，再降低已见词的权重，把后续次数分给未覆盖信息较多的问题。",
  flat:"把整道问题作为一次查询，按关键词的稀有程度、出现频率和篇幅评分。",
  legacy:"优先阅读匹配不同关键词最多的段落。",
  titles:"正文检索时，优先阅读标题被问题点名的资料。",
  linked:"如果已读段落提到其他候选标题，就优先追查相应来源。适合跨资料找线索。",
  named_first:"实验选项。先读题目点名的候选，再追查其余线索。名称嵌套时可能选错。",
  compare:"让整题检索和分题轮读各读相同上限的段落。先看摘录，再揭晓分组。",
  compare_dynamic:"比较固定轮读和按已见词调整阅读次序。先看摘录，再揭晓分组。",
  compare_link:"比较标题增强和沿来源追查，观察第二次阅读的选择是否更有帮助。"
};
const excerptGuides = {
  sliding:"每次阅读保留最多 520 个字符，优先保留关键词附近的连续原文。",
  multi:"每两次阅读共享 1,040 个字符。每个窗口最多保留两处原文，分别列出。",
  matched:"按这道题旧滑窗实际保留的字符数设上限，再选择原句。实际保留量可以更少。",
  lead_share:"优先读每段的开头。短段用不完的额度留给另一段。",
  local:"一对窗口中有任一段超过 1,040 个字符时，保留关键词附近的连续原文。其余用跨窗多片段。",
  compare_cards:"两组读完全相同的材料，只改变摘录方式。每两次阅读最多保留 1,040 个字符。"
};
function explain(){
  const strategy = $("#strategy").value, pick = $("#excerpts");
  pick.disabled = strategy.startsWith("compare");
  if(pick.disabled) pick.value = "sliding";
  $("#method").textContent = guides[strategy] + " " + excerptGuides[pick.value];
}

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function status(text, error=false) {
  $("#status").textContent = text;
  $("#status").className = error ? "error" : "";
}
async function request(url, payload) {
  const response = await fetch(url, payload ? {method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify(payload)} : {});
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || "本地请求未完成，请检查服务。");
  return value;
}
function addDoc() {
  const parent = $("#texts");
  const node = $("#doc").content.cloneNode(true);
  const box = node.querySelector("fieldset");
  box.querySelector(".remove").onclick = () => {
    const dirty=[...box.querySelectorAll("input,textarea")].some(node=>node.value.trim());
    if (dirty && !window.confirm("确定移除这份已填写的材料吗？")) return;
    box.remove(); updateDocs(); $("#add").focus();
  };
  parent.append(node);
  updateDocs();
  return box;
}
function updateDocs() {
  const boxes = [...document.querySelectorAll("#texts fieldset")];
  boxes.forEach((box,i) => {
    box.querySelector("legend").textContent = "材料 " + (i+1);
    box.querySelector(".remove").hidden = boxes.length === 1;
  });
  $("#add").hidden = boxes.length >= 6;
}
function chooseLibrary() {
  const lib = $("#library").value;
  const custom = lib === "supplied";
  const demo = Boolean(catalogue[lib]?.name);
  const q = $("#question");
  $("#supply").hidden = !custom;
  $("#samples").hidden = custom || demo;
  if (demo || !$("#case-hint").hidden) {
    $("#strategy").value=demo ? "linked" : "plan";
    $("#reads").value=demo ? "2" : "4";
  }
  $("#case-hint").hidden=!demo;
  explain();
  $("#clear").textContent="清空";
  if (custom && !$("#texts").children.length) addDoc();
  for (const box of document.querySelectorAll("#texts fieldset")) box.disabled = !custom;
  if (!q.value || Object.values(catalogue).some(d => d.examples.includes(q.value))) {
    q.value = custom ? "" : catalogue[lib].examples[0];
  }
  if (custom || demo) return;
  $("#examples").replaceChildren();
  $("#catalogue ul").replaceChildren(...catalogue[lib].documents.map(t => el("li", t)));
  catalogue[lib].examples.forEach((sample,i) => {
    const btn = el("button",undefined,"example");
    btn.type="button";
    btn.append(el("strong",labels[lib][i]), el("span",sample));
    btn.onclick = () => { q.value=sample; $("#clear").textContent="清空"; q.focus(); };
    $("#examples").append(btn);
  });
}
function downloads(id) {
  const wrap = el("div");
  for (const ext of ["html","md"]) {
    const a = el("a",ext==="html" ? "下载网页" : "下载 Markdown");
    a.href = "/download/"+id+"."+ext;
    a.download = "";
    wrap.append(a);
  }
  return wrap;
}
function single(data) {
  const result = $("#result");
  const top = el("div",undefined,"toolbar");
  const reset = el("button","换个问题 ↑","small-btn");
  reset.onclick = () => { $("#question").focus(); $("#question").select(); };
  top.append(downloads(data.id),reset);
  // Only trusted layout. All fields are escaped by research.report.render.
  const content = el("div");
  content.innerHTML = data.html;
  result.replaceChildren(top,content);
}
function blindCard(e) {
  const card = el("section",undefined,"card");
  const a = el("a",e.title+" ↗");
  a.href = e.url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  const line = el("div",undefined,"source-head");
  line.append(a);
  const detail = el("details"), pre = el("pre");
  pre.append(e.before, el("mark", e.quote), e.after);
  detail.append(el("summary",e.preview===e.quote ? "展开已读段落" : "链接已折叠 · 展开逐字原文"),pre);
  card.append(line,el("blockquote",e.preview),detail);
  return card;
}
function pair(data) {
  reviewing = true;
  const grid = el("div",undefined,"duo");
  data.arms.forEach((cards,i) => {
    const section = el("div");
    section.append(el("h3","摘录 "+(i===0?"A":"B")));
    if (!cards.length) section.append(el("p","没有匹配的原文。"));
    cards.forEach(card => section.append(blindCard(card)));
    grid.append(section);
  });
  const review = el("form",undefined,"review"), picks = el("div",undefined,"picks");
  review.append(el("h3","哪组证据更有助于核实问题？"));
  for (const [value,text] of [["A","A 更有用"],["B","B 更有用"],["tie","差不多"],["neither","都不足"]]) {
    const label = el("label"), input=el("input");
    input.name="pick"; input.type="radio"; input.required=true; input.value=value;
    label.append(input,text); picks.append(label);
  }
  const label=el("label","备注（可选，最多 400 字）"), comment=el("textarea");
  comment.placeholder="例如，哪一处内容遗漏了适用条件？…"; comment.rows=2; comment.maxLength=400;
  comment.name="comment"; comment.autocomplete="off";
  label.append(comment);
  const send=el("button","保存并揭晓策略","primary");
  const live=el("p");
  live.setAttribute("role","status");
  review.append(picks,label,el("p","点击后将选择和备注保存在本机。相同结果单独记录。"),send,live);
  review.onsubmit = async event => {
    event.preventDefault(); send.disabled=true;
    try {
      const res=await request("/review",{id:data.id,pick:new FormData(review).get("pick"),comment:comment.value});
      const reveal=el("div",undefined,"");
      reveal.id="reveal"; reveal.tabIndex=-1;
      reveal.append(el("strong","已保存本地反馈。"+(res.identical?"这两组摘录完全一致，单列记录。":"")));
      res.order.forEach((name,i) => reveal.append(el("p",(i===0?"A · ":"B · ")+name),downloads(res.runs[i])));
      review.replaceWith(reveal);
      reviewing=false;
      reveal.focus();
    } catch (e) { live.textContent=e.message;send.disabled=false; }
  };
  $("#result").replaceChildren(el("h2",data.question,"pair-question"),
    el("p","顺序随机。建议先比较短摘录，再打开段落复核。","notice"),grid,review);
}
$("#research").onsubmit = async event => {
  event.preventDefault();
  if (reviewing && !window.confirm("上一次盲评还未提交，确定开始新研究吗？")) return;
  const button=$("#submit"), library=$("#library").value;
  const texts=library!=="supplied" ? [] : [...document.querySelectorAll("#texts fieldset")].map(box => ({
    title:box.querySelector('[name="docTitle"]').value, url:box.querySelector('[name="docUrl"]').value,
    text:box.querySelector('[name="docText"]').value
  }));
  button.disabled=true;
  status("正在检索并校对本地快照…");
  try {
    const data=await request("/research", {question:$("#question").value, library, texts,
      strategy:$("#strategy").value, excerpts:$("#excerpts").value, reads:Number($("#reads").value)});
    reviewing=false;
    $("#samples").hidden=true;
    if (data.type==="single") single(data); else pair(data);
    status(data.type==="single"?"已生成可核对的证据记录。":"两组摘录已准备好。");
    $("#result").focus({preventScroll:true});
    $("#result").scrollIntoView({block:"start"});
  } catch (e) { status(e.message,true); $("#status").scrollIntoView({block:"nearest"}); }
  finally { button.disabled=false; }
};
let lastQuestion="";
$("#clear").onclick=()=>{
  const node=$("#question");
  if (node.value) {
    lastQuestion=node.value; node.value=""; $("#clear").textContent="撤销清空";
  } else {
    node.value=lastQuestion; $("#clear").textContent="清空";
  }
  node.focus(); $("#samples").hidden=$("#library").value==="supplied" || !$("#case-hint").hidden;
};
$("#question").oninput=()=>{ $("#clear").textContent="清空"; };
window.addEventListener("beforeunload",event=>{
  if (reviewing && document.querySelector(".review :checked, .review textarea:not(:placeholder-shown)")) {
    event.preventDefault();
    event.returnValue=true;
  }
});
$("#add").onclick=()=>addDoc().querySelector("input").focus();
$("#library").onchange=chooseLibrary;
$("#strategy").onchange=explain;
$("#excerpts").onchange=explain;
document.addEventListener("click", event => {
  for(const d of document.querySelectorAll("#catalogue[open],#scope[open]")) if (!d.contains(event.target)) d.open=false;
});
document.addEventListener("keydown", event => {
  if(event.key==="Escape") for (const d of document.querySelectorAll("#catalogue[open],#scope[open]")) d.open=false;
});
request("/catalogue").then(data=>{
  catalogue=data;
  for(const [key,value] of Object.entries(data)) {
    const label=value.name ? "案例 · "+value.name : names[key]+" · "+value.documents.length+" 份";
    $("#library").add(new Option(label,key));
  }
  $("#library").add(new Option(names.supplied,"supplied"));
  chooseLibrary();
  $("#submit").disabled=false;
}).catch(()=>status("无法读取本地图书库，请检查本地服务。",true));
