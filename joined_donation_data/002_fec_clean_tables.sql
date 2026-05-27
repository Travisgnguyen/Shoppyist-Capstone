-- Clean, typed tables derived from the raw FEC bulk imports.
--
-- Run after imports:
--   psql -d shoppyist -v ON_ERROR_STOP=1 -f sql/postgres/002_fec_clean_tables.sql
--
-- This mirrors the current Python contribution filters:
--   ENTITY_TP = 'IND'
--   TRANSACTION_TP IN ('15', '15E', '15J')
--   MEMO_CD != 'X'
--   amount >= 200

CREATE SCHEMA IF NOT EXISTS shoppyist;

DROP TABLE IF EXISTS shoppyist.fec_individual_contributions_clean;
CREATE TABLE shoppyist.fec_individual_contributions_clean AS
SELECT
  upper(nullif(trim(cmte_id), '')) AS recipient_cmte_id,
  nullif(trim(name), '') AS donor,
  nullif(trim(employer), '') AS employer,
  lower(
    regexp_replace(
      regexp_replace(coalesce(trim(employer), ''), '[^[:alnum:] ]', ' ', 'g'),
      '\s+', ' ', 'g'
    )
  ) AS normalized_employer,
  nullif(trim(occupation), '') AS occupation,
  transaction_amt::numeric AS amount,
  upper(nullif(trim(transaction_tp), '')) AS transaction_tp,
  upper(nullif(trim(entity_tp), '')) AS entity_tp,
  upper(nullif(trim(memo_cd), '')) AS memo_cd,
  upper(nullif(trim(other_id), '')) AS other_id,
  nullif(trim(tran_id), '') AS tran_id,
  CASE
    WHEN transaction_dt ~ '^[0-9]{8}$'
      THEN to_date(transaction_dt, 'MMDDYYYY')
    ELSE NULL
  END AS date,
  cycle
FROM shoppyist.fec_itcont_raw
WHERE upper(coalesce(entity_tp, '')) = 'IND'
  AND upper(coalesce(transaction_tp, '')) IN ('15', '15E', '15J')
  AND upper(coalesce(memo_cd, '')) <> 'X'
  AND transaction_amt ~ '^-?[0-9]+(\.[0-9]+)?$'
  AND transaction_amt::numeric >= 200;

CREATE INDEX fec_indiv_clean_cycle_idx ON shoppyist.fec_individual_contributions_clean (cycle);
CREATE INDEX fec_indiv_clean_cmte_idx ON shoppyist.fec_individual_contributions_clean (recipient_cmte_id);
CREATE INDEX fec_indiv_clean_employer_idx ON shoppyist.fec_individual_contributions_clean (normalized_employer);
CREATE INDEX fec_indiv_clean_date_idx ON shoppyist.fec_individual_contributions_clean (date);

DROP TABLE IF EXISTS shoppyist.fec_refunds_clean;
CREATE TABLE shoppyist.fec_refunds_clean AS
SELECT
  upper(nullif(trim(cmte_id), '')) AS recipient_cmte_id,
  nullif(trim(name), '') AS donor,
  nullif(trim(employer), '') AS employer,
  transaction_amt::numeric AS amount,
  upper(nullif(trim(transaction_tp), '')) AS transaction_tp,
  nullif(trim(tran_id), '') AS tran_id,
  CASE
    WHEN transaction_dt ~ '^[0-9]{8}$'
      THEN to_date(transaction_dt, 'MMDDYYYY')
    ELSE NULL
  END AS date,
  cycle
FROM shoppyist.fec_itcont_raw
WHERE transaction_amt ~ '^-?[0-9]+(\.[0-9]+)?$'
  AND (
    upper(coalesce(transaction_tp, '')) IN ('22Y', '24A')
    OR transaction_amt::numeric < 0
  );

CREATE INDEX fec_refunds_clean_cycle_idx ON shoppyist.fec_refunds_clean (cycle);
CREATE INDEX fec_refunds_clean_cmte_idx ON shoppyist.fec_refunds_clean (recipient_cmte_id);

