-- migrate:up
-- Data-model constraints preserved verbatim:
-- "For durations require a valid start and end with start <= end"
-- "For a point use only valid_end as the reported date, with null start and explicit valid_kind=instant"
-- "zero is valid, never use binary floats or convert units."

CREATE ROLE sec_facts_owner
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT;
CREATE ROLE sec_facts_migrator
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
CREATE ROLE market_data_worker
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
CREATE ROLE research_reader
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;

GRANT sec_facts_owner TO sec_facts_migrator;

CREATE SCHEMA sec_facts AUTHORIZATION sec_facts_owner;
SET ROLE sec_facts_owner;

REVOKE ALL ON SCHEMA sec_facts FROM PUBLIC;
GRANT USAGE ON SCHEMA sec_facts TO market_data_worker, research_reader;

ALTER DEFAULT PRIVILEGES IN SCHEMA sec_facts
    REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA sec_facts
    REVOKE ALL ON SEQUENCES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA sec_facts
    REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

CREATE TABLE sec_facts.verified_receipts (
    verified_receipt_id text PRIMARY KEY
        CHECK (verified_receipt_id ~ '^[0-9a-f]{64}$'),
    provider text NOT NULL CHECK (provider = 'sec_edgar'),
    dataset text NOT NULL CHECK (dataset IN ('companyfacts', 'submissions')),
    cik text NOT NULL CHECK (cik ~ '^[0-9]{10}$'),
    run_id text NOT NULL CHECK (run_id <> ''),
    item_id text NOT NULL CHECK (item_id <> ''),
    attempt_id text NOT NULL CHECK (attempt_id <> ''),
    receipt_key text NOT NULL CHECK (receipt_key <> ''),
    receipt_version_id text NOT NULL CHECK (receipt_version_id <> ''),
    outcome_key text NOT NULL CHECK (outcome_key <> ''),
    outcome_version_id text NOT NULL CHECK (outcome_version_id <> ''),
    raw_key text NOT NULL CHECK (raw_key <> ''),
    raw_version_id text NOT NULL CHECK (raw_version_id <> ''),
    raw_sha256 text NOT NULL CHECK (raw_sha256 ~ '^[0-9a-f]{64}$'),
    raw_size_bytes bigint NOT NULL CHECK (raw_size_bytes >= 0),
    http_status integer NOT NULL CHECK (http_status BETWEEN 200 AND 299),
    retrieved_at timestamptz NOT NULL,
    CONSTRAINT verified_receipts_object_version_uq
        UNIQUE (receipt_key, receipt_version_id),
    CONSTRAINT verified_receipts_attempt_uq
        UNIQUE (run_id, item_id, attempt_id),
    CONSTRAINT verified_receipts_reference_uq
        UNIQUE (verified_receipt_id, provider, cik, dataset)
);

