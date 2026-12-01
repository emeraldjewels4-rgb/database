#!/usr/bin/env python3
"""
coins_check.py — --coins-check implementation per 80-row table design.

Exit codes:
    0  fresh           age <= max_age (default 86400)
    1  stale           age > max_age
    2  unreadable-timestamp  timestamp unreadable (highest severity in convention)
    3  blocked         HTTP 503 + body contains "refresh is not configured"
    4  not-run         not a coins-check exit per se; gate-level only
    64 invalid-usage   bad arguments / invalid input

Severity order (for gate aggregation): 0 < 4 < 1 < 3 < 64 < 2

JSON status vocabulary:
    fresh, stale, unreadable-timestamp, blocked, harness-error,
    not-run, invalid-usage

Parsing order:
    1. server age field
    2. updatedAt (DB) vs response Date header
    3. local clock (fallback)
    -> unusable timestamp -> exit 2

Duration format: always Hh Mm Ss (hours, minutes, seconds).
Millisecond durations floor to whole seconds. A result of 0 after flooring is invalid.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

# -- Exit codes ---------------------------------------------------------------
EXIT_FRESH = 0
EXIT_STALE = 1
EXIT_UNREADABLE = 2
EXIT_BLOCKED = 3
EXIT_NOT_RUN = 4
EXIT_USAGE = 64

# -- Severity ordering for gate aggregation -----------------------------------
SEVERITY = {0: 0, 4: 1, 1: 2, 3: 3, 64: 4, 2: 5}

# -- Default max age ----------------------------------------------------------
DEFAULT_MAX_AGE = 86400  # 24 hours


def fmt_duration(seconds: int) -> str:
    """Format seconds as Hh Mm Ss (always all three components)."""
    if seconds < 0:
        seconds = 0
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h}h {m}m {s}s"


def parse_age(server_age=None, db_updated_at=None, response_date=None):
    """
    Determine age per parsing order:
      1. server age field
      2. updatedAt (DB) vs response Date header
      3. local clock (fallback)
    Returns (age_seconds, source) or (None, None) if unusable.
    """
    # 1. Server age field (most authoritative)
    if server_age is not None:
        try:
            return int(server_age), "server"
        except (ValueError, TypeError):
            pass

    # 2. updatedAt vs response Date header
    if db_updated_at is not None and response_date is not None:
        try:
            now = datetime.now(timezone.utc)
            if isinstance(db_updated_at, str):
                db_ts = datetime.fromisoformat(db_updated_at.replace("Z", "+00:00"))
            else:
                db_ts = db_updated_at
            if isinstance(response_date, str):
                resp_ts = datetime.strptime(response_date, "%a, %d %b %Y %H:%M:%S GMT")
                resp_ts = resp_ts.replace(tzinfo=timezone.utc)
            else:
                resp_ts = response_date
            age = abs((now - db_ts).total_seconds())
            return int(age), "updated_at_vs_date"
        except Exception:
            pass

    # 3. Local clock fallback
    try:
        local_age = os.environ.get("COINS_LOCAL_AGE")
        if local_age is not None:
            return int(local_age), "local_clock"
    except (ValueError, TypeError):
        pass

    return None, None


def coins_check(
    server_age=None,
    db_updated_at=None,
    response_date=None,
    http_status=None,
    response_body=None,
    max_age=DEFAULT_MAX_AGE,
    json_output=False,
):
    """
    Run coins check per 80-row table design.

    Returns (exit_code, result_dict).
    """
    result = {
        "max_age_seconds": max_age,
        "max_age_formatted": fmt_duration(max_age),
    }

    # -- Validate max_age -----------------------------------------------------
    if not isinstance(max_age, (int, float)) or max_age < 0:
        result["status"] = "invalid-usage"
        result["exit_code"] = EXIT_USAGE
        result["error"] = "max_age must be a non-negative integer"
        if json_output:
            print(json.dumps(result, indent=2))
        return EXIT_USAGE, result

    # -- Parse age ------------------------------------------------------------
    age, source = parse_age(server_age, db_updated_at, response_date)

    if age is None:
        result["status"] = "unreadable-timestamp"
        result["exit_code"] = EXIT_UNREADABLE
        result["age_seconds"] = None
        result["age_formatted"] = None
        result["stale"] = None
        result["source"] = None
        if json_output:
            print(json.dumps(result, indent=2))
        return EXIT_UNREADABLE, result

    # Floor milliseconds to whole seconds
    age = int(age)

    # Guard: age of 0 after flooring is invalid
    if age == 0:
        result["status"] = "invalid-usage"
        result["exit_code"] = EXIT_USAGE
        result["age_seconds"] = age
        result["age_formatted"] = fmt_duration(age)
        result["stale"] = None
        result["source"] = source
        result["error"] = "Age of 0 after millisecond flooring is invalid"
        if json_output:
            print(json.dumps(result, indent=2))
        return EXIT_USAGE, result

    result["age_seconds"] = age
    result["age_formatted"] = fmt_duration(age)
    result["source"] = source

    # -- Check 503 + refresh-not-configured first -----------------------------
    if http_status == 503 and response_body and "refresh is not configured" in response_body.lower():
        result["status"] = "blocked"
        result["exit_code"] = EXIT_BLOCKED
        result["stale"] = None
        result["refresh_configured"] = False
        result["blocked_reason"] = "refresh-not-configured"
        if json_output:
            print(json.dumps(result, indent=2))
        return EXIT_BLOCKED, result

    # -- Stale check ----------------------------------------------------------
    if age > max_age:
        result["status"] = "stale"
        result["exit_code"] = EXIT_STALE
        result["stale"] = True
        result["refresh_configured"] = True
        if json_output:
            print(json.dumps(result, indent=2))
        return EXIT_STALE, result

    # -- Fresh ----------------------------------------------------------------
    result["status"] = "fresh"
    result["exit_code"] = EXIT_FRESH
    result["stale"] = False
    result["refresh_configured"] = True
    if json_output:
        print(json.dumps(result, indent=2))
    return EXIT_FRESH, result


def main():
    parser = argparse.ArgumentParser(
        description="Coins check per 80-row table design",
        usage="%(prog)s [--coins-check] [options]",
    )
    parser.add_argument(
        "--coins-check",
        action="store_true",
        help="Run coins check (exit codes per 80-row table design)",
    )
    parser.add_argument(
        "--max-age",
        type=int,
        default=DEFAULT_MAX_AGE,
        help=f"Max age in seconds (default {DEFAULT_MAX_AGE})",
    )
    parser.add_argument("--server-age", type=int, default=None, help="Server-reported age in seconds")
    parser.add_argument("--db-updated-at", type=str, default=None, help="DB updatedAt timestamp (ISO 8601)")
    parser.add_argument("--response-date", type=str, default=None, help="HTTP Date response header")
    parser.add_argument("--http-status", type=int, default=None, help="HTTP status code (e.g., 503 for blocked)")
    parser.add_argument("--response-body", type=str, default=None, help="HTTP response body (for 503 detection)")
    parser.add_argument("--json", action="store_true", help="Output JSON status vocabulary")

    args = parser.parse_args()

    # -- Usage validation -----------------------------------------------------
    if not args.coins_check:
        if args.json:
            print(json.dumps({
                "status": "invalid-usage",
                "exit_code": EXIT_USAGE,
                "error": "Missing --coins-check flag",
            }, indent=2))
        else:
            print("Usage: coins_check.py --coins-check [options]", file=sys.stderr)
        sys.exit(EXIT_USAGE)

    if args.max_age < 0:
        if args.json:
            print(json.dumps({
                "status": "invalid-usage",
                "exit_code": EXIT_USAGE,
                "error": "max_age must be non-negative",
            }, indent=2))
        else:
            print("Error: --max-age must be non-negative", file=sys.stderr)
        sys.exit(EXIT_USAGE)

    # -- Run check ------------------------------------------------------------
    exit_code, result = coins_check(
        server_age=args.server_age,
        db_updated_at=args.db_updated_at,
        response_date=args.response_date,
        http_status=args.http_status,
        response_body=args.response_body,
        max_age=args.max_age,
        json_output=args.json,
    )

    if not args.json:
        print(f"Status: {result.get('status', 'unknown')}")
        age_str = result.get("age_formatted")
        if age_str:
            print(f"Age: {age_str}")
        print(f"Exit code: {exit_code}")

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
