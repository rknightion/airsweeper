-- Radio events keep absolute source samples even across a recording gap.
BEGIN IMMEDIATE;
ALTER TABLE messages ADD COLUMN sample_offset INTEGER GENERATED ALWAYS AS (json_extract(fields,'$.sample_offset')) VIRTUAL;
ALTER TABLE calls ADD COLUMN sample_offset INTEGER GENERATED ALWAYS AS (json_extract(fields,'$.sample_offset')) VIRTUAL;
ALTER TABLE calls ADD COLUMN decoder TEXT GENERATED ALWAYS AS (coalesce(json_extract(fields,'$.decoder'),protocol)) VIRTUAL;
CREATE INDEX message_interval ON messages(recording,frequency_hz,decoder,sample_offset);
CREATE INDEX call_interval ON calls(recording,frequency_hz,decoder,sample_offset);
CREATE TRIGGER remove_text AFTER DELETE ON messages WHEN old.text IS NOT NULL BEGIN
  INSERT INTO search(search,rowid,text) VALUES('delete',old.id,old.text);
END;
CREATE TRIGGER update_text AFTER UPDATE OF text ON messages WHEN old.text IS NOT new.text BEGIN
  INSERT INTO search(search,rowid,text) SELECT 'delete',old.id,old.text WHERE old.text IS NOT NULL;
  INSERT INTO search(rowid,text) SELECT new.id,new.text WHERE new.text IS NOT NULL;
END;
CREATE TABLE observations (
  id INTEGER PRIMARY KEY, event_key TEXT UNIQUE NOT NULL, run INTEGER NOT NULL REFERENCES runs,
  recording INTEGER NOT NULL REFERENCES recordings, sample_offset INTEGER NOT NULL CHECK(sample_offset>=0),
  utc TEXT NOT NULL, frequency_hz INTEGER NOT NULL, protocol TEXT NOT NULL, width_hz REAL,
  duration_s REAL, level_db REAL, modulation TEXT, symbol_rate REAL, deviation_hz REAL, sync TEXT,
  layout TEXT, group_id TEXT, fields TEXT NOT NULL
);
CREATE INDEX observation_interval ON observations(recording,frequency_hz,sample_offset);
CREATE INDEX observation_group ON observations(group_id,utc);
CREATE INDEX observation_time ON observations(utc);
CREATE TABLE decoder_passes (
  recording INTEGER NOT NULL REFERENCES recordings, frequency_hz INTEGER NOT NULL, decoder TEXT NOT NULL,
  first INTEGER NOT NULL, stop INTEGER NOT NULL, generation INTEGER NOT NULL,
  PRIMARY KEY(recording,frequency_hz,decoder,first,stop)
);
PRAGMA user_version=2;
COMMIT;
