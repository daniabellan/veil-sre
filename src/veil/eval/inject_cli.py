"""``veil-inject``: start and stop fault scenarios on the kind-veil cluster.

Output never names the flag or the variant: whoever runs it may be the one investigating.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from veil.adapters.kubectl_flag_store import KubectlFlagStore
from veil.eval.injector import InjectionError, Injector
from veil.eval.scenario import ScenarioError, load_scenario

DEFAULT_SCENARIOS = Path("eval/scenarios")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="veil-inject", description=__doc__)
    parser.add_argument(
        "--scenarios", type=Path, default=DEFAULT_SCENARIOS, help="scenario directory"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("start", "activate a scenario"), ("stop", "deactivate a scenario")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("scenario_id")
    commands.add_parser("reset", help="restore every flag to the demo's default")
    return parser


def main(argv: Sequence[str] | None = None, injector: Injector | None = None) -> int:
    args = _parser().parse_args(argv)
    injector = injector or Injector(KubectlFlagStore())
    try:
        if args.command == "reset":
            injector.reset()
            print("all flags restored to the demo's defaults (flagd applies it within ~1 min)")
            return 0
        scenario = load_scenario(args.scenarios / f"{args.scenario_id}.yaml")
        if args.command == "start":
            seconds = injector.start(scenario.fault)
            print(f"scenario {scenario.id} active (flagd applied it after {seconds:.0f}s)")
        else:
            seconds = injector.stop(scenario.fault)
            print(f"scenario {scenario.id} stopped (flagd applied it after {seconds:.0f}s)")
    except (ScenarioError, ValidationError, InjectionError) as exc:
        print(f"veil-inject: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
