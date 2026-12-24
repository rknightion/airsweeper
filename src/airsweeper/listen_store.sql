-- Version one. Private offline output, deliberately separate from the web catalogue.
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, program TEXT NOT NULL, version TEXT NOT NULL, settings TEXT NOT NULL,
  started TEXT DEFAULT CURRENT_TIMESTAMP, ended TEXT, result TEXT NOT NULL DEFAULT 'running'
);
CREATE TABLE IF NOT EXISTS recordings (
  id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, radio TEXT, centre_hz INTEGER, rate INTEGER,
  start TEXT, seconds REAL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, event_key TEXT UNIQUE NOT NULL, run INTEGER NOT NULL REFERENCES runs,
  recording INTEGER NOT NULL REFERENCES recordings, utc TEXT NOT NULL, frequency_hz INTEGER NOT NULL,
  protocol TEXT NOT NULL, variant TEXT, frame_type TEXT, check_kind TEXT, passed INTEGER,
  snr REAL, encrypted INTEGER NOT NULL, text TEXT, fields TEXT NOT NULL,
  raw BLOB, decoder TEXT NOT NULL, version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
  id INTEGER PRIMARY KEY, event_key TEXT UNIQUE NOT NULL, run INTEGER NOT NULL REFERENCES runs,
  recording INTEGER NOT NULL REFERENCES recordings, utc TEXT NOT NULL, frequency_hz INTEGER NOT NULL,
  protocol TEXT NOT NULL, status TEXT, slot INTEGER, seconds REAL, source TEXT, destination TEXT,
  encrypted INTEGER NOT NULL, mp3 TEXT, fields TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
  message INTEGER PRIMARY KEY REFERENCES messages ON DELETE CASCADE, call INTEGER REFERENCES calls,
  latitude REAL NOT NULL CHECK(latitude BETWEEN -90 AND 90),
  longitude REAL NOT NULL CHECK(longitude BETWEEN -180 AND 180),
  altitude REAL, speed REAL, course REAL, format TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS checked_position BEFORE INSERT ON positions
WHEN NOT EXISTS (SELECT 1 FROM messages WHERE id=new.message AND passed=1 AND encrypted=0 AND check_kind<>'')
BEGIN SELECT RAISE(ABORT,'position needs a checked clear message'); END;
CREATE INDEX IF NOT EXISTS message_time ON messages(utc);
CREATE INDEX IF NOT EXISTS message_protocol ON messages(protocol,utc);
CREATE INDEX IF NOT EXISTS message_frequency ON messages(frequency_hz,utc);
CREATE INDEX IF NOT EXISTS call_time ON calls(utc);
CREATE INDEX IF NOT EXISTS call_protocol ON calls(protocol,utc);
CREATE INDEX IF NOT EXISTS call_frequency ON calls(frequency_hz,utc);
CREATE VIEW IF NOT EXISTS latest_messages AS SELECT * FROM messages ORDER BY utc DESC;
CREATE VIEW IF NOT EXISTS by_type AS SELECT protocol,count(*) AS total FROM messages GROUP BY protocol;
CREATE VIEW IF NOT EXISTS by_frequency AS SELECT frequency_hz,count(*) AS total FROM messages GROUP BY frequency_hz;
CREATE VIEW IF NOT EXISTS calls_with_positions AS SELECT c.*,p.latitude,p.longitude,p.format
 FROM calls c JOIN positions p ON c.id=p.call;
CREATE INDEX IF NOT EXISTS call_link ON calls(recording,frequency_hz,utc);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(text, content='messages', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS index_text AFTER INSERT ON messages WHEN new.text IS NOT NULL BEGIN
 INSERT INTO search(rowid,text) VALUES(new.id,new.text);
END;
CREATE TABLE IF NOT EXISTS progress(key TEXT PRIMARY KEY, batch TEXT NOT NULL);
PRAGMA user_version=1;
COMMIT;
