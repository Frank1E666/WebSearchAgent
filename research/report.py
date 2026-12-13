"""Printable evidence briefs. Render only verified local runs, never model-provided HTML."""
from html import escape as esc
from pathlib import Path
import re
from urllib.parse import quote

from .audit import verify
from .excerpts import POLICIES
from .retrieval import CARD_CHARS

ASSETS = Path(__file__).parent / "assets"
STRATEGY = {"plan": "分题轮读", "adaptive": "动态补读", "legacy": "关键词排序", "flat": "整题 BM25",
            "titles": "标题增强", "linked": "沿来源追查", "named_first": "先读点名来源"}
STATUS = {"evidence_only": "原文摘录", "no_evidence": "未找到片段", "insufficient": "证据不足",
          "draft": "研究草稿", "partial": "部分结论"}
STOP = {"read_limit": "已达阅读轮次上限", "all_goals_answered": "各项均已取得初步证据",
        "conflict_pending": "存在未核实的来源分歧",
        "no_progress": "没有新的可读候选", "reserved_time": "为综合保留时间",
        "reserved_calls": "为综合保留调用次数", "reserved_tokens": "为综合保留输入与输出额度"}


def md(value):
    # Treat untrusted fields as plain text in Markdown as well as in HTML.
    return re.sub(r"([\\\x60*_{}\[\]()#+.!|~-])", r"\\\1", esc(" ".join(value.split()), quote=False))


def link(card, context):
    a, b = context[3:]
    url = card["url"]
    if url.startswith("https://github.com/") and "/blob/" in url:
        url += f"#L{a}-L{b}"
    return url


def warning(report):
    source = (" 本例使用 HotpotQA（Yang 等）和维基百科历史快照，依照 CC BY-SA 4.0 选段，链接指向现行页面。"
              if any(e.get("source_kind") == "hotpotqa_distractor_snapshot" for e in report["evidence"]) else "")
    if not report["events"][0]["model_enabled"]:
        return "本次只检索了本地资料。下方是按相关性选出的摘录，可能不回答问题。请展开已读段落核对。" + source
    notes = ["程序已比对引用与保存的原文。结论由模型生成，含义、时效和适用条件仍需人工复核。"]
    for event in report["events"]:
        if event.get("note_warning") == "note_too_long":
            notes.append(f'{event["task"]} 备注超限（{event["omitted_chars"]} 字符），已省略备注，选段独立校验。')
        if event["action"] == "rewrite_blocked":
            reason = "跨子任务" if event["reason"] == "sibling_topic" else "重复查询"
            notes.append(f'{event["task"]} 拦截{reason}改写，沿用原查询。')
    return " ".join(notes) + source


def readable(quote):
    """Hide Markdown link destinations in the preview. Preserve the exact source in details."""
    return re.sub(r'(?<!!)\[([^\]\n]+)\]\(https?://[^\s)]+\)', r'\1', quote)


def excerpt_summary(report):
    events = report["events"]
    policy = events[0].get("excerpts")
    if not policy:
        return ""
    reads = [e for e in events if e["action"] == "read"]
    cap = (sum(min(CARD_CHARS, e["end"]-e["start"]) for e in reads)
           if policy == "matched" else len(reads)*CARD_CHARS)
    charged = (sum(min(CARD_CHARS, e["end"]-e["start"]) for e in reads) if policy == "sliding"
               else sum(e["characters"] for e in events if e["action"] == "extract"))
    return f"{POLICIES[policy]} · 摘录正文 {charged:,} / {cap:,} 字符"


def markdown(v):
    r = v.report
    number = {e["evidence_id"]: i for i, e in enumerate(r["evidence"], 1)}
    lines = [f'# {md(r["question"])}', "", f'{STATUS[r["status"]]} · {STRATEGY[r["strategy"]]} · '
             f'{r["reads"]} 次阅读 · {STOP[r["stop"]]}', "", "> " + md(warning(r)), ""]
    if note := excerpt_summary(r):
        lines += [note, ""]
    if r["findings"]:
        lines += ["## 研究结论（待复核）", ""]
        for f in r["findings"]:
            refs = " ".join(f'[{number[eid]}](#source-{number[eid]})' for eid in f["evidence_ids"])
            lines.append("- " + md(f["text"]) + " " + refs)
    lines += ["", "## 分题核对", ""]
    for t in r["tasks"]:
        label = task_state(t, r)
        refs = ", ".join(str(number[eid]) for eid in t["evidence_ids"])
        lines += [f'- {md(t["goal"])}　{label}' + (f" · 证据 {refs}" if refs else "")]
    lines += ["", "## 引用原文", ""]
    for e in r["evidence"]:
        eid = e["evidence_id"]
        url = quote(link(e, v.context[eid]), safe=":/?#%=&+")
        fence = chr(96) * max([3] + [len(x)+1 for x in re.findall(r"\x60+", e["quote"])])
        lines += [f'<a id="source-{number[eid]}"></a>', f'### {number[eid]} · [{md(e["title"])}]({url})',
                  "", f'字符 [{e["start"]}, {e["end"]}) · SHA-256 {e["snapshot_sha256"]}',
                  "", fence + "text", e["quote"], fence, ""]
    return "\n".join(lines) + "\n"


def task_state(t, r):
    if t["conflict"]:
        return "来源有分歧"
    if not t["evidence_ids"]:
        return "尚无证据"
    if not r["events"][0]["model_enabled"]:
        return "待核读"
    return "仍有缺口" if t["task"] in r["gaps"] else "已引证，待复核"


