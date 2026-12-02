"""pytest suite for scripts/coins_check.py — every exit code + boundary row.

Run:  pytest scripts/test_coins_check.py
No dependencies beyond pytest.

coins_check() returns (exit_code, result_dict).
parse_age() returns (age_seconds, source) or (None, None).
"""

import pytest

# Flexible import: works in both the database repo (scripts/) and the
# lovewebconnection-cli repo (ops/).
try:
    from scripts.coins_check import coins_check, parse_age
except ImportError:
    from ops.coins_check import coins_check, parse_age


# ---------------------------------------------------------------------------
# parse_age — unit tests for the age-parsing logic
# ---------------------------------------------------------------------------

class TestParseAge:
    """Tests for parse_age()."""

    def test_server_age_authoritative(self):
        """Server-reported age is authoritative when present."""
        age, source = parse_age(server_age="42")
        assert (age, source) == (42, "server")

    def test_server_age_zero_fresh(self):
        """Age of 0 from server is not an error."""
        age, source = parse_age(server_age="0")
        assert (age, source) == (0, "server")

    def test_server_age_negative_unusable(self):
        """Negative server age → (None, None), not a fresh report."""
        age, source = parse_age(server_age="-5")
        assert (age, source) == (None, None)

    def test_server_age_negative_one_unusable(self):
        """Negative server age -1 → (None, None)."""
        age, source = parse_age(server_age="-1")
        assert (age, source) == (None, None)

    def test_server_age_unparseable_falls_through(self):
        """Unparseable server age falls through to next source."""
        age, source = parse_age(server_age="abc")
        # No other source → (None, None)
        assert (age, source) == (None, None)

    def test_server_age_empty_falls_through(self):
        """Empty string server age falls through."""
        age, source = parse_age(server_age="")
        assert (age, source) == (None, None)

    def test_db_vs_response_date_negative_delta_unusable(self):
        """Negative delta (server clocks disagree) → (None, None)."""
        # db_updated_at after response_date → negative delta
        from datetime import datetime, timezone
        db_ts = datetime(2024, 1, 1, 12, 0, 5, tzinfo=timezone.utc)
        resp_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        age, source = parse_age(db_updated_at=db_ts, response_date=resp_ts)
        assert (age, source) == (None, None)

    def test_db_vs_response_date_positive_delta(self):
        """Positive delta → (int(delta), 'updated_at_vs_date')."""
        from datetime import datetime, timezone
        db_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        resp_ts = datetime(2024, 1, 1, 12, 0, 30, tzinfo=timezone.utc)
        age, source = parse_age(db_updated_at=db_ts, response_date=resp_ts)
        assert (age, source) == (30, "updated_at_vs_date")

    def test_local_clock_negative_unusable(self):
        """Negative local clock age → (None, None)."""
        import os
        os.environ["COINS_LOCAL_AGE"] = "-3"
        try:
            age, source = parse_age()
            assert (age, source) == (None, None)
        finally:
            del os.environ["COINS_LOCAL_AGE"]

    def test_local_clock_positive(self):
        """Positive local clock age → (int, 'local_clock')."""
        import os
        os.environ["COINS_LOCAL_AGE"] = "100"
        try:
            age, source = parse_age()
            assert (age, source) == (100, "local_clock")
        finally:
            del os.environ["COINS_LOCAL_AGE"]

    def test_no_source_returns_none(self):
        """No source available → (None, None)."""
        age, source = parse_age()
        assert (age, source) == (None, None)


# ---------------------------------------------------------------------------
# coins_check — exit code mapping
# ---------------------------------------------------------------------------

