"""Bounds for newly uploaded source bytes, separate from transport/archive sizes."""

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILE_BASE64_CHARS = 4 * ((MAX_FILE_BYTES + 2) // 3)
MAX_JSON_BODY_BYTES = 12 * 1024 * 1024
JSON_FILE_REQUEST_SLOTS = 2
