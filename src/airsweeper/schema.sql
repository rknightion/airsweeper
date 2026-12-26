-- The catalogue. catalogue.py applies this to a new file and migrates an older one.
CREATE TABLE radio(id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE, driver TEXT NOT NULL);
CREATE TABLE pass(id INTEGER PRIMARY KEY, name TEXT NOT NULL, settings TEXT NOT NULL, started TEXT NOT NULL, finished TEXT);
CREATE TABLE recording(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, radio INTEGER NOT NULL REFERENCES radio, pass INTEGER REFERENCES pass,
  centre_hz INTEGER NOT NULL, rate_hz INTEGER NOT NULL, usable_hz INTEGER NOT NULL, start TEXT NOT NULL, seconds REAL NOT NULL, format TEXT NOT NULL,
  gain REAL, dropped INTEGER, state TEXT NOT NULL CHECK(state IN ('ready','preparing','prepared','examining','done','failed','removed')),
  attempts INTEGER NOT NULL DEFAULT 0, error TEXT, bytes INTEGER NOT NULL, synthetic INTEGER NOT NULL DEFAULT 0, scale REAL,
  visit INTEGER NOT NULL DEFAULT 0, part INTEGER NOT NULL DEFAULT 0, UNIQUE(pass, radio, centre_hz, visit, part));
CREATE TABLE analysis(recording INTEGER PRIMARY KEY REFERENCES recording ON DELETE CASCADE, code_version TEXT NOT NULL, survey_version INTEGER NOT NULL,
  finished TEXT NOT NULL, took_s REAL NOT NULL, floor_db REAL NOT NULL, clip REAL NOT NULL, not_examined INTEGER NOT NULL, turned_off TEXT NOT NULL DEFAULT '[]', errors TEXT NOT NULL DEFAULT '[]');
CREATE TABLE signal(id INTEGER PRIMARY KEY AUTOINCREMENT, centre_hz INTEGER NOT NULL, width_hz INTEGER NOT NULL, type TEXT, certainty INTEGER NOT NULL,
  first TEXT NOT NULL, last TEXT NOT NULL, visits INTEGER NOT NULL, best_snr_db REAL NOT NULL, disputed INTEGER NOT NULL, unknown_group INTEGER REFERENCES unknown_group, suspect TEXT);
CREATE TABLE signal_type(signal INTEGER NOT NULL REFERENCES signal ON DELETE CASCADE, type TEXT NOT NULL, certainty INTEGER NOT NULL,
  visits INTEGER NOT NULL, last TEXT NOT NULL, PRIMARY KEY(signal, type));
CREATE TABLE observation(id INTEGER PRIMARY KEY AUTOINCREMENT, recording INTEGER NOT NULL REFERENCES recording ON DELETE CASCADE, signal INTEGER REFERENCES signal ON DELETE SET NULL,
  low_hz INTEGER NOT NULL, high_hz INTEGER NOT NULL, centre_hz INTEGER NOT NULL, snr_db REAL NOT NULL, peak_db REAL NOT NULL, duty REAL NOT NULL, bursts INTEGER NOT NULL,
  type TEXT, certainty INTEGER NOT NULL, disputed INTEGER NOT NULL, hint TEXT, examined INTEGER NOT NULL, inside INTEGER NOT NULL DEFAULT 0, capped INTEGER NOT NULL DEFAULT 0, measurements TEXT, teeth TEXT, spans TEXT NOT NULL,
  found TEXT, basis TEXT);
CREATE TABLE evidence(id INTEGER PRIMARY KEY, observation INTEGER NOT NULL REFERENCES observation ON DELETE CASCADE, detector TEXT NOT NULL, version INTEGER NOT NULL,
  type TEXT, certainty INTEGER, score REAL, facts TEXT NOT NULL, error TEXT);
CREATE TABLE content(observation INTEGER NOT NULL REFERENCES observation ON DELETE CASCADE, detector TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE unknown_group(id INTEGER PRIMARY KEY, signature TEXT NOT NULL, size INTEGER NOT NULL);
CREATE TABLE status(part TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL, updated TEXT NOT NULL);
CREATE INDEX recording_state ON recording(state, start);
CREATE INDEX observation_centre ON observation(centre_hz);
CREATE INDEX observation_signal ON observation(signal);
CREATE INDEX observation_recording ON observation(recording);
CREATE INDEX evidence_observation ON evidence(observation);
CREATE INDEX content_observation ON content(observation);
CREATE INDEX signal_centre ON signal(centre_hz);
