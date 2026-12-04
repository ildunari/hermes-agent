"""A replayed reasoning blob past its TTL routes to the replay-strip recovery (#156189)."""

import pytest

from agent.error_classifier import FailoverReason, classify_api_error


class _APIError(Exception):
    def __init__(self, message, status_code=None, body=None):
        super().__init__(message)
        self.status_code, self.body = status_code, body or {}


# Verbatim OpenCode Go body for an expired blob; Meta AI's Responses endpoint sends the same body.
_EXPIRED = {"model": "muse-spark-1.3-contributor", "error": {
    "code": None, "message": "reasoning `encrypted_content` has expired",
    "param": None, "type": "invalid_request_error"}}


@pytest.mark.parametrize("provider", ["opencode-go", "meta-ai"])
def test_expired_replay_blob_reaches_replay_strip(provider):
    error = _APIError(f"Error code: 400 - {_EXPIRED}", status_code=400, body=_EXPIRED)
    result = classify_api_error(error, provider=provider, model="muse-spark-1.3-contributor")
    assert result.reason == FailoverReason.invalid_encrypted_content
    assert result.retryable is True
    assert result.should_fallback is False


def test_unrelated_expiry_400_stays_out_of_replay_strip():
    """Only an ``encrypted_content`` expiry strips replay; other "has expired" 400s keep their verdict."""
    body = {"error": {"code": None, "message": "The uploaded file has expired", "param": None,
                      "type": "invalid_request_error"}}
    error = _APIError(f"Error code: 400 - {body}", status_code=400, body=body)
    result = classify_api_error(error, provider="meta-ai", model="muse-spark-1.3-contributor")
    assert result.reason != FailoverReason.invalid_encrypted_content
