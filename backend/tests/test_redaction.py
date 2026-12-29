from __future__ import annotations

from meridian.core.redaction import REDACTED, is_sensitive_key, redact, redact_mapping


def test_redact_nvapi_key() -> None:
    text = "call failed with nvapi-AbCdEf1234567890 in header"
    out = redact(text)
    assert "nvapi-AbCdEf1234567890" not in out
    assert REDACTED in out


def test_redact_bearer_token() -> None:
    out = redact("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig")
    assert "eyJhbGciOiJIUzI1NiJ9" not in out
    assert REDACTED in out


def test_redact_key_value_pairs() -> None:
    for text, secret in [
        ("api_key=supersecret123", "supersecret123"),
        ("password: hunter2pass", "hunter2pass"),
        ("token=abc123def456", "abc123def456"),
        ("cookie: session=xyz987654", "xyz987654"),
    ]:
        out = redact(text)
        assert secret not in out, (text, out)
        assert REDACTED in out


def test_redact_mapping_hides_sensitive_keys_and_nested_values() -> None:
    payload = {
        "api_key": "plain-value",
        "Authorization": "Bearer abcdef123456",
        "nested": {"x-meridian-token": "tok", "safe": "nvapi-ZZZZZZ999999"},
        "list": ["token=secretvalue", 42],
    }
    out = redact_mapping(payload)
    assert out["api_key"] == REDACTED
    assert out["Authorization"] == REDACTED
    assert out["nested"]["x-meridian-token"] == REDACTED
    assert "nvapi-ZZZZZZ999999" not in out["nested"]["safe"]
    assert "secretvalue" not in out["list"][0]
    assert out["list"][1] == 42


def test_sensitive_key_detection() -> None:
    assert is_sensitive_key("NVIDIA_API_KEY")
    assert is_sensitive_key("X-Meridian-Token")
    assert is_sensitive_key("set-cookie")
    assert not is_sensitive_key("model")
    assert not is_sensitive_key("stealth_compatibility_mode")


def test_redact_leaves_plain_text_untouched() -> None:
    assert redact("normal log line with model=nemotron") == "normal log line with model=nemotron"
