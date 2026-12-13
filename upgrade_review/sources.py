"""Build a compact, auditable upstream evidence pack. Run as python -m upgrade_review.sources."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen

from evidence_store import EvidenceStore

SOURCES = {
    "constraints": "openai/openai-python/v1.30.5/pyproject.toml",
    "forward": "openai/openai-python/v1.30.5/src/openai/_base_client.py",
    "httpx": "encode/httpx/0.28.1/CHANGELOG.md",
    "sdk": "openai/openai-python/v1.55.3/CHANGELOG.md",
    "old": "openai/openai-python/v1.30.5/src/openai/lib/_old_api.py",
    "pydantic": "pydantic/pydantic/v2.7.4/docs/migration.md",
    "chat": "openai/openai-python/v1.30.5/README.md",
    "embedding": "openai/openai-python/v1.30.5/api.md",
    "base": "pydantic/pydantic/v2.7.4/pydantic/_migration.py"
}
# Human-selected, version-pinned spans. An upstream edit cannot silently move a reference.
PINS = {
    'constraints': ('constraints', 11, 'httpx>=0.23.0, <1'),
    'default': ('forward', 825, 'http_client or SyncHttpxClientWrapper('),
    'forward': ('forward', 829, 'proxies=proxies'),
    'async': ('forward', 1404, 'proxies=proxies'),
    'proxies': ('httpx', 28, 'The deprecated `proxies` argument has now been removed.'),
    'app': ('httpx', 29, 'The deprecated `app` argument has now been removed.'),
    'fix': ('sdk', 9, 'compat with new httpx 0.28.0 release'),
    'old-chat': ('old', 57, '"ChatCompletion"'),
    'old-embedding': ('old', 51, '"Embedding"'),
    'removed': ('old', 39, 'raise APIRemovedInV1(symbol=self._symbol)'),
    'dump': ('pydantic', 91, '`dict()` | `model_dump()`'),
    'validate': ('pydantic', 94, '`parse_obj()` | `model_validate()`'),
    'chat': ('chat', 38, 'client.chat.completions.create('),
    'embedding': ('embedding', 70, 'client.embeddings.'),
    'settings': ('base', 297, '`BaseSettings` has been moved to the `pydantic-settings` package.'),
}

def build(cache):
    cache.mkdir(parents=True,exist_ok=True)
    store=EvidenceStore(cache/'index','migration-public-v1')
    citations={}
    for name,(file,line,span) in PINS.items():
        origin=SOURCES[file]
        path=cache/file
        if not path.exists():
            with urlopen('https://raw.githubusercontent.com/'+origin, timeout=20) as response:
                path.write_bytes(response.read())
        raw=path.read_bytes()
        parts=raw.decode('utf-8').splitlines(keepends=True)
        start=sum(map(len,parts[:line-1]))+parts[line-1].index(span)
        owner,repo,ref,rel=origin.split('/',3)
        snapshot={'url':f'https://github.com/{owner}/{repo}/blob/{ref}/{rel}#L{line}',
                  'snapshot_path':str(path.resolve()),'snapshot_sha256':hashlib.sha256(raw).hexdigest(),
                  'source_kind':'official_repository','evidence':[{'start':start,'end':start+len(span),'quote':span}]}
        entry=store.add_page(snapshot)['evidence'][0]['evidence_id']
        citations[name]=store.materialize_citation(entry,evidence_ids=[entry])
    return citations

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('cache',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    result=build(args.cache)
    with args.output.open('x',encoding='utf8') as target:
        json.dump(result,target,indent=2,ensure_ascii=False)
        target.write('\n')
