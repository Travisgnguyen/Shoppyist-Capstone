-- Build Postgres-backed scoring input tables with the same shape as the
-- current CSV pipeline artifacts.
--
-- Prerequisite:
--   python3 scripts/load_postgres_scoring_refs.py

CREATE SCHEMA IF NOT EXISTS shoppyist;

DROP TABLE IF EXISTS shoppyist.candidate_committee_map_pg;
CREATE TABLE shoppyist.candidate_committee_map_pg AS
SELECT DISTINCT
  cand_id,
  committee_id AS recipient_cmte_id,
  committee_type,
  committee_designation,
  cand_election_year AS link_cand_election_year,
  'candidate_committee_linkage'::text AS candidate_link_source,
  0 AS link_priority
FROM shoppyist.fec_candidate_committee_linkages_clean
WHERE cand_id IS NOT NULL
  AND committee_id IS NOT NULL

UNION ALL

SELECT DISTINCT
  cand_id,
  cand_pcc AS recipient_cmte_id,
  NULL::text AS committee_type,
  NULL::text AS committee_designation,
  cand_election_year AS link_cand_election_year,
  'candidate_master_pcc'::text AS candidate_link_source,
  1 AS link_priority
FROM shoppyist.fec_candidates_clean
WHERE cand_id IS NOT NULL
  AND cand_pcc IS NOT NULL;

CREATE INDEX candidate_committee_map_pg_cmte_idx
  ON shoppyist.candidate_committee_map_pg (recipient_cmte_id);
CREATE INDEX candidate_committee_map_pg_cand_idx
  ON shoppyist.candidate_committee_map_pg (cand_id);
ANALYZE shoppyist.candidate_committee_map_pg;

DROP TABLE IF EXISTS shoppyist.scoring_contributions_pg;
CREATE TABLE shoppyist.scoring_contributions_pg AS
SELECT
  source_row_id::text AS source_row_id,
  donor,
  employer,
  normalized_employer,
  matched_company,
  company_match_method,
  company_match_score,
  occupation,
  amount,
  recipient_cmte_id,
  date,
  cycle,
  is_csuite
FROM shoppyist.fec_contributions_pipeline_pg

UNION ALL

SELECT
  ('fec_clean_' || row_number() OVER (
    ORDER BY c.cycle, c.recipient_cmte_id, c.date, c.donor, c.employer, c.amount
  )) AS source_row_id,
  c.donor,
  c.employer,
  c.normalized_employer,
  m.matched_company,
  m.company_match_method,
  m.company_match_score,
  c.occupation,
  c.amount,
  c.recipient_cmte_id,
  c.date,
  c.cycle,
  (
    c.occupation ~* '\m(chief[[:space:]]+[[:alnum:]_]+[[:space:]]+officer|c[efot]o|cio|cmo|cso|cco|cpo|cro|president|chairman|chairwoman|chairperson|managing[[:space:]]+director|managing[[:space:]]+partner|general[[:space:]]+partner|founder|co-founder|cofounder|owner|proprietor|principal|executive[[:space:]]+director|executive[[:space:]]+vice[[:space:]]+president|partner)\M'
  ) AS is_csuite
FROM shoppyist.fec_individual_contributions_clean c
JOIN shoppyist.company_employer_matches_pg m
  ON m.normalized_employer = c.normalized_employer
WHERE NOT EXISTS (
  SELECT 1
  FROM shoppyist.fec_contributions_pipeline_pg existing
  WHERE existing.cycle = c.cycle
);

CREATE INDEX scoring_contributions_pg_cycle_idx
  ON shoppyist.scoring_contributions_pg (cycle);
CREATE INDEX scoring_contributions_pg_cmte_idx
  ON shoppyist.scoring_contributions_pg (recipient_cmte_id);
CREATE INDEX scoring_contributions_pg_company_idx
  ON shoppyist.scoring_contributions_pg (matched_company);
ANALYZE shoppyist.scoring_contributions_pg;

