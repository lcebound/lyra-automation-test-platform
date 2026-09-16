from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from LyraTestAgent.tools.agent_eval import aggregate_agent_evals  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate durable LyraTestAgent run artifacts.")
    parser.add_argument(
        "input",
        nargs="?",
        type=Path,
        default=ROOT / "LyraTestAgent" / "evals" / "architecture_cases.json",
        help="JSON list containing run objects, or objects with a 'run' field.",
    )
    args = parser.parse_args()
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise SystemExit("eval input must be a JSON list")
    runs = [item.get("run", item) if isinstance(item, dict) else {} for item in payload]
    print(json.dumps(aggregate_agent_evals(runs), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
