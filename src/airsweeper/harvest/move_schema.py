"""Additional PostgreSQL state for a shared harvest release change.

The queue remains the lease authority. A selection records the frozen base and
work to issue, not a publication. Only the replica transaction changes winners.
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS radio.harvest_move(
 plan text PRIMARY KEY, previous text NOT NULL CHECK(previous<>plan),
 evidence jsonb NOT NULL, phase text NOT NULL DEFAULT 'staged'
 CHECK(phase IN ('staged','accepting','accepted','reverting','reverted')));
CREATE UNIQUE INDEX IF NOT EXISTS harvest_one_move ON radio.harvest_move((true))
 WHERE phase<>'reverted';
CREATE TABLE IF NOT EXISTS radio.harvest_selection(
 plan text REFERENCES radio.harvest_move, ordinal int,
 prior_digest text, prior_artifact bigint, prior_legacy bigint,
 prior_loaded boolean NOT NULL, decision jsonb NOT NULL,
 PRIMARY KEY(plan,ordinal),
 FOREIGN KEY(plan,ordinal) REFERENCES radio.harvest_job,
 CHECK(num_nonnulls(prior_artifact,prior_legacy) = (prior_digest IS NOT NULL)::int));
CREATE TABLE IF NOT EXISTS radio.harvest_winner(
 plan text, ordinal int, reader text, source_plan text NOT NULL,
 artifact bigint, legacy_id bigint, digest text NOT NULL,
 PRIMARY KEY(plan,ordinal,reader),
 FOREIGN KEY(plan,ordinal) REFERENCES radio.harvest_selection,
 FOREIGN KEY(source_plan,ordinal) REFERENCES radio.harvest_job,
 CHECK(num_nonnulls(artifact,legacy_id)=1));
"""
