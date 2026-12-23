"""只测检索，不调用模型：用原题作查询，看人工标注的文档能不能排进前 k。口径与 BrowseComp-Plus 论文一致。

python -m evals.retrieval [每隔几题取一题，默认全部]
"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from evals.data import ROOT, qrels, questions
from websearch_agent.backends.corpus import CorpusBackend

PAPER = {"evidence": {5: 1.2, 100: 4.7}, "gold": {5: 1.4, 100: 6.1}}  # 论文里整篇文档 BM25 的结果

if __name__ == "__main__":
    Q, backend, start = questions(), CorpusBackend(ROOT / "index"), time.time()
    ids = sorted(Q, key=int)[:: int(sys.argv[1]) if len(sys.argv) > 1 else 1]
    with ThreadPoolExecutor(4) as pool:
        ranked = dict(
            zip(ids, pool.map(lambda q: [d for d, *_ in backend.rank(Q[q]["question"], 100, 400)], ids), strict=True)
        )
    for kind, paper in PAPER.items():
        rels = qrels(kind)
        for k in (5, 100):
            got = 100 * sum(len(rels[q] & set(ranked[q][:k])) / len(rels[q]) for q in ids) / len(ids)
            print(f"{kind:8s} recall@{k:<3d} {got:5.1f}%   论文整篇 BM25 {paper[k]}%")
    print(f"{len(ids)} 题，{time.time() - start:.0f}s")