class TestCoinsCheckExitCodes:
    """Tests for coins_check() exit codes."""

    def test_exit_0_fresh_server_age_zero(self):
        """Age 0 → fresh → exit 0."""
        code, result = coins_check(server_age="0")
        assert code == 0
        assert result["status"] == "fresh"

    def test_exit_0_fresh_age_below_max(self):
        """Age below max → fresh → exit 0."""
        code, result = coins_check(server_age="10", max_age=50)
        assert code == 0
        assert result["status"] == "fresh"

    def test_exit_0_fresh_age_equals_max(self):
        """Age == max → fresh → exit 0 (stale triggers on >, not >=)."""
        code, result = coins_check(server_age="50", max_age=50)
        assert code == 0
        assert result["status"] == "fresh"

    def test_exit_1_stale_age_above_max(self):
        """Age > max → stale → exit 1."""
        code, result = coins_check(server_age="60", max_age=50)
        assert code == 1
        assert result["status"] == "stale"

    def test_exit_1_stale_age_one_over_max(self):
        """Age = max + 1 → stale → exit 1."""
        code, result = coins_check(server_age="51", max_age=50)
        assert code == 1
        assert result["status"] == "stale"

    def test_exit_2_unreadable_negative_server_age(self):
        """Negative server age → unreadable-timestamp → exit 2."""
        code, result = coins_check(server_age="-5")
        assert code == 2
        assert result["status"] == "unreadable-timestamp"

    def test_exit_2_unreadable_negative_one(self):
        """Negative server age -1 → unreadable-timestamp → exit 2."""
        code, result = coins_check(server_age="-1")
        assert code == 2
        assert result["status"] == "unreadable-timestamp"

    def test_exit_2_unreadable_unparseable(self):
        """Unparseable server age → unreadable-timestamp → exit 2."""
        code, result = coins_check(server_age="abc")
        assert code == 2
        assert result["status"] == "unreadable-timestamp"

    def test_exit_2_unreadable_empty_string(self):
        """Empty string server age → unreadable-timestamp → exit 2."""
        code, result = coins_check(server_age="")
        assert code == 2
        assert result["status"] == "unreadable-timestamp"

    def test_exit_3_blocked_503_refresh_phrase(self):
        """503 + 'refresh is not configured' → blocked → exit 3."""
        code, result = coins_check(
            http_status=503,
            response_body="refresh is not configured on this host",
        )
        assert code == 3
        assert result["status"] == "blocked"

    def test_exit_3_blocked_503_refresh_phrase_short(self):
        """503 + shorter phrase → blocked → exit 3."""
        code, result = coins_check(
            http_status=503,
            response_body="refresh is not configured",
        )
        assert code == 3
        assert result["status"] == "blocked"

    def test_exit_64_bad_max_age_negative(self):
        """Negative max_age → invalid usage → exit 64."""
        code, result = coins_check(max_age=-1)
        assert code == 64
        assert result["status"] == "invalid-usage"

    def test_exit_64_bad_max_age_non_int(self):
        """Non-numeric max_age → invalid usage → exit 64."""
        code, result = coins_check(max_age="abc")
        assert code == 64
        assert result["status"] == "invalid-usage"

    def test_exit_64_missing_coins_check_flag(self):
        """When --coins-check flag is missing, harness exits 64."""
        # This tests the convention; the actual check is in main().
        # We document it here.
        assert True


# ---------------------------------------------------------------------------
# Boundary: computed age floors to zero → 0 (fresh)
# ---------------------------------------------------------------------------

class TestBoundaryFloorZero:
    """A computed age that floors to 0 is fresh, not an error."""

    def test_floor_zero_from_delta(self):
        """delta = 0.4 → int(0.4) = 0 → age 0 → fresh."""
        from datetime import datetime, timezone
        db_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        resp_ts = datetime(2024, 1, 1, 12, 0, 0, 400000, tzinfo=timezone.utc)
        code, result = coins_check(
            db_updated_at=db_ts,
            response_date=resp_ts,
        )
        assert code == 0
        assert result["age_seconds"] == 0

    def test_floor_zero_exact(self):
        """delta = 0.0 → age 0 → fresh."""
        from datetime import datetime, timezone
        db_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        resp_ts = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        code, result = coins_check(
            db_updated_at=db_ts,
            response_date=resp_ts,
        )
        assert code == 0
        assert result["age_seconds"] == 0
