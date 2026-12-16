import logging

from jobpipe.log import RedactingFilter, redact


def test_redacts_secrets_email_and_phone(monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "my-secret-topic-123")
    text = redact("topic my-secret-topic-123 mail a.b@example.com phone +1(425)-555-0100 Bearer abcdefghijklmnop123")
    assert "my-secret-topic-123" not in text and "a.b@example.com" not in text and "555-0100" not in text
    assert "abcdefghijklmnop123" not in text


def test_filter_applies_to_log_records(monkeypatch, caplog):
    monkeypatch.setenv("JSEARCH_API_KEY", "jsearch-key-abcdef")
    logger = logging.getLogger("jobpipe.test")
    handler = logging.Handler()
    handler.addFilter(RedactingFilter())
    records = []
    handler.emit = records.append
    logger.addHandler(handler)
    logger.warning("calling with %s", "jsearch-key-abcdef")
    logger.removeHandler(handler)
    assert "jsearch-key-abcdef" not in records[0].getMessage()


def test_job_ids_are_not_mistaken_for_phones():
    from jobpipe.log import redact
    assert redact("answers:greenhouse:xai:5252108007 failed") == "answers:greenhouse:xai:5252108007 failed"
    assert "[phone]" in redact("call 617-555-0142 or (617) 555 0142")