DROP TABLE IF EXISTS shoppyist.joined_donation_inputs_pg;
CREATE TABLE shoppyist.joined_donation_inputs_pg AS
WITH ranked AS (
  SELECT
    c.source_row_id,
    c.donor,
    c.employer,
    c.normalized_employer,
    c.matched_company,
    c.company_match_method,
    c.company_match_score,
    c.occupation,
    c.amount,
    c.recipient_cmte_id,
    c.date,
    c.cycle,
    c.is_csuite,
    'individual'::text AS contribution_source,
    m.cand_id,
    m.committee_type,
    m.committee_designation,
    m.link_cand_election_year,
    m.candidate_link_source,
    row_number() OVER (
      PARTITION BY c.source_row_id
      ORDER BY
        CASE WHEN m.cand_id IS NULL THEN 1 ELSE 0 END,
        CASE WHEN m.link_cand_election_year = c.cycle THEN 0 ELSE 1 END,
        abs(m.link_cand_election_year - c.cycle) NULLS LAST,
        m.link_priority NULLS LAST
    ) AS rn
  FROM shoppyist.scoring_contributions_pg c
  LEFT JOIN shoppyist.candidate_committee_map_pg m
    ON m.recipient_cmte_id = c.recipient_cmte_id
)
SELECT
  r.donor,
  r.employer,
  r.normalized_employer,
  r.matched_company,
  r.company_match_method,
  r.company_match_score,
  r.occupation,
  r.amount,
  r.recipient_cmte_id,
  r.date,
  r.cycle,
  r.is_csuite,
  r.contribution_source,
  r.cand_id,
  r.committee_type,
  r.committee_designation,
  r.link_cand_election_year,
  r.candidate_link_source,
  cand.cand_name,
  cand.cand_office,
  cand.cand_party,
  cand.cand_pcc,
  cand.cand_election_year,
  cand.cand_office_state,
  cand.cand_office_district,
  cand.cand_ici,
  cand.cand_status,
  cmte.committee_name,
  cmte.committee_designation AS recipient_committee_designation,
  cmte.committee_type AS recipient_committee_type,
  cmte.committee_party AS recipient_committee_party,
  cmte.organization_type,
  cmte.connected_org_name,
  scores.abortion,
  scores.environment,
  scores.gun_control,
  scores.labor,
  scores.palestine,
  scores.imputed
FROM ranked r
LEFT JOIN shoppyist.fec_candidates_clean cand
  ON cand.cand_id = r.cand_id
LEFT JOIN shoppyist.fec_committees_clean cmte
  ON cmte.committee_id = r.recipient_cmte_id
LEFT JOIN shoppyist.candidate_issue_scores scores
  ON scores.cand_id = r.cand_id
WHERE r.rn = 1;

CREATE INDEX joined_donation_inputs_pg_cycle_idx
  ON shoppyist.joined_donation_inputs_pg (cycle);
CREATE INDEX joined_donation_inputs_pg_company_idx
  ON shoppyist.joined_donation_inputs_pg (matched_company);
CREATE INDEX joined_donation_inputs_pg_cand_idx
  ON shoppyist.joined_donation_inputs_pg (cand_id);
ANALYZE shoppyist.joined_donation_inputs_pg;