DROP TABLE IF EXISTS shoppyist.fec_pas2_clean;
CREATE TABLE shoppyist.fec_pas2_clean AS
SELECT
  upper(nullif(trim(cmte_id), '')) AS source_committee_id,
  nullif(trim(name), '') AS recipient_name,
  upper(nullif(trim(other_id), '')) AS recipient_committee_id,
  upper(nullif(trim(cand_id), '')) AS candidate_id,
  transaction_amt::numeric AS amount,
  upper(nullif(trim(transaction_tp), '')) AS transaction_tp,
  upper(nullif(trim(entity_tp), '')) AS entity_tp,
  upper(nullif(trim(memo_cd), '')) AS memo_cd,
  nullif(trim(memo_text), '') AS memo_text,
  nullif(trim(tran_id), '') AS transaction_id,
  nullif(trim(sub_id), '') AS sub_id,
  CASE
    WHEN transaction_dt ~ '^[0-9]{8}$'
      THEN to_date(transaction_dt, 'MMDDYYYY')
    ELSE NULL
  END AS date,
  cycle
FROM shoppyist.fec_pas2_raw
WHERE transaction_amt ~ '^-?[0-9]+(\.[0-9]+)?$';

CREATE INDEX fec_pas2_clean_cycle_idx ON shoppyist.fec_pas2_clean (cycle);
CREATE INDEX fec_pas2_clean_source_idx ON shoppyist.fec_pas2_clean (source_committee_id);
CREATE INDEX fec_pas2_clean_recipient_idx ON shoppyist.fec_pas2_clean (recipient_committee_id);
CREATE INDEX fec_pas2_clean_candidate_idx ON shoppyist.fec_pas2_clean (candidate_id);

DROP TABLE IF EXISTS shoppyist.fec_oth_clean;
CREATE TABLE shoppyist.fec_oth_clean AS
SELECT
  upper(nullif(trim(cmte_id), '')) AS source_committee_id,
  nullif(trim(name), '') AS recipient_name,
  upper(nullif(trim(other_id), '')) AS recipient_committee_id,
  transaction_amt::numeric AS amount,
  upper(nullif(trim(transaction_tp), '')) AS transaction_tp,
  upper(nullif(trim(entity_tp), '')) AS entity_tp,
  upper(nullif(trim(memo_cd), '')) AS memo_cd,
  nullif(trim(memo_text), '') AS memo_text,
  nullif(trim(tran_id), '') AS transaction_id,
  nullif(trim(sub_id), '') AS sub_id,
  CASE
    WHEN transaction_dt ~ '^[0-9]{8}$'
      THEN to_date(transaction_dt, 'MMDDYYYY')
    ELSE NULL
  END AS date,
  cycle
FROM shoppyist.fec_oth_raw
WHERE transaction_amt ~ '^-?[0-9]+(\.[0-9]+)?$';

CREATE INDEX fec_oth_clean_cycle_idx ON shoppyist.fec_oth_clean (cycle);
CREATE INDEX fec_oth_clean_source_idx ON shoppyist.fec_oth_clean (source_committee_id);
CREATE INDEX fec_oth_clean_recipient_idx ON shoppyist.fec_oth_clean (recipient_committee_id);
CREATE INDEX fec_oth_clean_transaction_tp_idx ON shoppyist.fec_oth_clean (transaction_tp);

DROP TABLE IF EXISTS shoppyist.fec_candidates_clean;
CREATE TABLE shoppyist.fec_candidates_clean AS
SELECT DISTINCT ON (cand_id)
  upper(nullif(trim(cand_id), '')) AS cand_id,
  nullif(trim(cand_name), '') AS cand_name,
  upper(nullif(trim(cand_pty_affiliation), '')) AS cand_party,
  CASE
    WHEN trim(cand_election_yr) ~ '^[0-9]+$'
      THEN trim(cand_election_yr)::integer
    ELSE NULL
  END AS cand_election_year,
  upper(nullif(trim(cand_office_st), '')) AS cand_office_state,
  upper(nullif(trim(cand_office), '')) AS cand_office,
  nullif(trim(cand_office_district), '') AS cand_office_district,
  upper(nullif(trim(cand_ici), '')) AS cand_ici,
  upper(nullif(trim(cand_status), '')) AS cand_status,
  upper(nullif(trim(cand_pcc), '')) AS cand_pcc,
  cycle AS source_cycle
