"""Command line: python -m agent "What was revenue in 2017?"

    --model NAME        model id (default: OPENAI_MODEL, else the one in pricing.py)
    --context MODE      search (the model looks definitions up) or
                        full (the whole catalog is in the instructions)
    --json              print the whole structured result as JSON
    --show-prompt       print the instructions and tool definitions and stop.
                        Calls nothing: no API key and no warehouse needed.
    --check             validate metrics/catalog.yml against the dbt manifest and stop
"""

from __future__ import annotations

import argparse
import json
import sys

from agent.agent import CONTEXT_MODES, DEFAULT_MAX_STEPS, Agent, tool_definitions
from agent.catalog import CatalogError, load_catalog, load_gold_models, validate
from agent.pricing import PRICES_AS_OF
from agent.warehouse import DEFAULT_MAX_ROWS, ConfigurationError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m agent",
        description="Ask a business question; the answer comes from SQL run on the gold schema.",
    )
    parser.add_argument("question", nargs="?", help="the question, in quotes")
    parser.add_argument("--model", help="model id (default: OPENAI_MODEL or the project default)")
    parser.add_argument("--context", choices=CONTEXT_MODES,
                        help="how the model gets the documentation (default: search)")
    parser.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS,
                        help="requests to the model per question (default: %(default)s)")
    parser.add_argument("--reasoning-effort", help="passed to the model when given")
    parser.add_argument("--json", action="store_true", help="print the structured result as JSON")
    parser.add_argument("--show-prompt", action="store_true",
                        help="print instructions and tools, call nothing")
    parser.add_argument("--check", action="store_true",
                        help="validate the metrics catalog against the dbt manifest")
    args = parser.parse_args(argv)

    # Windows consoles default to a legacy code page; answers hold "R$" and accents.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    try:
        if args.check:
            catalog, models = load_catalog(), load_gold_models()
            problems = validate(catalog, models)
            for problem in problems:
                print(problem)
            print(f"{len(catalog['metrics'])} metrics, {len(catalog['dimensions'])} dimensions, "
                  f"{len(models)} gold tables: {len(problems)} problem(s)")
            return 1 if problems else 0

        if args.show_prompt:
            # No warehouse: the row limit is read from the default.
            agent = Agent(model=args.model, context_mode=args.context, warehouse=_NoWarehouse())
            print(agent.instructions())
            print(json.dumps(tool_definitions(agent.context_mode, DEFAULT_MAX_ROWS), indent=2))
            return 0

        if not args.question:
            parser.error("give a question, or --check, or --show-prompt")

        agent = Agent(model=args.model, context_mode=args.context, max_steps=args.max_steps,
                      reasoning_effort=args.reasoning_effort)
        try:
            result = agent.ask(args.question)
        finally:
            agent.close()
    except (ConfigurationError, CatalogError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return 0 if result.stopped == "final_answer" else 1

    print(result.answer or "(no answer)")
    print()
    if result.answerable is False:
        print("The agent says this cannot be answered from gold.")
    if result.metrics_used:
        print("Metric definitions used (metrics/catalog.yml): " + ", ".join(result.metrics_used))
    for number, run in enumerate(result.sql, start=1):
        status = f"{run.row_count} row(s), {run.seconds}s" if run.ok else f"FAILED: {run.error}"
        print(f"\nSQL {number} [{status}]\n{run.sql_executed or run.sql_submitted}")
    for warning in result.warnings:
        print(f"\nwarning: {warning}")
    usage = result.usage
    cost = (f"about ${result.estimated_cost_usd:.6f} at prices read on {PRICES_AS_OF}"
            if result.estimated_cost_usd is not None else "cost unknown: no price for this model")
    print(
        f"\n{result.model}, context mode {result.context_mode}: {usage.requests} request(s), "
        f"{usage.input_tokens} input tokens ({usage.cached_input_tokens} cached), "
        f"{usage.output_tokens} output tokens; {cost}; "
        f"{result.latency_seconds}s ({result.model_seconds}s model, {result.sql_seconds}s SQL)"
    )
    return 0 if result.stopped == "final_answer" else 1


class _NoWarehouse:
    max_rows = DEFAULT_MAX_ROWS


if __name__ == "__main__":
    sys.exit(main())
