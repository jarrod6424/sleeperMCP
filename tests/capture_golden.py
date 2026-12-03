"""
Capture the golden baseline for every tool in server.py.

    python tests/capture_golden.py

Writes tests/golden.json. Commit that file — it is the baseline every later
run is compared against.

Requires live network access to Sleeper, FantasyCalc and GitHub (nflverse).
On a corporate network you will also need USE_OS_TRUSTSTORE=1.

Re-capture (and re-commit) whenever you intentionally change a tool's output,
or when the underlying league data has moved on enough that the old baseline
is no longer a fair comparison. Do NOT re-capture to make a failing diff go
away — that is the diff doing its job.

    python tests/capture_golden.py --only game_weather start_sit

re-captures just the named cases and leaves every other baseline exactly as
it was, using the fixtures the baseline was captured with. Use it for a new
tool or an intentional change to one tool: a full re-capture would also
overwrite every case that has drifted for unrelated reasons, and hide them.
Each partial capture is recorded under _meta.recaptured.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from cases import (  # noqa: E402  (sys.path is set up inside cases)
    GOLDEN_PATH,
    PLAYER_A,
    PLAYER_B,
    SEASON,
    TEAM,
    WEEK,
    build_cases,
    normalize,
    resolve_fixtures,
    run_case,
)


def capture_only(case_ids: list[str]) -> int:
    """Re-capture the named cases in place; leave every other case alone."""
    if not GOLDEN_PATH.exists():
        print(f"No {GOLDEN_PATH} yet. Run a full capture first.")
        return 1
    original = GOLDEN_PATH.read_bytes().decode("utf-8")
    # Keep the file's line endings. A baseline captured on Windows is CRLF,
    # and rewriting it as LF turns a one-case change into a whole-file diff.
    newline = "\r\n" if "\r\n" in original else "\n"
    golden = json.loads(original)
    # The baseline's own fixtures, not freshly resolved ones: re-resolving
    # could pick a different draft and change cases nobody asked to touch.
    fixtures = golden["_meta"]["fixtures"]
    by_id = {c[0]: c for c in build_cases(fixtures)}
    unknown = [c for c in case_ids if c not in by_id]
    if unknown:
        print(f"Unknown case id(s): {', '.join(unknown)}")
        return 1

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    fresh: dict[str, dict] = {}
    errors = 0
    for case_id in case_ids:
        _, tool_name, kwargs, mode = by_id[case_id]
        t0 = time.time()
        raw = run_case(tool_name, kwargs)
        failed = isinstance(raw, dict) and "__error__" in raw
        errors += failed
        status = "new" if case_id not in golden["cases"] else "replaced"
        fresh[case_id] = {
            "tool": tool_name,
            "kwargs": kwargs,
            "mode": mode,
            "value": normalize(raw, mode),
        }
        flag = "ERR " if failed else "    "
        print(f"{flag}{case_id:<24} {mode:<6} {time.time() - t0:5.2f}s  {status}"
              + (f"  {raw['__error__']}" if failed else ""))

    # A full capture records errors as baselines on purpose. A targeted one
    # is a deliberate act on one tool, and an error there is far more likely
    # a dead network than the output you meant to pin, so nothing is written.
    if errors:
        print(f"\n{errors} case(s) errored; golden.json left unchanged.")
        return 1

    # Existing cases keep their place in the file (it is not fully sorted),
    # a new case goes at the end, and each entry is key-sorted the way a full
    # capture writes it. The diff is then the cases you asked for, no more.
    for case_id, entry in fresh.items():
        golden["cases"][case_id] = json.loads(json.dumps(entry, sort_keys=True, default=str))
        golden["_meta"].setdefault("recaptured", {})[case_id] = stamp
    golden["_meta"]["case_count"] = len(golden["cases"])
    text = json.dumps(golden, indent=2, default=str)
    GOLDEN_PATH.write_bytes(text.replace("\n", newline).encode("utf-8"))
    print(f"\nUpdated {len(case_ids)} case(s) in {GOLDEN_PATH}; "
          f"{len(golden['cases']) - len(case_ids)} left as they were.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture the golden baseline.")
    parser.add_argument("--only", nargs="+", metavar="CASE_ID",
                        help="re-capture just these cases and keep the rest of golden.json")
    args = parser.parse_args(argv)
    if args.only:
        return capture_only(args.only)

    print("Resolving fixtures (draft_id, player_id)...")
    fixtures = resolve_fixtures()
    for key, value in fixtures.items():
        print(f"  {key}: {value}")

    cases = build_cases(fixtures)
    print(f"\nCapturing {len(cases)} cases "
          f"(season={SEASON} week={WEEK} team={TEAM})\n")

    results: dict[str, dict] = {}
    errors = 0
    started = time.time()

    for case_id, tool_name, kwargs, mode in cases:
        t0 = time.time()
        raw = run_case(tool_name, kwargs)
        elapsed = time.time() - t0

        failed = isinstance(raw, dict) and "__error__" in raw
        errors += failed

        results[case_id] = {
            "tool": tool_name,
            "kwargs": kwargs,
            "mode": mode,
            "value": normalize(raw, mode),
        }

        flag = "ERR " if failed else "    "
        print(f"{flag}{case_id:<24} {mode:<6} {elapsed:5.2f}s"
              + (f"  {raw['__error__']}" if failed else ""))

    payload = {
        "_meta": {
            "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "season": SEASON,
            "week": WEEK,
            "team": TEAM,
            "player_a": PLAYER_A,
            "player_b": PLAYER_B,
            "fixtures": fixtures,
            "case_count": len(cases),
        },
        "cases": results,
    }

    GOLDEN_PATH.write_text(
        json.dumps(payload, indent=2, sort_keys=True, default=str),
        encoding="utf-8",
    )

    size_kb = GOLDEN_PATH.stat().st_size / 1024
    print(f"\nWrote {GOLDEN_PATH} ({size_kb:.0f} KB) in {time.time() - started:.1f}s")

    if errors:
        print(f"\n{errors} case(s) errored. That is not necessarily a problem —")
        print("an error captured now is compared against the same error later.")
        print("But check they are the endpoints you expect to be unavailable.")

    print("\nNext: git add tests/golden.json && git commit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
