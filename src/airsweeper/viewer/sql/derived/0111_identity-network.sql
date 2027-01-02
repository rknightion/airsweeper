-- Identities are scoped by network. Existing unscoped rows keep the empty network.
-- Radio migration 0107 backfills scoped networks on radio.party and event_party;
-- the readers that copy parties into hourly and search rows are rebuilt here.
ALTER TABLE viewer_derived.identity ADD COLUMN network text NOT NULL DEFAULT '';
ALTER TABLE viewer_derived.identity DROP CONSTRAINT identity_scheme_value_key;
ALTER TABLE viewer_derived.identity ADD UNIQUE (scheme, network, value);
UPDATE viewer_derived.loaded SET stamp=NULL, failed=NULL, retry=NULL
WHERE step IN ('parties','search','trunked','trunked-totals-v2','devices-v4','viewer-days');
DELETE FROM viewer_derived.refreshed WHERE step IN ('parties','search','trunked','trunked-totals-v2','devices-v4','viewer-days');
