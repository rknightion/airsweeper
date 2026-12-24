-- Search copy of the decoded radio data. Derived from the SQLite stores, so it may be dropped and rebuilt.
-- One row in "event" for everything heard; typed side tables only for what people search, map or plot.
CREATE TABLE protocol (                       -- small lists: names once, numbers in the big tables
  id smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text UNIQUE NOT NULL, family text NOT NULL, title text);
CREATE TABLE decoder (
  id smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL, version text NOT NULL, UNIQUE(name,version));
CREATE TABLE recording (
  id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, uid uuid UNIQUE NOT NULL, path text NOT NULL, radio text, stage text,
  start timestamptz NOT NULL, seconds real, centre_hz bigint, rate int, setup jsonb NOT NULL DEFAULT '{}');
CREATE TABLE batch (                          -- what the import has copied; a recording's rows are replaced as a whole
  recording_id int NOT NULL REFERENCES recording ON DELETE CASCADE, decoder_id smallint NOT NULL REFERENCES decoder,
  source_key text NOT NULL, copied timestamptz NOT NULL DEFAULT now(), rows int NOT NULL, PRIMARY KEY(recording_id,decoder_id));

CREATE TYPE event_kind AS ENUM ('frame','message','call','signal');       -- signal: heard, but no decoder reads it
CREATE TYPE check_state AS ENUM ('passed','failed','none');
CREATE TABLE event (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  t timestamptz NOT NULL, sample_start bigint, freq_hz bigint NOT NULL,
  uid uuid NOT NULL,                          -- what it is on the air, the same key as in SQLite
  recording_id int NOT NULL REFERENCES recording ON DELETE CASCADE,
  seconds real, bandwidth_hz real, snr_db real, level_db real,
  protocol_id smallint REFERENCES protocol, decoder_id smallint NOT NULL REFERENCES decoder,
  kind event_kind NOT NULL, checked check_state NOT NULL, encrypted boolean NOT NULL DEFAULT false,
  frame_type text, fields jsonb,              -- everything without a column of its own; a new format needs no new table
  raw bytea);
CREATE TABLE document (                       -- readable text: messages, and later transcripts of calls
  event_id bigint NOT NULL REFERENCES event ON DELETE CASCADE, part text NOT NULL DEFAULT 'message',
  id bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
  t timestamptz NOT NULL, freq_hz bigint NOT NULL, protocol_id smallint,  -- repeated here so that search can filter in its own index
  text text NOT NULL, text_hash uuid NOT NULL, PRIMARY KEY(event_id,part));
CREATE TABLE embedding (                      -- one per distinct text and model, however often it was heard
  text_hash uuid NOT NULL, model smallint NOT NULL, vec halfvec NOT NULL, PRIMARY KEY(text_hash,model));
CREATE TABLE party (                          -- a pager, ship, aircraft, radio, talk group, meter or station
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, scheme text NOT NULL, value text NOT NULL, first_t timestamptz, last_t timestamptz, UNIQUE(scheme,value));
CREATE TABLE event_party (
  event_id bigint NOT NULL REFERENCES event ON DELETE CASCADE, party_id bigint NOT NULL REFERENCES party,
  role text NOT NULL, t timestamptz NOT NULL, PRIMARY KEY(event_id,party_id,role));
CREATE TABLE call (
  event_id bigint PRIMARY KEY REFERENCES event ON DELETE CASCADE, status text NOT NULL, slot smallint, colour smallint, mp3 text, audio_seconds real);
CREATE TABLE position (
  event_id bigint PRIMARY KEY REFERENCES event ON DELETE CASCADE, party_id bigint REFERENCES party, t timestamptz NOT NULL,
  geog geography(Point,4326) NOT NULL, altitude_m real, speed_kmh real, course_deg real, format text NOT NULL);
CREATE TABLE measurement (                    -- meters, sensors, telemetry: one number per row
  event_id bigint NOT NULL REFERENCES event ON DELETE CASCADE, party_id bigint REFERENCES party, t timestamptz NOT NULL,
  name text NOT NULL, value double precision NOT NULL, unit text, PRIMARY KEY(event_id,name));
CREATE TABLE signal_group (id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, label text UNIQUE NOT NULL, note text);
CREATE TABLE signal_shape (                   -- the measurements a later decoder is written from
  event_id bigint PRIMARY KEY REFERENCES event ON DELETE CASCADE, group_id int REFERENCES signal_group,
  modulation text, symbol_rate real, deviation_hz real, sync text, frame_bits int, repeat_seconds real, detail jsonb);
CREATE TABLE activity_hour (                  -- for dashboards: no scan of the big table
  hour timestamptz NOT NULL, protocol_id smallint NOT NULL DEFAULT 0, freq_mhz smallint NOT NULL, kind event_kind NOT NULL,
  events int NOT NULL, seconds real NOT NULL, PRIMARY KEY(hour,protocol_id,freq_mhz,kind));