DROP TABLE IF EXISTS shoppyist.joined_pac_inputs_pg;
CREATE TABLE shoppyist.joined_pac_inputs_pg AS
WITH pac_base AS (
  SELECT
    row_number() OVER (
      ORDER BY p.cycle, p.source_committee_id, p.transaction_id, p.sub_id
    ) AS source_row_id,
    lookup.matched_company,
    p.source_committee_id AS committee_id,
    p.source_committee_id,
    p.recipient_name,
    p.recipient_committee_id AS recipient_cmte_id,
    p.recipient_committee_id,
    p.candidate_id,
    NULL::text AS candidate_name,
    p.amount,
    p.date,
    p.cycle,
    p.transaction_tp,
    p.entity_tp,
    p.transaction_tp AS disbursement_description,
    p.memo_cd AS memo_code,
    p.memo_text,
    p.transaction_id,
    p.sub_id,
    'pac'::text AS contribution_source
  FROM shoppyist.fec_pas2_clean p
  JOIN shoppyist.company_pac_committees_pg lookup
    ON lookup.committee_id = p.source_committee_id
  WHERE lookup.matched_company IS NOT NULL
    AND p.amount IS NOT NULL
    AND p.amount > 0
    AND p.cycle IN (2010, 2012, 2014, 2016, 2018, 2020, 2022, 2024)
    AND (
      p.recipient_committee_id IS NOT NULL
      OR p.candidate_id IS NOT NULL
    )
),
ranked AS (
  SELECT
    p.*,
    COALESCE(m.cand_id, p.candidate_id) AS cand_id,
    m.committee_type,
    m.committee_designation,
    m.link_cand_election_year,
    m.candidate_link_source,
    row_number() OVER (
      PARTITION BY p.source_row_id
      ORDER BY
        CASE WHEN COALESCE(m.cand_id, p.candidate_id) IS NULL THEN 1 ELSE 0 END,
        CASE WHEN m.link_cand_election_year = p.cycle THEN 0 ELSE 1 END,
        abs(m.link_cand_election_year - p.cycle) NULLS LAST,
        m.link_priority NULLS LAST
    ) AS rn
  FROM pac_base p
  LEFT JOIN shoppyist.candidate_committee_map_pg m
    ON m.recipient_cmte_id = p.recipient_cmte_id
)
SELECT
  r.matched_company,
  r.committee_id,
  r.source_committee_id,
  r.recipient_name,
  r.recipient_cmte_id,
  r.recipient_committee_id,
  r.candidate_id,
  r.candidate_name,
  r.amount,
  r.date,
  r.cycle,
  r.transaction_tp,
  r.entity_tp,
  r.disbursement_description,
  r.memo_code,
  r.memo_text,
  r.transaction_id,
  r.sub_id,
  r.contribution_source,
  r.cand_id,
  r.committee_type,
  r.committee_designation,
  r.link_cand_election_year,
  r.candidate_link_source,
  cand.cand_name,
  cand.cand_office,
  cand.cand_party,
  cand.cand_pcc,
  cand.cand_election_year,
  cand.cand_office_state,
  cand.cand_office_district,
  cand.cand_ici,
  cand.cand_status,
  cmte.committee_name,
  cmte.committee_designation AS recipient_committee_designation,
  cmte.committee_type AS recipient_committee_type,
  cmte.committee_party AS recipient_committee_party,
  cmte.organization_type,
  cmte.connected_org_name,
  scores.abortion,
  scores.environment,
  scores.gun_control,
  scores.labor,
  scores.palestine,
  scores.imputed
FROM ranked r
LEFT JOIN shoppyist.fec_candidates_clean cand
  ON cand.cand_id = r.cand_id
LEFT JOIN shoppyist.fec_committees_clean cmte
  ON cmte.committee_id = r.recipient_cmte_id
LEFT JOIN shoppyist.candidate_issue_scores scores
  ON scores.cand_id = r.cand_id
WHERE r.rn = 1
  AND r.cand_id IS NOT NULL;

CREATE INDEX joined_pac_inputs_pg_cycle_idx
  ON shoppyist.joined_pac_inputs_pg (cycle);
CREATE INDEX joined_pac_inputs_pg_company_idx
  ON shoppyist.joined_pac_inputs_pg (matched_company);
CREATE INDEX joined_pac_inputs_pg_cand_idx
  ON shoppyist.joined_pac_inputs_pg (cand_id);
ANALYZE shoppyist.joined_pac_inputs_pg;