FROM shoppyist.fec_candidate_raw
WHERE nullif(trim(cand_id), '') IS NOT NULL
ORDER BY cand_id, cycle DESC;

CREATE INDEX fec_candidates_clean_cand_id_idx ON shoppyist.fec_candidates_clean (cand_id);
CREATE INDEX fec_candidates_clean_pcc_idx ON shoppyist.fec_candidates_clean (cand_pcc);

DROP TABLE IF EXISTS shoppyist.fec_candidate_committee_linkages_clean;
CREATE TABLE shoppyist.fec_candidate_committee_linkages_clean AS
SELECT DISTINCT
  upper(nullif(trim(cand_id), '')) AS cand_id,
  CASE
    WHEN trim(cand_election_yr) ~ '^[0-9]+$'
      THEN trim(cand_election_yr)::integer
    ELSE NULL
  END AS cand_election_year,
  CASE
    WHEN trim(fec_election_yr) ~ '^[0-9]+$'
      THEN trim(fec_election_yr)::integer
    ELSE NULL
  END AS fec_election_year,
  upper(nullif(trim(cmte_id), '')) AS committee_id,
  upper(nullif(trim(cmte_tp), '')) AS committee_type,
  upper(nullif(trim(cmte_dsgn), '')) AS committee_designation,
  nullif(trim(linkage_id), '') AS linkage_id,
  cycle AS source_cycle
FROM shoppyist.fec_candidate_committee_linkage_raw
WHERE nullif(trim(cand_id), '') IS NOT NULL
  AND nullif(trim(cmte_id), '') IS NOT NULL;

CREATE INDEX fec_ccl_clean_cmte_idx ON shoppyist.fec_candidate_committee_linkages_clean (committee_id);
CREATE INDEX fec_ccl_clean_cand_idx ON shoppyist.fec_candidate_committee_linkages_clean (cand_id);

DROP TABLE IF EXISTS shoppyist.fec_committees_clean;
CREATE TABLE shoppyist.fec_committees_clean AS
SELECT DISTINCT ON (cmte_id)
  upper(nullif(trim(cmte_id), '')) AS committee_id,
  nullif(trim(cmte_nm), '') AS committee_name,
  upper(nullif(trim(cmte_dsgn), '')) AS committee_designation,
  upper(nullif(trim(cmte_tp), '')) AS committee_type,
  upper(nullif(trim(cmte_pty_affiliation), '')) AS committee_party,
  upper(nullif(trim(org_tp), '')) AS organization_type,
  nullif(trim(connected_org_nm), '') AS connected_org_name,
  upper(nullif(trim(cand_id), '')) AS cand_id,
  cycle AS source_cycle
FROM shoppyist.fec_committee_raw
WHERE nullif(trim(cmte_id), '') IS NOT NULL
ORDER BY cmte_id, cycle DESC;

CREATE INDEX fec_committees_clean_committee_idx ON shoppyist.fec_committees_clean (committee_id);
CREATE INDEX fec_committees_clean_candidate_idx ON shoppyist.fec_committees_clean (cand_id);

ANALYZE shoppyist.fec_individual_contributions_clean;
ANALYZE shoppyist.fec_refunds_clean;
ANALYZE shoppyist.fec_pas2_clean;
ANALYZE shoppyist.fec_oth_clean;
ANALYZE shoppyist.fec_candidates_clean;
ANALYZE shoppyist.fec_candidate_committee_linkages_clean;
ANALYZE shoppyist.fec_committees_clean;
