"""
Tests for HOTP/TOTP functions.
Validates that our HOTP implementation produces consistent results.
"""
from Euserv_Renewal import _hotp as hotp


class TestHOTP:
    """
    Test cases for hotp() function.
    Uses a test key to verify consistent output.
    """

    # Test key (Base32 encoded)
    TEST_KEY = "GEZDGNBVGY3TQOJQ"

    def test_output_is_6_digits(self):
        """Test that output is always 6 digits."""
        for i in range(20):
            result = hotp(self.TEST_KEY, i)
            assert len(result) == 6, f"Counter {i}: expected 6 digits, got {len(result)}"
            assert result.isdigit(), f"Counter {i}: expected digits only, got {result}"

    def test_consistency(self):
        """Test that same inputs produce same outputs."""
        for i in range(10):
            result1 = hotp(self.TEST_KEY, i)
            result2 = hotp(self.TEST_KEY, i)
            assert result1 == result2, f"Counter {i}: inconsistent results"

    def test_different_counters_different_results(self):
        """Test that different counters produce different results (mostly)."""
        results = [hotp(self.TEST_KEY, i) for i in range(100)]
        # At least 90% should be unique (allowing for some collisions)
        unique_count = len(set(results))
        assert unique_count >= 90, f"Expected at least 90 unique results, got {unique_count}"

    def test_different_keys_different_results(self):
        """Test that different keys produce different results."""
        key1 = "GEZDGNBVGY3TQOJQ"
        key2 = "JBSWY3DPEHPK3PXP"
        result1 = hotp(key1, 0)
        result2 = hotp(key2, 0)
        assert result1 != result2, "Different keys should produce different results"

    def test_lowercase_key(self):
        """Test that lowercase keys work (should be converted to uppercase)."""
        result_upper = hotp("GEZDGNBVGY3TQOJQ", 0)
        result_lower = hotp("gezdgnbvgy3tqojq", 0)
        assert result_upper == result_lower, "Case should not affect result"

    def test_rfc4226_test_vectors(self):
        """Test against official RFC 4226 Appendix D test vectors."""
        key = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        expected = [
            "755224",
            "287082",
            "359152",
            "969429",
            "338314",
            "254676",
            "287922",
            "162583",
            "399871",
            "520489",
        ]
        for counter, expected_code in enumerate(expected):
            result = hotp(key, counter)
            assert result == expected_code, (
                f"Counter {counter}: expected {expected_code}, got {result}"
            )

    def test_key_with_spaces(self):
        """Test that spaces in the key are ignored."""
        assert hotp("GEZD GNBV GY3T QOJQ", 0) == hotp("GEZDGNBVGY3TQOJQ", 0)

    def test_key_with_hyphens(self):
        """Test that hyphens in the key are ignored."""
        assert hotp("GEZD-GNBV-GY3T-QOJQ", 0) == hotp("GEZDGNBVGY3TQOJQ", 0)

    def test_key_with_newline(self):
        """Test that newlines in the key are ignored."""
        assert hotp("GEZDGNBV\nGY3TQOJQ", 0) == hotp("GEZDGNBVGY3TQOJQ", 0)

    def test_key_with_existing_padding(self):
        """Test that existing '=' padding is accepted."""
        assert hotp("GEZDGNBVGY3TQOJQ=", 0) == hotp("GEZDGNBVGY3TQOJQ", 0)

    def test_key_with_mixed_formatting(self):
        """Test that spaces, hyphens, newlines and padding are all accepted."""
        assert hotp("GEZD GNBV-GY3T\nQOJQ=", 0) == hotp("GEZDGNBVGY3TQOJQ", 0)
