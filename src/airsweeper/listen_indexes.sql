-- Built after a bulk load, kept up to date afterwards.
CREATE UNIQUE INDEX event_uid ON event(uid);
CREATE INDEX event_time ON event(t);
CREATE INDEX event_protocol ON event(protocol_id,t);
CREATE INDEX event_frequency ON event(freq_hz,t);
CREATE INDEX event_recording ON event(recording_id,decoder_id,sample_start);
CREATE INDEX event_unread ON event(freq_hz,t) WHERE kind='signal';
CREATE INDEX event_fields ON event USING gin(fields jsonb_path_ops) WHERE fields IS NOT NULL;
CREATE INDEX document_search ON document USING bm25(id,text,t,freq_hz,protocol_id);
CREATE INDEX document_hash ON document(text_hash);
CREATE INDEX embedding_near ON embedding USING hnsw((vec::halfvec(1024)) halfvec_cosine_ops) WHERE vector_dims(vec)=1024;
CREATE INDEX event_party_who ON event_party(party_id,t);
CREATE INDEX position_place ON position USING gist(geog);
CREATE INDEX position_who ON position(party_id,t);
CREATE INDEX measurement_series ON measurement(party_id,name,t);
CREATE INDEX shape_group ON signal_shape(group_id);
CREATE INDEX shape_kind ON signal_shape(modulation,symbol_rate);