CREATE TABLE sec_facts.reported_fact_versions (
    fact_version_id text PRIMARY KEY CHECK (fact_version_id ~ '^[0-9a-f]{64}$'),
    provider text NOT NULL CHECK (provider = 'sec_edgar'),
    cik text NOT NULL CHECK (cik ~ '^[0-9]{10}$'),
    taxonomy text NOT NULL CHECK (taxonomy <> ''),
    concept text NOT NULL CHECK (concept <> ''),
    reported_unit text NOT NULL CHECK (reported_unit <> ''),
    amount numeric NOT NULL,
    accession text NOT NULL CHECK (accession ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'),
    valid_kind text NOT NULL CHECK (valid_kind IN ('duration', 'instant')),
    valid_start date,
    valid_end date NOT NULL,
    CONSTRAINT reported_fact_valid_period_ck CHECK (
        (valid_kind = 'duration' AND valid_start IS NOT NULL AND valid_start <= valid_end)
        OR
        (valid_kind = 'instant' AND valid_start IS NULL)
    ),
    CONSTRAINT reported_fact_finite_amount_ck
        CHECK (amount::text NOT IN ('NaN', 'Infinity', '-Infinity')),
    CONSTRAINT reported_fact_link_reference_uq
        UNIQUE (fact_version_id, provider, cik, accession)
);

COMMENT ON CONSTRAINT reported_fact_valid_period_ck
    ON sec_facts.reported_fact_versions IS
    'For durations require a valid start and end with start <= end; for a point use only valid_end as the reported date, with null start and explicit valid_kind=instant';
COMMENT ON COLUMN sec_facts.reported_fact_versions.amount IS
    'zero is valid, never use binary floats or convert units.';

CREATE UNIQUE INDEX reported_fact_duration_identity_uq
    ON sec_facts.reported_fact_versions
        (provider, cik, taxonomy, concept, reported_unit, valid_start, valid_end, accession, amount)
    WHERE valid_kind = 'duration';
CREATE UNIQUE INDEX reported_fact_instant_identity_uq
    ON sec_facts.reported_fact_versions
        (provider, cik, taxonomy, concept, reported_unit, valid_end, accession, amount)
    WHERE valid_kind = 'instant';
CREATE INDEX reported_fact_natural_key_idx
    ON sec_facts.reported_fact_versions
        (provider, cik, taxonomy, concept, reported_unit, valid_kind, valid_start, valid_end);
CREATE INDEX reported_fact_accession_idx
    ON sec_facts.reported_fact_versions (provider, cik, accession);

CREATE TABLE sec_facts.value_evidence_links (
    fact_version_id text NOT NULL,
    verified_receipt_id text NOT NULL,
    provider text NOT NULL CHECK (provider = 'sec_edgar'),
    cik text NOT NULL CHECK (cik ~ '^[0-9]{10}$'),
    accession text NOT NULL CHECK (accession ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'),
    dataset text NOT NULL DEFAULT 'companyfacts' CHECK (dataset = 'companyfacts'),
    PRIMARY KEY (fact_version_id, verified_receipt_id),
    CONSTRAINT value_evidence_fact_fk
        FOREIGN KEY (fact_version_id, provider, cik, accession)
        REFERENCES sec_facts.reported_fact_versions
            (fact_version_id, provider, cik, accession),
    CONSTRAINT value_evidence_receipt_fk
        FOREIGN KEY (verified_receipt_id, provider, cik, dataset)
        REFERENCES sec_facts.verified_receipts
            (verified_receipt_id, provider, cik, dataset)
);
CREATE INDEX value_evidence_receipt_idx
    ON sec_facts.value_evidence_links (verified_receipt_id);

CREATE TABLE sec_facts.disclosure_assertions (
    disclosure_assertion_id text PRIMARY KEY
        CHECK (disclosure_assertion_id ~ '^[0-9a-f]{64}$'),
    provider text NOT NULL CHECK (provider = 'sec_edgar'),
    cik text NOT NULL CHECK (cik ~ '^[0-9]{10}$'),
    accession text NOT NULL CHECK (accession ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'),
    public_date_et date NOT NULL,
    public_at_utc timestamptz,
    source_field text NOT NULL CHECK (source_field <> ''),
    CONSTRAINT disclosure_assertion_exact_date_ck CHECK (
        public_at_utc IS NULL
        OR (public_at_utc AT TIME ZONE 'America/New_York')::date = public_date_et
    ),
    CONSTRAINT disclosure_assertion_link_reference_uq
        UNIQUE (disclosure_assertion_id, provider, cik, accession)
);

CREATE UNIQUE INDEX disclosure_assertion_date_identity_uq
    ON sec_facts.disclosure_assertions
        (provider, cik, accession, public_date_et, source_field)
    WHERE public_at_utc IS NULL;
CREATE UNIQUE INDEX disclosure_assertion_instant_identity_uq
    ON sec_facts.disclosure_assertions
        (provider, cik, accession, public_date_et, public_at_utc, source_field)
    WHERE public_at_utc IS NOT NULL;
CREATE INDEX disclosure_assertion_lookup_idx
    ON sec_facts.disclosure_assertions
        (provider, cik, accession, public_date_et, public_at_utc);

CREATE TABLE sec_facts.disclosure_evidence_links (
    disclosure_assertion_id text NOT NULL,
    verified_receipt_id text NOT NULL,
    provider text NOT NULL CHECK (provider = 'sec_edgar'),
    cik text NOT NULL CHECK (cik ~ '^[0-9]{10}$'),
    accession text NOT NULL CHECK (accession ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'),
    dataset text NOT NULL CHECK (dataset IN ('companyfacts', 'submissions')),
    PRIMARY KEY (disclosure_assertion_id, verified_receipt_id),
    CONSTRAINT disclosure_evidence_assertion_fk
        FOREIGN KEY (disclosure_assertion_id, provider, cik, accession)
        REFERENCES sec_facts.disclosure_assertions
            (disclosure_assertion_id, provider, cik, accession),
    CONSTRAINT disclosure_evidence_receipt_fk
        FOREIGN KEY (verified_receipt_id, provider, cik, dataset)
        REFERENCES sec_facts.verified_receipts
            (verified_receipt_id, provider, cik, dataset)
);
CREATE INDEX disclosure_evidence_receipt_idx
    ON sec_facts.disclosure_evidence_links (verified_receipt_id);

CREATE TABLE sec_facts.normalization_attempts (
    normalization_attempt_id text PRIMARY KEY
        CHECK (normalization_attempt_id ~ '^[0-9a-f]{64}$'),
    origin text NOT NULL CHECK (origin IN ('live', 'replay')),
    outcome_key text,
    outcome_version_id text,
    reference_fingerprint text
        CHECK (reference_fingerprint IS NULL OR reference_fingerprint ~ '^[0-9a-f]{64}$'),
    verified_receipt_id text REFERENCES sec_facts.verified_receipts (verified_receipt_id),
    result_code text NOT NULL CHECK (
        result_code IN (
            'completed',
            'rejected',
            'withheld',
            'retryable_failure',
            'exhausted_failure'
        )
    ),
    facts_seen integer NOT NULL DEFAULT 0 CHECK (facts_seen >= 0),
    facts_written integer NOT NULL DEFAULT 0 CHECK (facts_written >= 0),
    facts_withheld integer NOT NULL DEFAULT 0 CHECK (facts_withheld >= 0),
    disclosures_seen integer NOT NULL DEFAULT 0 CHECK (disclosures_seen >= 0),
    recorded_at timestamptz NOT NULL,
    normalizer_revision text NOT NULL CHECK (normalizer_revision <> ''),
    CONSTRAINT normalization_attempt_reference_ck CHECK (
        (outcome_key IS NULL) = (outcome_version_id IS NULL)
        AND
        (
            (outcome_key IS NOT NULL AND outcome_key <> '' AND outcome_version_id <> '')
            OR reference_fingerprint IS NOT NULL
        )
    )
);
CREATE UNIQUE INDEX normalization_attempt_outcome_identity_uq
    ON sec_facts.normalization_attempts (outcome_key, outcome_version_id, normalizer_revision)
    WHERE outcome_key IS NOT NULL;
CREATE UNIQUE INDEX normalization_attempt_reference_identity_uq
    ON sec_facts.normalization_attempts (reference_fingerprint, normalizer_revision)
    WHERE outcome_key IS NULL AND reference_fingerprint IS NOT NULL;
CREATE INDEX normalization_attempt_receipt_idx
    ON sec_facts.normalization_attempts (verified_receipt_id)
    WHERE verified_receipt_id IS NOT NULL;

CREATE FUNCTION sec_facts.reject_history_mutation()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, sec_facts
AS $function$
BEGIN
    RAISE EXCEPTION 'sec_facts history is append-only (% on %.%)',
        TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME
        USING ERRCODE = '55000';
END;
$function$;
REVOKE ALL ON FUNCTION sec_facts.reject_history_mutation() FROM PUBLIC;

DO $block$
DECLARE
    history_table text;
BEGIN
    FOREACH history_table IN ARRAY ARRAY[
        'verified_receipts',
        'reported_fact_versions',
        'value_evidence_links',
        'disclosure_assertions',
        'disclosure_evidence_links',
        'normalization_attempts'
    ]
    LOOP
        EXECUTE format(
            'CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON sec_facts.%I '
            'FOR EACH ROW EXECUTE FUNCTION sec_facts.reject_history_mutation()',
            history_table || '_reject_row_mutation',
            history_table
        );
        EXECUTE format(
            'CREATE TRIGGER %I BEFORE TRUNCATE ON sec_facts.%I '
            'FOR EACH STATEMENT EXECUTE FUNCTION sec_facts.reject_history_mutation()',
            history_table || '_reject_truncate',
            history_table
        );
    END LOOP;
END;
$block$;

REVOKE ALL ON ALL TABLES IN SCHEMA sec_facts FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA sec_facts FROM market_data_worker, research_reader;
GRANT INSERT ON
    sec_facts.verified_receipts,
    sec_facts.reported_fact_versions,
    sec_facts.value_evidence_links,
    sec_facts.disclosure_assertions,
    sec_facts.disclosure_evidence_links,
    sec_facts.normalization_attempts
TO market_data_worker;
GRANT SELECT ON
    sec_facts.verified_receipts,
    sec_facts.reported_fact_versions,
    sec_facts.value_evidence_links,
    sec_facts.disclosure_assertions,
    sec_facts.disclosure_evidence_links
TO research_reader;

RESET ROLE;
