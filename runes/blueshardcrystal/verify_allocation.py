#!/usr/bin/env python3
"""
verify_allocation.py - pre-signing conservation check for a rune etch.

Exit codes (repo convention):
    0  PASS      every conservation and mapping check holds
    1  FAIL      a conservation / mapping check failed
    2  HARNESS   input file missing, unreadable or malformed
    64 USAGE     bad arguments

What it proves before you sign anything:

  allocation.csv
    * exactly 200 wallets, ids 0..199, each appearing once
    * every amount is a positive integer within u128
    * sum(amounts) == --supply
    * the split is the documented one: supply % 200 wallets short by one unit,
      the rest equal (supply // 200, or supply // 200 + 1)

  edicts.csv
    * targets outputs 1..200, contiguous, no gaps, no duplicates
    * never targets output 0 (the OP_RETURN runestone - runes sent there burn)
    * each edict amount equals the allocation amount of the wallet it maps to
    * the wallet mapping is a bijection over 0..199
    * sum(edicts) == --supply

  addresses
    * every non-empty address decodes as valid bech32/bech32m with the correct
      witness program, so a mistyped or truncated address fails here rather
      than after signing

  etch fields
    * premine + cap * amount_per_mint == --supply

Requires bip_utils (pip install bip_utils). If it is missing the gate exits 2
rather than silently skipping the checksum.

Warnings (reported, do not change the exit code):
    * amounts above 2**53-1, which JavaScript `Number` silently rounds, so web
      wallets and explorers may display a wrong balance
    * empty receive addresses (use --require-addresses to make them fatal)

Usage:
    python3 verify_allocation.py
    python3 verify_allocation.py --allocation a.csv --edicts e.csv \
        --supply 999999999999999999999999
    python3 verify_allocation.py --require-addresses
    python3 verify_allocation.py --json
"""

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

# -- Exit codes ----------------------------------------------------------------
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_HARNESS = 2
EXIT_USAGE = 64

# -- Defaults ------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
DEFAULT_ALLOCATION = HERE / "allocation.csv"
DEFAULT_EDICTS = HERE / "edicts.csv"
DEFAULT_SUPPLY = 999_999_999_999

EXPECTED_WALLETS = 200
RUNESTONE_OUTPUT = 0  # OP_RETURN carrying the runestone; edicts must never hit it
U128_MAX = (1 << 128) - 1
JS_SAFE_MAX = (1 << 53) - 1

BECH32_HRPS = ("bcrt", "tb", "bc")

ALLOCATION_COLUMNS = ("wallet_index", "amount_atomic")
EDICT_COLUMNS = ("output_index", "wallet_index", "amount_atomic")


class HarnessError(Exception):
    """Input could not be read or parsed at all."""


def read_rows(path: Path, required: tuple) -> list:
    if not path.is_file():
        raise HarnessError(f"{path}: not found")
    try:
        with path.open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames is None:
                raise HarnessError(f"{path}: empty file")
            missing = [c for c in required if c not in reader.fieldnames]
            if missing:
                raise HarnessError(
                    f"{path}: missing column(s): {', '.join(missing)}"
                )
            return list(reader)
    except OSError as exc:
        raise HarnessError(f"{path}: {exc}") from exc
    except csv.Error as exc:
        raise HarnessError(f"{path}: malformed CSV: {exc}") from exc


def as_amount(raw, where: str, failures: list):
    """Parse a rune amount: digits only, no sign, no separators, no decimals."""
    text = (raw or "").strip()
    if not text:
        failures.append(f"{where}: empty amount")
        return None
    if not text.isdigit():
        failures.append(
            f"{where}: {text!r} is not a plain integer "
            "(no sign, separators or decimal point)"
        )
        return None
    return int(text)


def address_hrp(address: str):
    """Infer the bech32 human-readable part from a segwit address prefix."""
    lowered = address.lower()
    for hrp in BECH32_HRPS:
        if lowered.startswith(hrp + "1"):
            return hrp
    return None


def validate_address(decoder, address: str):
    """Return None when the address checks out, otherwise a reason string."""
    if address != address.lower() and address != address.upper():
        return "mixed-case bech32 address (must be all lower or all upper)"
    hrp = address_hrp(address)
    if hrp is None:
        return "not a segwit bech32 address (expected a bc1/tb1/bcrt1 prefix)"
    try:
        version, program = decoder.Decode(hrp, address)
    except Exception as exc:  # checksum, charset, length, padding, case
        return f"bech32 checksum/format invalid ({exc})"
    if version == 0 and len(program) not in (20, 32):
        return f"v0 witness program is {len(program)} bytes (expected 20 or 32)"
    if version == 1 and len(program) != 32:
        return f"v1 taproot program is {len(program)} bytes (expected 32)"
    if version > 1 and not 2 <= len(program) <= 40:
        return f"v{version} witness program is {len(program)} bytes (expected 2-40)"
    return None