def render(v):
    r, ledger = v.report, v.ledger
    number = {e["evidence_id"]: i for i, e in enumerate(r["evidence"], 1)}

    def refs(ids):
        return " ".join(f'<a class="ref" href="#source-{number[i]}" aria-label="跳到证据 {number[i]}">'
                        f'{number[i]:02d}</a>' for i in ids)

    counts = len({e["url"] for e in r["evidence"]})
    limit = r["events"][0]["max_reads"]
    meta = [STRATEGY[r["strategy"]], f'{r["reads"]} / {limit} 阅读', f"{counts} 个入选来源",
            f'{ledger["call_count"]} 次外部调用', f'{ledger["accounted_tokens"]:,} tokens']
    if note := excerpt_summary(r):
        meta.insert(1, note)
    html = ['<article class="brief" id="brief"><header class="brief-head">',
            f'<div class="eyebrow">{STATUS[r["status"]]} <span>/</span> {STOP[r["stop"]]}</div>',
            f'<h1>{esc(r["question"])}</h1><div class="byline">{"　·　".join(meta)}</div></header>',
            f'<p class="notice">{esc(warning(r))}</p><div class="layout"><div class="main-col">']
    if r["findings"]:
        html.append('<h2>研究结论 <small>待复核</small></h2><ol class="findings">')
        for f in r["findings"]:
            html.append(f'<li>{esc(f["text"])} {refs(f["evidence_ids"])}</li>')
        html.append("</ol>")
    html.append(f'<h2>分题核对 <small>{len(r["tasks"])} 项</small></h2>')
    for t in r["tasks"]:
        html += [f'<section class="goal"><div class="sub">{esc(t["task"])} · {task_state(t, r)}</div>',
                 f'<h3>{esc(t["goal"])}</h3>', refs(t["evidence_ids"])]
        if t["note"]:
            html.append('<p class="note">阅读备注　' + esc(t["note"]) + '</p>')
        html.append("</section>")
    if not r["evidence"]:
        html.append('<p class="notice">没有可供引用的原文。可以换用资料中的专有名词或补充来源。</p>')
    html += ['</div><aside><h2>阅读记录</h2><ol class="trace">']
    names = {item["doc"]: item.get("title", item["doc"]) for item in r["events"] if item["action"] == "read"}
    for e in r["events"]:
        action = e["action"]
        if action == "read":
            info = (f'字符 [{e["start"]}, {e["end"]})' if e["query"] == r["question"]
                    else esc(e["query"]))
            html.append(f'<li><b>{esc(e["task"])} · {esc(names[e["doc"]])}</b><span>{info}</span></li>')
        if action == "replan" and e["previous_query"] != e["query"]:
            html.append(f'<li><b>调整查询</b><span>{esc(e["query"])}</span></li>')
        if action == "review_deferred":
            html.append(f'<li><b>{esc(e["task"])} · 尚未核读</b><span>保留综合预算，未向模型提交该窗口。</span></li>')
        if action == "no_candidate":
            html.append(f'<li><b>{esc(e["task"])} · 无新片段</b><span>{esc(e["query"])}</span></li>')
        if action == "follow_source":
            html.append(f'<li><b>沿来源追查</b><span>{esc(names[e["source"]])} 的字符 '
                        f'[{e["start"]}, {e["end"]}) 提到 {esc(e["name"])}。</span></li>')
        if action == "synthesize":
            html.append(f'<li><b>报告综合</b><span>提交 {len(e["offered_ids"])} 条，'
                        f'预算省略 {len(e["omitted_ids"])} 条</span></li>')
    html.append('</ol></aside></div>')
    if r["evidence"]:
        html.append(f'<h2 id="evidence">证据原文 <small>{len(r["evidence"])} 条</small></h2>')
    for e in r["evidence"]:
        eid = e["evidence_id"]
        before, excerpt, after, a, b = v.context[eid]
        url = esc(link(e, v.context[eid]))
        preview = readable(excerpt)
        view = "链接已折叠 · " if preview != excerpt else ""
        html += [f'<section class="card" id="source-{number[eid]}" tabindex="-1"><div class="source-head">',
                 f'<span class="ordinal">{number[eid]:02d}</span><a href="{url}" target="_blank" '
                 f'rel="noopener noreferrer">{esc(e["title"])} ↗</a></div>',
                 f'<div class="locator">快照第 {a}–{b} 行　 · 　字符 [{e["start"]}, {e["end"]})</div>',
                 f'<blockquote dir="auto">{esc(preview)}</blockquote>',
                 f'<details><summary>{view}展开逐字原文与出处</summary>',
                 f'<pre dir="auto">{esc(before)}<mark>{esc(excerpt)}</mark>{esc(after)}</pre>',
                 f'<p class="hash">{esc(e["url"])}<br>采集时间　{esc(e["retrieved_at"] or "未提供")}'
                 f'<br>SHA-256　{e["snapshot_sha256"]}<br>{esc(eid)}</p></details></section>']
    html.append(f'<footer>WebSearchAgent　/　Research V1　 · 　{esc(r["run_id"])}　<a href="#brief">回到顶部 ↑</a>'
                '</footer></article>')
    return "".join(html)


def export(directory):
    directory = Path(directory)
    verified = verify(directory)
    css = (ASSETS / "report.css").read_text(encoding="utf-8")
    page = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="theme-color" content="#f5f7f4">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            '<title>研究记录 · WebSearchAgent</title><style>' + css + '</style><body>'
            '<div class="sheet"><div class="brand">WebSearchAgent　<span>Research / 01</span></div>'
            + render(verified) + '</div></body></html>')
    (directory / "report.html").write_text(page, encoding="utf-8")
    (directory / "report.md").write_text(markdown(verified), encoding="utf-8")
    return verified