DROP TABLE IF EXISTS shoppyist.joined_pac_party_committee_inputs_pg;
CREATE TABLE shoppyist.joined_pac_party_committee_inputs_pg AS
WITH national_party_committee_fallbacks AS (
  SELECT *
  FROM (VALUES
    ('C00010603'::text, 'DEM'::text, 'DNC'::text),
    ('C00000935'::text, 'DEM'::text, 'DCCC'::text),
    ('C00042366'::text, 'DEM'::text, 'DSCC'::text),
    ('C00003418'::text, 'REP'::text, 'RNC'::text),
    ('C00075820'::text, 'REP'::text, 'NRCC'::text),
    ('C00027466'::text, 'REP'::text, 'NRSC'::text)
  ) AS fallback(committee_id, party, committee_name)
),
classified AS (
  SELECT
    row_number() OVER (
      ORDER BY o.cycle, o.source_committee_id, o.transaction_id, o.sub_id
    ) AS source_row_id,
    lookup.matched_company,
    o.source_committee_id AS committee_id,
    o.source_committee_id,
    o.recipient_name,
    o.recipient_committee_id AS recipient_cmte_id,
    o.recipient_committee_id,
    o.amount,
    o.date,
    o.cycle,
    o.transaction_tp,
    o.entity_tp,
    o.transaction_tp AS disbursement_description,
    o.memo_cd AS memo_code,
    o.memo_text,
    o.transaction_id,
    o.sub_id,
    'pac_party_committee'::text AS contribution_source,
    CASE
      WHEN cmte.committee_type = 'Y'
        AND cmte.committee_party IN ('DEM', 'REP')
        THEN cmte.committee_party
      ELSE fallback.party
    END AS recipient_party,
    CASE
      WHEN cmte.committee_type = 'Y'
        AND cmte.committee_party IN ('DEM', 'REP')
        THEN 'committee_master_party_type'::text
      WHEN fallback.party IS NOT NULL
        THEN 'national_party_committee_fallback'::text
      ELSE NULL::text
    END AS recipient_party_source,
    cmte.committee_type AS recipient_committee_type,
    COALESCE(cmte.committee_name, o.recipient_name, fallback.committee_name) AS recipient_committee_name,
    cmte.committee_party AS recipient_committee_party,
    cmte.committee_designation AS recipient_committee_designation,
    cmte.organization_type,
    cmte.connected_org_name
  FROM shoppyist.fec_oth_clean o
  JOIN shoppyist.company_pac_committees_pg lookup
    ON lookup.committee_id = o.source_committee_id
  LEFT JOIN shoppyist.fec_committees_clean cmte
    ON cmte.committee_id = o.recipient_committee_id
  LEFT JOIN national_party_committee_fallbacks fallback
    ON fallback.committee_id = o.recipient_committee_id
  WHERE lookup.matched_company IS NOT NULL
    AND o.amount IS NOT NULL
    AND o.amount > 0
    AND o.recipient_committee_id IS NOT NULL
    AND o.cycle IN (2010, 2012, 2014, 2016, 2018, 2020, 2022, 2024)
)
SELECT
  source_row_id,
  matched_company,
  committee_id,
  source_committee_id,
  recipient_name,
  recipient_cmte_id,
  recipient_committee_id,
  amount,
  date,
  cycle,
  transaction_tp,
  entity_tp,
  disbursement_description,
  memo_code,
  memo_text,
  transaction_id,
  sub_id,
  contribution_source,
  recipient_party,
  recipient_party_source,
  recipient_committee_type,
  recipient_committee_name,
  recipient_committee_party,
  recipient_committee_designation,
  organization_type,
  connected_org_name
FROM classified
WHERE recipient_party IN ('DEM', 'REP');

CREATE INDEX joined_pac_party_committee_inputs_pg_cycle_idx
  ON shoppyist.joined_pac_party_committee_inputs_pg (cycle);
CREATE INDEX joined_pac_party_committee_inputs_pg_company_idx
  ON shoppyist.joined_pac_party_committee_inputs_pg (matched_company);
CREATE INDEX joined_pac_party_committee_inputs_pg_source_idx
  ON shoppyist.joined_pac_party_committee_inputs_pg (source_committee_id);
CREATE INDEX joined_pac_party_committee_inputs_pg_recipient_idx
  ON shoppyist.joined_pac_party_committee_inputs_pg (recipient_committee_id);
CREATE INDEX joined_pac_party_committee_inputs_pg_party_idx
  ON shoppyist.joined_pac_party_committee_inputs_pg (recipient_party);
ANALYZE shoppyist.joined_pac_party_committee_inputs_pg;