def check_allocation(rows, supply, require_addresses, failures, warnings, decoder):
    if len(rows) != EXPECTED_WALLETS:
        failures.append(
            f"allocation: expected {EXPECTED_WALLETS} wallets, found {len(rows)}"
        )

    by_wallet = {}
    addresses = []
    empty_address_rows = []
    js_unsafe = []

    for line_no, row in enumerate(rows, start=2):
        idx = as_amount(row.get("wallet_index"), f"allocation line {line_no} wallet_index", failures)
        amount = as_amount(row.get("amount_atomic"), f"allocation line {line_no} amount", failures)
        if idx is None or amount is None:
            continue

        if idx in by_wallet:
            failures.append(f"allocation: wallet_index {idx} appears more than once")
            continue
        by_wallet[idx] = amount

        if amount <= 0:
            failures.append(f"allocation: wallet {idx} amount {amount} is not positive")
        if amount > U128_MAX:
            failures.append(f"allocation: wallet {idx} amount exceeds u128")
        if amount > JS_SAFE_MAX:
            js_unsafe.append(idx)

        address = (row.get("address") or "").strip()
        if not address:
            empty_address_rows.append(idx)
        else:
            addresses.append(address)
            reason = validate_address(decoder, address)
            if reason:
                failures.append(f"allocation: wallet {idx} address {address!r}: {reason}")

    expected_ids = set(range(EXPECTED_WALLETS))
    missing = sorted(expected_ids - set(by_wallet))
    extra = sorted(set(by_wallet) - expected_ids)
    if missing:
        failures.append(f"allocation: missing wallet_index values: {missing[:10]}")
    if extra:
        failures.append(f"allocation: unexpected wallet_index values: {extra[:10]}")

    total = sum(by_wallet.values())
    if total != supply:
        delta = total - supply
        failures.append(
            f"allocation: sum {total} != supply {supply} (delta {delta:+d})"
        )

    base, remainder = divmod(supply, EXPECTED_WALLETS)
    expected_amounts = Counter(
        [base] * (EXPECTED_WALLETS - remainder) + [base + 1] * remainder
    )
    actual_amounts = Counter(by_wallet.values())
    if actual_amounts != expected_amounts:
        failures.append(
            "allocation: amounts do not match the documented split "
            f"({EXPECTED_WALLETS - remainder} x {base} + {remainder} x {base + 1})"
        )

    if js_unsafe:
        warnings.append(
            f"allocation: {len(js_unsafe)} of {len(by_wallet)} wallet amounts exceed "
            f"2**53-1 (wallet {js_unsafe[0]} = {by_wallet[js_unsafe[0]]}); "
            "JavaScript front-ends will round them"
        )

    if empty_address_rows:
        message = (
            f"allocation: {len(empty_address_rows)} wallet(s) have no receive address "
            f"(first: {empty_address_rows[:5]})"
        )
        (failures if require_addresses else warnings).append(message)

    duplicates = [a for a, n in Counter(addresses).items() if n > 1]
    if duplicates:
        failures.append(
            f"allocation: {len(duplicates)} address(es) used by more than one wallet "
            f"(first: {duplicates[:3]})"
        )

    return by_wallet


