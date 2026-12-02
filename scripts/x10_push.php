<?php
// x10_push.php — Node-specific pusher for x10 node
// Uses prepared statements, omits `id`, checks errors, wraps batches in transactions

// The endpoint and credential come from the environment, never from this file.
// deploy/secrets.env defines X10_HOST, X10_PORT, X10_USER and X10_PASSWORD; the
// deploy path sources that file with `set -a`, so a child inherits them. These
// keys are not per-node, so they stay bare.
//
// Fail closed before a connection exists: a missing, empty or whitespace-only
// value is BLOCKED (3), never a fallback. A blank user or key would otherwise
// reach PDO as a placeholder and authenticate as nobody.
$missing = [];
foreach (["X10_HOST", "X10_PORT", "X10_USER", "X10_PASSWORD"] as $key) {
    $value = getenv($key);
    if ($value === false || trim($value) === "") {
        $missing[] = $key;
    }
}
if ($missing) {
    fwrite(
        STDERR,
        "x10_push: missing or empty " . implode(", ", $missing)
            . " in the environment (expected from deploy/secrets.env)\n"
    );
    exit(3);
}

// DB connection
$pdo = new PDO(
    sprintf(
        "mysql:host=%s;port=%s;dbname=fiatgodx_scan;charset=utf8mb4",
        getenv("X10_HOST"),
        getenv("X10_PORT")
    ),
    getenv("X10_USER"),
    getenv("X10_PASSWORD"),
    [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]
);

// Begin transaction
$pdo->beginTransaction();

try {
    foreach ($records as $r) {
        // Prepared statement: omit `id`, let auto-increment handle PK
        $stmt = $pdo->prepare(
            "INSERT INTO ledger_entries (origin_node, amount, timestamp) VALUES (?, ?, ?)"
        );
        $stmt->execute([
            $r["origin_node"],
            $r["amount"],
            $r["timestamp"]
        ]);
    }
    // Commit transaction
    $pdo->commit();
    echo "Successfully pushed " . count($records) . " records to ledger_entries\n";
} catch (Exception $e) {
    // Rollback on error
    $pdo->rollBack();
    echo "Error: " . $e->getMessage() . "\n";
    exit(1);
}
