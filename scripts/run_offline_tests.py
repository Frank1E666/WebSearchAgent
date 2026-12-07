"""Run the suite under a network guard and save the actual software-test receipt."""
import argparse
from contextlib import redirect_stdout, redirect_stderr
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "validation")
    args = parser.parse_args()
    sys.path.insert(0, str(args.project))
    sys.path.insert(0, str(args.project / "tests"))
    from offline_test_support import blocked_network, OfflineNetworkError
    output = io.StringIO()
    args.output.mkdir(parents=True, exist_ok=True)
    result = None
    guard_error = None
    try:
        with blocked_network(), redirect_stdout(output), redirect_stderr(output):
            suite = unittest.defaultTestLoader.discover(str(args.project / "tests"))
            result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    except OfflineNetworkError as error:
        guard_error = str(error)
        output.write("\n" + guard_error + "\n")
    finally:
        (args.output / "tests.log").write_text(output.getvalue(), encoding="utf-8")
    if result is None:
        raise RuntimeError("Test discovery did not complete; see tests.log")
    receipt = {
        "project": str(args.project.resolve()), "kind": "offline_software_tests",
        "network_blocked": True, "model_calls": 0,
        "tests_run": result.testsRun, "failures": len(result.failures),
        "errors": len(result.errors), "skipped": len(result.skipped),
        "passed": result.wasSuccessful() and guard_error is None,
        "guard_error": guard_error,
        "source_sha256": {p.relative_to(args.project).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in args.project.rglob("*.py")},
    }
    (args.output / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in receipt.items() if k != "source_sha256"}, ensure_ascii=True))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
