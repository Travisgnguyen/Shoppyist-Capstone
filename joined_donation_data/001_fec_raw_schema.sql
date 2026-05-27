-- Raw FEC bulk tables for the Shoppyist pipeline.
--
-- Run once:
--   psql -d shoppyist -v ON_ERROR_STOP=1 -f sql/postgres/001_fec_raw_schema.sql
--
-- The import helper loads cycle-tagged FEC bulk text files into these tables.
-- Raw columns are stored as text first so bad dates, blanks, and historical
-- formatting quirks do not abort the import. Type casting happens in clean SQL.

CREATE SCHEMA IF NOT EXISTS shoppyist;

CREATE TABLE IF NOT EXISTS shoppyist.fec_itcont_raw (
  cycle integer NOT NULL,
  cmte_id text,
  amndt_ind text,
  rpt_tp text,
  transaction_pgi text,
  image_num text,
  transaction_tp text,
  entity_tp text,
  name text,
  city text,
  state text,
  zip_code text,
  employer text,
  occupation text,
  transaction_dt text,
  transaction_amt text,
  other_id text,
  tran_id text,
  file_num text,
  memo_cd text,
  memo_text text,
  sub_id text
);

CREATE UNLOGGED TABLE IF NOT EXISTS shoppyist.fec_itcont_stage (
  cmte_id text,
  amndt_ind text,
  rpt_tp text,
  transaction_pgi text,
  image_num text,
  transaction_tp text,
  entity_tp text,
  name text,
  city text,
  state text,
  zip_code text,
  employer text,
  occupation text,
  transaction_dt text,
  transaction_amt text,
  other_id text,
  tran_id text,
  file_num text,
  memo_cd text,
  memo_text text,
  sub_id text
);

CREATE TABLE IF NOT EXISTS shoppyist.fec_pas2_raw (
  cycle integer NOT NULL,
  cmte_id text,
  amndt_ind text,
  rpt_tp text,
  transaction_pgi text,
  image_num text,
  transaction_tp text,
  entity_tp text,
  name text,
  city text,
  state text,
  zip_code text,
  employer text,
  occupation text,
  transaction_dt text,
  transaction_amt text,
  other_id text,
  cand_id text,
  tran_id text,
  file_num text,
  memo_cd text,
  memo_text text,
  sub_id text
);

CREATE UNLOGGED TABLE IF NOT EXISTS shoppyist.fec_pas2_stage (
  cmte_id text,
  amndt_ind text,
  rpt_tp text,
  transaction_pgi text,
  image_num text,
  transaction_tp text,
  entity_tp text,
  name text,
  city text,
  state text,
  zip_code text,
  employer text,
  occupation text,
  transaction_dt text,
  transaction_amt text,
  other_id text,
  cand_id text,
  tran_id text,
  file_num text,
  memo_cd text,
  memo_text text,
  sub_id text
);

CREATE TABLE IF NOT EXISTS shoppyist.fec_oth_raw (
  cycle integer NOT NULL,
  cmte_id text,
  amndt_ind text,
  rpt_tp text,
  transaction_pgi text,
  image_num text,
  transaction_tp text,
  entity_tp text,
  name text,
  city text,
  state text,
  zip_code text,
  employer text,
  occupation text,
  transaction_dt text,
  transaction_amt text,
  other_id text,
  tran_id text,
  file_num text,
  memo_cd text,
  memo_text text,
  sub_id text
);

CREATE UNLOGGED TABLE IF NOT EXISTS shoppyist.fec_oth_stage (
  cmte_id text,
  amndt_ind text,
  rpt_tp text,
  transaction_pgi text,
  image_num text,
  transaction_tp text,
  entity_tp text,
  name text,
  city text,
  state text,
  zip_code text,
  employer text,
  occupation text,
  transaction_dt text,
  transaction_amt text,
  other_id text,
  tran_id text,
  file_num text,
  memo_cd text,
  memo_text text,
  sub_id text
);

CREATE TABLE IF NOT EXISTS shoppyist.fec_candidate_raw (
  cycle integer NOT NULL,
  cand_id text,
  cand_name text,
  cand_pty_affiliation text,
  cand_election_yr text,
  cand_office_st text,
  cand_office text,
  cand_office_district text,
  cand_ici text,
  cand_status text,
  cand_pcc text,
  cand_st1 text,
  cand_st2 text,
  cand_city text,
  cand_st text,
  cand_zip text
);

CREATE UNLOGGED TABLE IF NOT EXISTS shoppyist.fec_candidate_stage (
  cand_id text,
  cand_name text,
  cand_pty_affiliation text,
  cand_election_yr text,
  cand_office_st text,
  cand_office text,
  cand_office_district text,
  cand_ici text,
  cand_status text,
  cand_pcc text,
  cand_st1 text,
  cand_st2 text,
  cand_city text,
  cand_st text,
  cand_zip text
);

