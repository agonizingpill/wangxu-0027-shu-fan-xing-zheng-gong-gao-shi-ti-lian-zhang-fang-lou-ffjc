-- Stable precedent identity survives year-based renumbering of the display code.
ALTER TABLE approval_precedents
    ADD COLUMN identity text;
UPDATE approval_precedents SET identity = code WHERE identity IS NULL;
ALTER TABLE approval_precedents
    ALTER COLUMN identity SET NOT NULL,
    ADD CONSTRAINT approval_precedents_identity_key UNIQUE (identity);

-- A renumber never overwrites history: every code change is appended here.
CREATE TABLE precedent_renumbers (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    identity text NOT NULL,
    previous_code text NOT NULL,
    next_code text NOT NULL,
    changed_by text NOT NULL REFERENCES users(username),
    changed_at timestamptz NOT NULL DEFAULT now(),
    CHECK (previous_code <> next_code)
);
-- Full renumber chain lookup for one stable record (table-prefixed name: index
-- names are schema-global and must not clash with the constraint above).
CREATE INDEX precedent_renumbers_identity_id_idx ON precedent_renumbers(identity, id);

-- Whole-library backfill ledger: the batch rows are inserted in one transaction,
-- so a failure rolls the library back to its pre-backfill state.
CREATE TABLE precedent_backfill_batches (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    added_count integer NOT NULL CHECK (added_count > 0),
    prior_digest text NOT NULL CHECK (length(prior_digest)=64),
    resulting_digest text NOT NULL CHECK (length(resulting_digest)=64),
    filed_by text NOT NULL REFERENCES users(username),
    filed_at timestamptz NOT NULL DEFAULT now()
);

-- Retry of an edition plan reuses the existing suggestion instead of inserting
-- another. The idempotency lookup is served by the existing unique index on
-- chapter_plans(notice_code, edition, id), whose leading columns already match,
-- so no extra index is needed here.
ALTER TABLE chapter_plans
    ADD COLUMN same_topic_sample integer;
