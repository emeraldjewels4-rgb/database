#!/usr/bin/env python3
"""
gen_wallets.py - generate BIP39/BIP86 (taproot, P2TR) wallets for the distribution list.

Writes two files:

    wallets.csv            wallet_index,address,derivation_path      (public)
    secrets/mnemonics.csv  wallet_index,mnemonic,derivation_path     (SECRET)

`wallets.csv` is safe to share and is what fills the allocation CSV's address
column. `secrets/mnemonics.csv` controls the funds: it is written with mode 600
and is listed in .gitignore, and this script refuses to overwrite it unless you
pass --force, so a re-run cannot destroy keys you already funded.

Usage:
    python3 gen_wallets.py --count 200 --fill-allocation
    python3 gen_wallets.py --count 200 --force --fill-allocation

Exit codes:
    0  OK
    2  HARNESS   bip_utils missing, or output would overwrite existing secrets
    64 USAGE     bad arguments
"""

import argparse
import csv
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_WALLETS = HERE / "wallets.csv"
DEFAULT_SECRETS = HERE / "secrets" / "mnemonics.csv"
DEFAULT_ALLOCATION = HERE / "allocation.csv"
DERIVATION_PATH = "m/86'/0'/0'/0/0"

EXIT_OK = 0
EXIT_HARNESS = 2
EXIT_USAGE = 64


def generate(count: int, words: int):
    """Return [(address, mnemonic, path), ...] using real BIP39/BIP86 derivation."""
    from bip_utils import (
        Bip39MnemonicGenerator,
        Bip39SeedGenerator,
        Bip39WordsNum,
        Bip86,
        Bip86Coins,
    )

    words_num = Bip39WordsNum.WORDS_NUM_12 if words == 12 else Bip39WordsNum.WORDS_NUM_24
    out = []
    for _ in range(count):
        mnemonic = Bip39MnemonicGenerator().FromWordsNumber(words_num)
        seed = Bip39SeedGenerator(mnemonic).Generate()
        address = (
            Bip86.FromSeed(seed, Bip86Coins.BITCOIN)
            .PublicKey()
            .ToAddress()
        )
        out.append((address, mnemonic, DERIVATION_PATH))
    return out


def write_wallets(path: Path, wallets) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["wallet_index", "address", "derivation_path"])
        for index, (address, _, derivation) in enumerate(wallets):
            writer.writerow([index, address, derivation])


def write_secrets(path: Path, wallets) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["wallet_index", "mnemonic", "derivation_path"])
        for index, (_, mnemonic, derivation) in enumerate(wallets):
            writer.writerow([index, mnemonic, derivation])
    path.chmod(0o600)


def fill_allocation(path: Path, wallets) -> tuple:
    """Put each address into allocation.csv, leaving amounts untouched."""
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        if "address" not in fields:
            raise SystemExit("allocation.csv has no address column")
        rows = list(reader)

    before = sum(int(row["amount_atomic"]) for row in rows)

    for row in rows:
        index = int(row["wallet_index"])
        if 0 <= index < len(wallets):
            row["address"] = wallets[index][0]

    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    after = sum(int(row["amount_atomic"]) for row in rows)
    return before, after, len(rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--count", type=int, default=200)
    parser.add_argument("--words", type=int, choices=(12, 24), default=12)
    parser.add_argument("--wallets", type=Path, default=DEFAULT_WALLETS)
    parser.add_argument("--secrets", type=Path, default=DEFAULT_SECRETS)
    parser.add_argument("--allocation", type=Path, default=DEFAULT_ALLOCATION)
    parser.add_argument("--fill-allocation", action="store_true",
                        help="write the generated addresses into allocation.csv")
    parser.add_argument("--force", action="store_true",
                        help="overwrite an existing secrets file (destroys those keys)")
    args = parser.parse_args(argv)

    if args.count <= 0:
        print("usage: --count must be positive", file=sys.stderr)
        return EXIT_USAGE

    if args.secrets.exists() and not args.force:
        print(
            f"HARNESS ERROR: {args.secrets} already exists; refusing to overwrite keys "
            "(pass --force only if you are sure they hold nothing)",
            file=sys.stderr,
        )
        return EXIT_HARNESS

    try:
        wallets = generate(args.count, args.words)
    except ImportError:
        print(
            "HARNESS ERROR: bip_utils is not installed "
            "(pip install bip_utils)",
            file=sys.stderr,
        )
        return EXIT_HARNESS

    write_wallets(args.wallets, wallets)
    write_secrets(args.secrets, wallets)

    print(f"wallets   {len(wallets)} -> {args.wallets}")
    print(f"secrets   {len(wallets)} -> {args.secrets} (mode 600, gitignored)")
    print(f"first     {wallets[0][0]}")
    print(f"last      {wallets[-1][0]}")

    if args.fill_allocation:
        before, after, rows = fill_allocation(args.allocation, wallets)
        print(f"allocation {rows} rows filled; sum {before} -> {after} "
              f"({'unchanged' if before == after else 'CHANGED'})")

    print(
        "\nWARNING: these keys were generated on a shared cloud VM. Treat them as "
        "compromised-by-default: sweep to your own wallet, or regenerate from "
        "entropy you control, before any real value sits on them.",
        file=sys.stderr,
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