CREATE TABLE IF NOT EXISTS shoppyist.fec_candidate_committee_linkage_raw (
  cycle integer NOT NULL,
  cand_id text,
  cand_election_yr text,
  fec_election_yr text,
  cmte_id text,
  cmte_tp text,
  cmte_dsgn text,
  linkage_id text
);

CREATE UNLOGGED TABLE IF NOT EXISTS shoppyist.fec_candidate_committee_linkage_stage (
  cand_id text,
  cand_election_yr text,
  fec_election_yr text,
  cmte_id text,
  cmte_tp text,
  cmte_dsgn text,
  linkage_id text
);

CREATE TABLE IF NOT EXISTS shoppyist.fec_committee_raw (
  cycle integer NOT NULL,
  cmte_id text,
  cmte_nm text,
  tres_nm text,
  cmte_st1 text,
  cmte_st2 text,
  cmte_city text,
  cmte_st text,
  cmte_zip text,
  cmte_dsgn text,
  cmte_tp text,
  cmte_pty_affiliation text,
  cmte_filing_freq text,
  org_tp text,
  connected_org_nm text,
  cand_id text
);

CREATE UNLOGGED TABLE IF NOT EXISTS shoppyist.fec_committee_stage (
  cmte_id text,
  cmte_nm text,
  tres_nm text,
  cmte_st1 text,
  cmte_st2 text,
  cmte_city text,
  cmte_st text,
  cmte_zip text,
  cmte_dsgn text,
  cmte_tp text,
  cmte_pty_affiliation text,
  cmte_filing_freq text,
  org_tp text,
  connected_org_nm text,
  cand_id text
);

CREATE INDEX IF NOT EXISTS fec_itcont_raw_cycle_idx ON shoppyist.fec_itcont_raw (cycle);
CREATE INDEX IF NOT EXISTS fec_itcont_raw_filter_idx ON shoppyist.fec_itcont_raw (cycle, entity_tp, transaction_tp, memo_cd);
CREATE INDEX IF NOT EXISTS fec_itcont_raw_cmte_idx ON shoppyist.fec_itcont_raw (cmte_id);
CREATE INDEX IF NOT EXISTS fec_itcont_raw_employer_idx ON shoppyist.fec_itcont_raw (employer);

CREATE INDEX IF NOT EXISTS fec_pas2_raw_cycle_idx ON shoppyist.fec_pas2_raw (cycle);
CREATE INDEX IF NOT EXISTS fec_pas2_raw_cmte_idx ON shoppyist.fec_pas2_raw (cmte_id);
CREATE INDEX IF NOT EXISTS fec_pas2_raw_other_id_idx ON shoppyist.fec_pas2_raw (other_id);
CREATE INDEX IF NOT EXISTS fec_pas2_raw_cand_id_idx ON shoppyist.fec_pas2_raw (cand_id);

CREATE INDEX IF NOT EXISTS fec_oth_raw_cycle_idx ON shoppyist.fec_oth_raw (cycle);
CREATE INDEX IF NOT EXISTS fec_oth_raw_cmte_idx ON shoppyist.fec_oth_raw (cmte_id);
CREATE INDEX IF NOT EXISTS fec_oth_raw_other_id_idx ON shoppyist.fec_oth_raw (other_id);
CREATE INDEX IF NOT EXISTS fec_oth_raw_transaction_tp_idx ON shoppyist.fec_oth_raw (transaction_tp);

CREATE INDEX IF NOT EXISTS fec_candidate_raw_cand_id_idx ON shoppyist.fec_candidate_raw (cand_id);
CREATE INDEX IF NOT EXISTS fec_candidate_raw_cycle_idx ON shoppyist.fec_candidate_raw (cycle);
CREATE INDEX IF NOT EXISTS fec_candidate_raw_pcc_idx ON shoppyist.fec_candidate_raw (cand_pcc);

CREATE INDEX IF NOT EXISTS fec_ccl_raw_cmte_id_idx ON shoppyist.fec_candidate_committee_linkage_raw (cmte_id);
CREATE INDEX IF NOT EXISTS fec_ccl_raw_cand_id_idx ON shoppyist.fec_candidate_committee_linkage_raw (cand_id);
CREATE INDEX IF NOT EXISTS fec_ccl_raw_cycle_idx ON shoppyist.fec_candidate_committee_linkage_raw (cycle);

CREATE INDEX IF NOT EXISTS fec_committee_raw_cmte_id_idx ON shoppyist.fec_committee_raw (cmte_id);
CREATE INDEX IF NOT EXISTS fec_committee_raw_cycle_idx ON shoppyist.fec_committee_raw (cycle);
