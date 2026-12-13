"""Reproduce both locked experiments from local inputs, with no model, search or download."""
import argparse
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
BASE = Path("docs/research-v1/retention")
REVS = {"results": "9cc5201ee030b1d1eb0a1a6bb4b54ddfd3c76662",
        "recheck": "0a61277f6fd72c3ddbe7c2efa73fc81966628c70"}
FILES = {"development": "hotpot.parquet", "heldout": "hotpot-train0.parquet",
         "transfer": "2wiki.parquet", "replication": "2wiki-train0.parquet"}
CODE = ["research", "evidence_store.py", "model_errors.py", "model_requests.py", "run_context.py", "page_reader.py"]
INPUTS = ["data/research_v1", "data/web_reading_dev_v2/sources.json",
          "data/web_reading_dev_v2/snapshots/*.txt", "docs/research-v1/results/hotpot/prediction*",
          "docs/research-v1/results/cards/prediction*", "docs/research-v1/results/sliding/paired.jsonl",
          "docs/research-v1/results/sliding/metrics.json", str(BASE/"protocol.md")]


def snapshot(stage):
    paths = [*CODE, *INPUTS]
    if stage == "recheck":
        paths += [str(BASE/"followup.md"), str(BASE/"results/heldout/predictions.jsonl.gz"),
                  str(BASE/"results/heldout/selection.json")]
    return subprocess.check_output(["git", "archive", "--format=zip", REVS[stage],
                                    "--", *(p.replace("\\", "/") for p in paths)], cwd=ROOT)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def command(split, task):
    py = ["python", "-B", "-X", "utf8"]
    out = ["--output", "runs/"+split]
    if split == "technical":
        return py + ["-S", "-m", "research.retention_docs", task, *out, "--cache", "../inputs"]
    cmd = py + ["-m", "research.retention", task, "--split", split, "--file", "../inputs/"+FILES[split], *out]
    if task == "predict" and split != "development":
        cmd += ["--development", "../inputs/"+FILES["development"]]
        if split == "replication":
            cmd += ["--heldout", "../inputs/"+FILES["heldout"], "--transfer", "../inputs/"+FILES["transfer"]]
    return cmd


def replay(stage, out, splits):
    # Installed packages do not affect the pure-Python technical runs.
    source = out/stage
    source.mkdir()
    packed = ROOT/"frozen"/(stage+".zip")
    raw = packed.read_bytes() if packed.exists() else snapshot(stage)
    revision = REVS[stage]
    with ZipFile(BytesIO(raw)) as z:
        if z.comment != revision.encode():
            raise ValueError("Unexpected Git archive revision")
        if packed.exists():
            index = json.loads((ROOT/BASE/"evidence_bundle/index.json").read_bytes())
            entries = {name: sha(z.read(name)) for name in z.namelist() if not name.endswith("/")}
            if entries != index["snapshots"][stage]["files"]:
                raise ValueError("Frozen source does not match the archived experiment")
        z.extractall(source)
    files = {p.relative_to(source).as_posix(): sha(p.read_bytes()) for p in sorted(source.rglob("*")) if p.is_file()}
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHONUTF8="1", PYTHONPATH="")
    for key in ("OPENAI_API_KEY", "DASHSCOPE_API_KEY", "SERPER_API_KEY", "GOOGLE_SEARCH_KEY", "JINA_API_KEY"):
        env.pop(key, None)
    jobs = []
    for task in ("predict", "score"):
        for split in splits:
            cmd = command(split, task)
            job = {"run_id": f"{stage}-{split}-{task}", "cwd": stage, "argv": cmd, "start": timestamp()}
            print(job["run_id"], flush=True)
            result = subprocess.run([sys.executable, *cmd[1:]], cwd=source, env=env)
            job.update(end=timestamp(), exit_code=result.returncode)
            jobs.append(job)
            dest = source/"runs"/split
            if result.returncode == 0:
                job["outputs"] = {}
                for path in sorted(dest.iterdir()):
                    if task == "score" and path.name.startswith(("selection", "predictions")):
                        continue
                    expected = (ROOT/BASE/stage/split/path.name).read_bytes()
                    data = path.read_bytes()
                    # The first Windows run used CRLF. Reproduce the archived Git LF
                    # representation before metrics bind the digest of selection.json.
                    if path.name in ("selection.json", "metrics.json") and b"\r\n" in data:
                        data = data.replace(b"\r\n", b"\n")
                        path.write_bytes(data)
                    job["outputs"][path.name] = sha(data)
                    if data != expected:
                        raise ValueError(f"Reproduction mismatch in {stage}/{split}/{path.name}")
            record = {"stage": stage, "revision": revision, "files": files, "runs": jobs}
            (out/(stage+".json")).write_bytes((json.dumps(record, indent=2)+"\n").encode())
            result.check_returncode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--stage", choices=REVS)
    parser.add_argument("--split", choices=[*FILES, "technical"])
    args = parser.parse_args()
    plans = [args.stage] if args.stage else list(REVS)
    if args.split == "replication" and args.stage == "results":
        parser.error("The replication split only exists in the second stage")
    if args.split == "replication":
        plans = ["recheck"]
    out = args.output.resolve()
    out.mkdir(exist_ok=False, parents=True)
    inputs = out/"inputs"
    inputs.mkdir()
    from shutil import copyfile
    for name in [*FILES.values(), *(p["path"] for p in json.loads((ROOT/"data/research_v1/frameworks.json").read_bytes()))]:
        path = args.inputs/name
        if path.is_file():
            copyfile(path, inputs/name)
    from importlib.metadata import version
    environment = {"python": platform.python_version(), "platform": platform.platform(),
                   "machine": platform.machine(), "pyarrow": version("pyarrow") if args.split != "technical" else None,
                   "PYTHONHASHSEED": 0, "sampling": "deterministic SHA256(id)", "network": False, "model_calls": 0}
    (out/"environment.json").write_bytes((json.dumps(environment, indent=2)+"\n").encode())
    for stage in plans:
        splits = [args.split] if args.split else [s for s in FILES if s != "replication" or stage == "recheck"] + ["technical"]
        replay(stage, out, splits)
    print("Verified every output against its archived bytes.")


if __name__ == "__main__":
    main()