def check_edicts(rows, by_wallet, supply, failures, warnings):
    if len(rows) != EXPECTED_WALLETS:
        failures.append(
            f"edicts: expected {EXPECTED_WALLETS} edicts, found {len(rows)}"
        )

    by_output = {}
    targets = []

    for line_no, row in enumerate(rows, start=2):
        out_idx = as_amount(row.get("output_index"), f"edicts line {line_no} output_index", failures)
        wallet_idx = as_amount(row.get("wallet_index"), f"edicts line {line_no} wallet_index", failures)
        amount = as_amount(row.get("amount_atomic"), f"edicts line {line_no} amount", failures)
        if out_idx is None or wallet_idx is None or amount is None:
            continue

        if out_idx == RUNESTONE_OUTPUT:
            failures.append(
                f"edicts: output {RUNESTONE_OUTPUT} is the runestone OP_RETURN; "
                "runes sent there are burned"
            )
        if out_idx in by_output:
            failures.append(f"edicts: output_index {out_idx} appears more than once")
            continue
        by_output[out_idx] = (wallet_idx, amount)
        targets.append(wallet_idx)

        expected = by_wallet.get(wallet_idx)
        if expected is None:
            failures.append(f"edicts: output {out_idx} maps to unknown wallet {wallet_idx}")
        elif amount != expected:
            failures.append(
                f"edicts: output {out_idx} amount {amount} != wallet {wallet_idx} "
                f"allocation {expected}"
            )
        if amount > U128_MAX:
            failures.append(f"edicts: output {out_idx} amount exceeds u128")

    expected_outputs = set(range(RUNESTONE_OUTPUT + 1, RUNESTONE_OUTPUT + 1 + EXPECTED_WALLETS))
    missing = sorted(expected_outputs - set(by_output))
    extra = sorted(set(by_output) - expected_outputs)
    if missing:
        failures.append(f"edicts: missing output_index values: {missing[:10]}")
    if extra:
        failures.append(f"edicts: unexpected output_index values: {extra[:10]}")

    if Counter(targets) != Counter(range(EXPECTED_WALLETS)):
        failures.append("edicts: wallet mapping is not a one-to-one cover of 0..199")

    total = sum(amount for _, amount in by_output.values())
    if total != supply:
        delta = total - supply
        failures.append(f"edicts: sum {total} != supply {supply} (delta {delta:+d})")

    return by_output


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Conservation check for a rune etch allocation and edict list.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--allocation", type=Path, default=DEFAULT_ALLOCATION,
                        help=f"allocation CSV (default: {DEFAULT_ALLOCATION.name})")
    parser.add_argument("--edicts", type=Path, default=DEFAULT_EDICTS,
                        help=f"edict CSV (default: {DEFAULT_EDICTS.name})")
    parser.add_argument("--supply", type=int, default=DEFAULT_SUPPLY,
                        help="declared max supply in atomic units")
    parser.add_argument("--premine", type=int, default=None,
                        help="etch premine (default: --supply)")
    parser.add_argument("--cap", type=int, default=0,
                        help="etch mint cap (default: 0, no open mint)")
    parser.add_argument("--amount-per-mint", type=int, default=0,
                        help="etch amount per mint (default: 0)")
    parser.add_argument("--require-addresses", action="store_true",
                        help="treat a missing receive address as a failure")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args(argv)

    if args.supply <= 0:
        print("usage: --supply must be positive", file=sys.stderr)
        return EXIT_USAGE
    if args.premine is None:
        args.premine = args.supply
    if args.cap < 0 or args.amount_per_mint < 0 or args.premine < 0:
        print("usage: --premine, --cap and --amount-per-mint must be >= 0", file=sys.stderr)
        return EXIT_USAGE
    if args.supply > U128_MAX:
        print(f"usage: --supply exceeds u128 ({U128_MAX})", file=sys.stderr)
        return EXIT_USAGE

    failures = []
    warnings = []

    try:
        from bip_utils import SegwitBech32Decoder
    except ImportError:
        print(
            "HARNESS ERROR: bip_utils is not installed, so addresses cannot be "
            "checksum-validated; run: pip install bip_utils",
            file=sys.stderr,
        )
        return EXIT_HARNESS

    try:
        allocation_rows = read_rows(args.allocation, ALLOCATION_COLUMNS)
        edict_rows = read_rows(args.edicts, EDICT_COLUMNS)
    except HarnessError as exc:
        print(f"HARNESS ERROR: {exc}", file=sys.stderr)
        return EXIT_HARNESS

    by_wallet = check_allocation(
        allocation_rows, args.supply, args.require_addresses, failures, warnings,
        SegwitBech32Decoder,
    )
    by_output = check_edicts(edict_rows, by_wallet, args.supply, failures, warnings)

    declared = args.premine + args.cap * args.amount_per_mint
    if declared != args.supply:
        failures.append(
            f"etch: premine {args.premine} + cap {args.cap} * amount "
            f"{args.amount_per_mint} = {declared} != supply {args.supply}"
        )

    status = "PASS" if not failures else "FAIL"

    if args.json:
        print(json.dumps({
            "status": status.lower(),
            "supply": args.supply,
            "wallets": len(by_wallet),
            "wallet_sum": sum(by_wallet.values()),
            "edicts": len(by_output),
            "edict_sum": sum(amount for _, amount in by_output.values()),
            "etch": {
                "premine": args.premine,
                "cap": args.cap,
                "amount_per_mint": args.amount_per_mint,
                "declared_supply": declared,
            },
            "failures": failures,
            "warnings": warnings,
        }, indent=2))
    else:
        filled = sum(1 for row in allocation_rows if (row.get("address") or "").strip())
        print(f"allocation : {len(by_wallet)} wallets, sum {sum(by_wallet.values())}")
        print(f"addresses  : {filled} checked (bech32m)")
        print(f"edicts     : {len(by_output)} edicts on outputs "
              f"{min(by_output) if by_output else '-'}..{max(by_output) if by_output else '-'}, "
              f"sum {sum(amount for _, amount in by_output.values())}")
        print(f"etch       : premine {args.premine} + {args.cap} x {args.amount_per_mint} "
              f"= {declared}")
        print(f"supply     : {args.supply}")
        for message in warnings:
            print(f"WARN  {message}")
        for message in failures:
            print(f"FAIL  {message}")
        print(f"\n{status}")

    return EXIT_PASS if status == "PASS" else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
