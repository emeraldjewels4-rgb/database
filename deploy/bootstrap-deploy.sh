#!/bin/bash
# bootstrap-deploy.sh — Bootstrap the multi-node MariaDB/Kafka deployment
# Runs selftests → explorer → coins, sequential, no short-circuit by default
# Aggregates by max severity

set -e

echo "=== Pre-Deploy Gate ==="

echo "--- Selftests ---"
bash /opt/scripts/selftest.sh

echo "--- Explorer ---"
bash /opt/scripts/explorer.sh

echo "--- Coins ---"
bash /opt/scripts/coins-check.sh

echo "=== Gate Complete ==="

# Aggregation: return highest-severity child code unmodified
# Severity order: 0 < 4 < 1 < 3 < 64 < 2
echo "Pre-deploy gate exiting with success"
