SENSITIVE_KEYS = {
    "address", "authorization", "email", "name", "password", "phone",
    "secret", "ssn", "token",
}


def redact(value):
    if isinstance(value, dict):
        return {
            str(key): "[REDACTED]" if str(key).lower() in SENSITIVE_KEYS else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value
