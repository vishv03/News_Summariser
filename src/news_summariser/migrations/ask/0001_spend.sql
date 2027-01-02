-- What `ask` has spent, so its own monthly limit can be enforced (ADR 0011). Same columns as
-- state.db's spend table, so budget.py works with both.

CREATE TABLE spend (
    id                 INTEGER PRIMARY KEY,
    at                 TEXT NOT NULL,     -- ISO 8601 UTC; the month is UTC too
    model              TEXT NOT NULL,
    purpose            TEXT NOT NULL CHECK (purpose = 'ask'),
    dev                INTEGER NOT NULL DEFAULT 0 CHECK (dev IN (0, 1)),
    input_tokens       INTEGER NOT NULL,
    output_tokens      INTEGER NOT NULL,  -- includes thinking tokens, which are billed as output
    cache_write_tokens INTEGER NOT NULL,
    cache_read_tokens  INTEGER NOT NULL,
    cost_usd           REAL NOT NULL
);
CREATE INDEX spend_at ON spend (at);
