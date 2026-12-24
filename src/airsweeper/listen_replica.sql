-- Extra bookkeeping for the read-only SQLite import and optional enrichment.
ALTER TABLE event ADD COLUMN event_key text NOT NULL;
CREATE TABLE search_version(version integer PRIMARY KEY);
INSERT INTO search_version VALUES (1);
CREATE TABLE embedding_model(id smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text, dimensions integer, UNIQUE(name,dimensions));
CREATE TABLE budget(day date PRIMARY KEY, tokens bigint NOT NULL);
CREATE TABLE import_source(source text, uid uuid, digest text, PRIMARY KEY(source,uid));
CREATE INDEX origin_by_event ON import_source(uid);
CREATE TABLE import_run(source text, run_id bigint, details jsonb, PRIMARY KEY(source,run_id));
