-- Rule sets are immutable once inserted; publishing = insert + move the pointer.
CREATE TABLE rule_sets (
    version     SERIAL PRIMARY KEY,
    rules       JSONB       NOT NULL,
    note        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Single row: which version new quotes use.
CREATE TABLE active_ruleset (
    id       INT PRIMARY KEY CHECK (id = 1),
    version  INT NOT NULL REFERENCES rule_sets(version)
);

-- Every quote pins one version and stores the inputs needed to replay it.
CREATE TABLE quotes (
    id           TEXT PRIMARY KEY,
    version      INT  NOT NULL REFERENCES rule_sets(version),
    customer_id  TEXT,
    branch       TEXT,
    cart         JSON  NOT NULL,   -- JSON not JSONB: stored as text, never queried inside
    context      JSON  NOT NULL,   -- visits / claimed / excluded rules at pricing time
    result       JSON  NOT NULL,   -- total, lines, trace
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE orders (
    id           TEXT PRIMARY KEY,
    quote_id     TEXT NOT NULL REFERENCES quotes(id),
    customer_id  TEXT,
    branch       TEXT,
    status       TEXT NOT NULL CHECK (status IN ('RESERVED', 'CONFIRMED')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX orders_customer_month ON orders (customer_id, created_at);

-- Once-per-30-days redemptions. A RESERVED claim only counts until expires_at,
-- so an abandoned order frees the offer on its own (no cleanup job needed).
CREATE TABLE claims (
    id           BIGSERIAL PRIMARY KEY,
    customer_id  TEXT NOT NULL,
    rule_id      TEXT NOT NULL,
    order_id     TEXT NOT NULL REFERENCES orders(id),
    status       TEXT NOT NULL CHECK (status IN ('RESERVED', 'CONFIRMED')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL
);
CREATE INDEX claims_customer_rule ON claims (customer_id, rule_id, created_at);

CREATE TABLE returns (
    order_id    TEXT NOT NULL REFERENCES orders(id),
    line_index  INT  NOT NULL,
    refund      INT  NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (order_id, line_index)
);

-- Start with an empty rule set so quoting works before the first publish.
INSERT INTO rule_sets (version, rules, note) VALUES (1, '[]', 'empty initial rule set');
SELECT setval('rule_sets_version_seq', 1);
INSERT INTO active_ruleset (id, version) VALUES (1, 1);
