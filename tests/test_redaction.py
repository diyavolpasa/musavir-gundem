from app.security.redaction import REDACTED, redact_text, redact_value


def test_redacts_secrets_in_text() -> None:
    value = "api_key=abc123 password:secret Authorization: Bearer token-value"
    result = redact_text(value)
    assert "abc123" not in result
    assert "secret" not in result
    assert "token-value" not in result
    assert result.count(REDACTED) == 3


def test_redacts_nested_values() -> None:
    result = redact_value({"provider": {"access_token": "secret"}, "enabled": True})
    assert result == {"provider": {"access_token": REDACTED}, "enabled": True}

