"""Plain-language consequences derived from observed outcomes."""

STATE_NAMES = {
    "23514": "check violation", "23502": "not-null violation",
    "23505": "unique violation", "55P03": "lock timeout", "57014": "statement canceled",
}
MESSAGES = {
    "23514": "The writer's statement violates the check constraint.",
    "23502": "A row still has a missing normalized reference.",
    "23505": "The write collides with a value that must be unique.",
    "55P03": "The operation waited longer than the configured lock timeout.",
    "57014": "PostgreSQL canceled the statement before it finished.",
    "derived_equals": "The stored normalized reference differs from the declared transform.",
    "not_null": "One or more rows have a missing normalized reference.",
    "row_count_preserved": "Observed rows differ from the starting rows and successful inserts.",
    "unique": "Two rows have the same normalized reference.",
    "source_null": "The transform produces NULL for a declared input.",
    "unknown": "This measurement is unavailable. Readiness needs a successful check.",
    "legacy_drift": "A v1 update leaves the normalized reference stale until P2c repairs it.",
    "legacy_null": "A v1 insert leaves a NULL for a re-sweep or post-retirement repair.",
}


def consequence(code, writer=None, operation=None):
    if code == "23514" and writer == "v1" and operation == "insert":
        return "Older checkout instances would fail to create orders if this field became required now."
    return MESSAGES.get(code, "Review the observed evidence before advancing.")

