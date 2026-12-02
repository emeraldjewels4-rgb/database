<?php
<?php
// x10_push.php — Node-specific pusher for x10 node
// Uses prepared statements, omits `id`, checks errors, wraps batches in transactions

// DB connection
$pdo = new PDO(
    "mysql:host=x10-host;dbname=fiatgodx_scan",
    "scan",
    "PASSWORD",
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
", "sha": "720decee7ad59db8db3e6edf3d859772ccaeb081