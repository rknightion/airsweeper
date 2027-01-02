-- The caller holds one import transaction and supplies a digest per source event.
CREATE TEMP TABLE removed ON COMMIT DROP AS
  SELECT e.id,e.recording_id,e.decoder_id,date_trunc('hour',e.t) AS hour
  FROM event e JOIN changed c ON e.uid=c.uid;
CREATE TEMP TABLE affected_party ON COMMIT DROP AS
  SELECT DISTINCT party_id FROM event_party JOIN removed ON removed.id=event_id;
DELETE FROM event USING removed WHERE event.id=removed.id;
-- Begin typed events
-- Explicit party namespaces win. Trunked talkgroups without one get a deterministic
-- system or channel scope so equal numbers on different systems stay distinct.
INSERT INTO protocol(name,family)
  SELECT DISTINCT protocol,protocol FROM incoming i WHERE NOT EXISTS (SELECT FROM protocol WHERE name=i.protocol);
INSERT INTO decoder(name,version)
  SELECT DISTINCT reader,version FROM incoming i WHERE NOT EXISTS
    (SELECT FROM decoder d WHERE d.name=i.reader AND d.version=i.version);
CREATE TEMP TABLE ready ON COMMIT DROP AS
  SELECT i.*,p.id pid,d.id did,nextval(pg_get_serial_sequence('event','id')) eid
  FROM incoming i JOIN protocol p ON p.name=i.protocol JOIN decoder d ON d.name=i.reader AND d.version=i.version;
INSERT INTO event(id,t,sample_start,freq_hz,uid,event_key_bytes,recording_id,seconds,bandwidth_hz,snr_db,level_db,
  protocol_id,decoder_id,kind,checked,encrypted,frame_type,fields,raw) OVERRIDING SYSTEM VALUE
 SELECT eid,t,(v->>'sample_offset')::bigint,hz,uid,decode(event_key,'hex'),rid,
 coalesce(v->>'seconds',v->>'duration_s',f->>'duration_s')::real,coalesce(v->>'width_hz',f->>'width_hz')::real,
 coalesce((v->>'snr')::real,(f->>'snr_db')::real),coalesce(v->>'level_db',f->>'level_db')::real,pid,did,kind,
 (CASE v->>'passed' WHEN '1' THEN 'passed' WHEN '0' THEN 'failed' ELSE 'none' END)::check_state,
 coalesce((v->>'encrypted')::boolean,false),v->>'frame_type',
 -- Drop what this row already holds in a column. Conversations read a call's own fields, so those stay whole.
 CASE WHEN kind='call' THEN f ELSE nullif(
   (CASE WHEN lower(f#>>'{decoded,frame_hex}')=v->>'raw' THEN f#-'{decoded,frame_hex}' ELSE f END)
   -ARRAY['utc','frequency_hz','mode','decoder','decoder_version','sample_offset','width_hz','level_db']
   -CASE WHEN coalesce((v->>'snr')::real=(f->>'snr_db')::real,true) THEN ARRAY['snr_db'] ELSE '{}' END
   -CASE WHEN coalesce((v->>'seconds')::real=(f->>'duration_s')::real,true) THEN ARRAY['duration_s'] ELSE '{}' END
   -CASE WHEN v->>'passed' IS NOT NULL THEN ARRAY['passed'] ELSE '{}' END
   -CASE WHEN kind='signal' THEN ARRAY['modulation','symbol_rate','deviation_hz','occupied_hz','line_hz','sync',
     'layout','group_id','frame_bits','repeat_seconds','length_samples'] ELSE '{}' END,'{}') END,
 decode(v->>'raw','hex') FROM ready;
INSERT INTO document(event_id,t,freq_hz,protocol_id,text,text_hash)
 SELECT eid,t,hz,pid,v->>'text',substr(encode(sha256(convert_to(v->>'text','UTF8')),'hex'),1,32)::uuid
 FROM ready WHERE nullif(trim(v->>'text'),'') IS NOT NULL AND v->>'encrypted'='0';
INSERT INTO call(event_id,status,slot,colour,mp3,audio_seconds,
 observed_encrypted,observed_available,restricted,historical_reason)
 SELECT eid,coalesce(v->>'status','unknown'),(v->>'slot')::smallint,
 CASE WHEN lower(protocol)='dmr' THEN
   coalesce(f->>'colour',substring(f->>'code' FROM '^CC (0?[0-9]|1[0-5])$'))::smallint
 END,CASE WHEN NOT coalesce((v->>'encrypted')::boolean,false)
   OR (v->>'historical_reason' IS NULL AND v->>'observed_encrypted'='false')
   THEN v->>'mp3' END,(v->>'seconds')::real,
 (v->>'observed_encrypted')::boolean,(v->>'observed_available')::boolean,
 CASE WHEN v->>'historical_reason' IS NOT NULL THEN (v->>'encrypted')::boolean
      ELSE (v->>'observed_encrypted')::boolean END,v->>'historical_reason'
 FROM ready WHERE kind='call';
-- An observation's own columns outlast its JSON, where a later reader can clear a value.
INSERT INTO signal_group(label) SELECT DISTINCT coalesce(v->>'group_id',f->>'group_id') FROM ready
 WHERE coalesce(v->>'group_id',f->>'group_id') IS NOT NULL ON CONFLICT DO NOTHING;
INSERT INTO signal_shape(event_id,group_id,modulation,symbol_rate,deviation_hz,sync,layout,frame_bits,
  repeat_seconds,occupied_hz,line_hz,evidence)
 SELECT eid,g.id,s.modulation,s.symbol_rate,s.deviation_hz,s.sync,s.layout,(f->>'frame_bits')::int,
 (f->>'repeat_seconds')::real,(f->>'occupied_hz')::real,(f->>'line_hz')::real,
 CASE WHEN protocol<>'unknown' THEN 'named'
  WHEN num_nonnulls(s.symbol_rate,s.sync,s.layout)>0 THEN 'structured'
  WHEN (f->>'snr_db')::float8>=STRONG_DB THEN 'strong' END  -- otherwise unset: faint, or strength unknown
 FROM ready CROSS JOIN LATERAL (SELECT coalesce(v->>'modulation',f->>'modulation') modulation,
   coalesce(v->>'symbol_rate',f->>'symbol_rate')::real symbol_rate,
   coalesce(v->>'deviation_hz',f->>'deviation_hz')::real deviation_hz,
   coalesce(v->>'sync',f->>'sync') sync,coalesce(v->>'layout',f->>'layout') layout) s
 LEFT JOIN signal_group g ON g.label=coalesce(v->>'group_id',f->>'group_id') WHERE kind='signal';
CREATE TEMP TABLE people ON COMMIT DROP AS
 SELECT DISTINCT eid,t,x->>'scheme' scheme,x->>'value' value,x->>'role' role,
   radio.scoped_network(x,f,protocol,hz) network
 FROM ready, jsonb_array_elements(f->'parties') x;
INSERT INTO party(scheme,network,value,first_t,last_t)
 SELECT scheme,network,value,min(t),max(t) FROM people GROUP BY scheme,network,value
 ON CONFLICT(scheme,network,value) DO UPDATE SET first_t=least(party.first_t,excluded.first_t),last_t=greatest(party.last_t,excluded.last_t);
INSERT INTO event_party(event_id,party_id,role,t)
 SELECT eid,p.id,role,t FROM people JOIN party p USING(scheme,network,value);
CREATE TEMP TABLE owners ON COMMIT DROP AS
WITH choices AS (
 SELECT people.eid,p.scheme,min(p.id) party_id,count(DISTINCT p.id) scheme_parties,
   CASE p.scheme
     WHEN 'icao24' THEN 1 WHEN 'dmr-radio' THEN 2 WHEN 'tetra-ssi' THEN 3
     WHEN 'p25-radio' THEN 4 WHEN 'nxdn-radio' THEN 5 WHEN 'dpmr-radio' THEN 6
     WHEN 'callsign' THEN 7 WHEN 'registration' THEN 8 WHEN 'ysf-radio' THEN 9
     WHEN 'mmsi' THEN 10 WHEN 'sonde' THEN 11 WHEN 'meshtastic' THEN 12
     WHEN 'meshcore' THEN 13 WHEN 'beacon-406' THEN 14 WHEN 'inmarsat-mes' THEN 15
     ELSE 100
   END priority
 FROM people JOIN party p USING(scheme,network,value)
 WHERE role IN ('sender','source','device')
 GROUP BY people.eid,p.scheme
), ranked AS (
 SELECT choices.*,row_number() OVER (
   PARTITION BY eid ORDER BY CASE WHEN scheme='ip' THEN 1 ELSE 0 END,priority,scheme
 ) choice
 FROM choices
)
-- Prefer one unambiguous station over a transport address. Two distinct
-- parties in the highest-ranked scheme remain ambiguous, not an arbitrary min().
SELECT eid,party_id FROM ranked WHERE choice=1 AND scheme_parties=1;
INSERT INTO position(event_id,party_id,t,geog,altitude_m,speed_kmh,course_deg,format)
 SELECT eid,party_id,t,
 ST_SetSRID(ST_MakePoint((v->>'longitude')::float8,(v->>'latitude')::float8),4326)::geography,
 coalesce(v->>'altitude',f->>'altitude_m')::real,
 coalesce(v->>'speed',f->>'speed_kmh')::real,
 coalesce(v->>'course',f->>'course_deg')::real,v->>'format'
 FROM ready LEFT JOIN owners USING(eid)
 WHERE v->>'latitude' IS NOT NULL AND v->>'passed'='1' AND v->>'encrypted'='0';
-- The home reader gives checked RAMSES II readings to the first address, not the peer.
-- Keep this fallback out of positions and count competing roles before testing the address.
WITH ramses_owners AS (
 SELECT eid,min(p.id) party_id
 FROM ready r JOIN people USING(eid) JOIN party p USING(scheme,network,value)
 WHERE r.protocol='ramses2' AND r.kind IN ('frame','message') AND r.v->>'passed'='1'
   AND r.v->>'encrypted'='0' AND NOT (r.f @> '{"protected":true}' OR r.f @> '{"decoded":{"protected":true}}')
   AND role IN ('sender','source','device','address-0')
 GROUP BY eid HAVING count(*)=1 AND bool_and(role='address-0' AND scheme='ramses2'
   AND value ~ '^[0-9a-f]{6}$' AND value<>'fffffe') -- the all-devices address is not an owner
)
INSERT INTO measurement(event_id,party_id,t,name,value,unit)
 SELECT r.eid,coalesce(p.id,o.party_id,CASE WHEN NOT (x ? 'party') THEN ro.party_id END),
   r.t,x->>'name',(x->>'value')::float8,x->>'unit'
 FROM ready r LEFT JOIN owners o USING(eid) LEFT JOIN ramses_owners ro USING(eid)
 CROSS JOIN LATERAL jsonb_array_elements(f->'measurements') x
 LEFT JOIN party p ON p.scheme=x->'party'->>'scheme' AND p.value=x->'party'->>'value'
 AND p.network=radio.scoped_network(x->'party',r.f,r.protocol,r.hz);
-- Hourly rollup
CREATE TEMP TABLE changed_hours ON COMMIT DROP AS
 SELECT DISTINCT date_trunc('hour',t) AS hour FROM ready UNION SELECT hour FROM removed;
DELETE FROM activity_hour USING changed_hours c WHERE activity_hour.hour=c.hour;
INSERT INTO activity_hour(hour,protocol_id,freq_mhz,kind,events,seconds) SELECT c.hour,e.protocol_id,(e.freq_hz/1000000)::smallint,e.kind,count(*),coalesce(sum(e.seconds),0)
 FROM event e JOIN changed_hours c ON e.t>=c.hour AND e.t<c.hour+interval '1 hour' GROUP BY 1,2,3,4;
CREATE TEMP TABLE touched ON COMMIT DROP AS
 SELECT rid,did FROM ready UNION SELECT recording_id,decoder_id FROM removed;
DELETE FROM batch b USING touched WHERE b.recording_id=rid AND b.decoder_id=did;
INSERT INTO batch(recording_id,decoder_id,source_key,rows)
 SELECT rid,did,min(e.event_key),count(*) FROM event e JOIN touched ON recording_id=rid AND decoder_id=did GROUP BY rid,did;
-- Repair parties
DELETE FROM party p USING affected_party a WHERE p.id=a.party_id AND NOT EXISTS(SELECT FROM event_party WHERE party_id=p.id);
UPDATE party p SET first_t=s.a,last_t=s.b FROM (SELECT party_id,min(t) a,max(t) b FROM event_party
 JOIN affected_party USING(party_id) GROUP BY party_id) s WHERE p.id=s.party_id;
-- Whole replica cleanup
DELETE FROM signal_group g WHERE NOT EXISTS(SELECT FROM signal_shape WHERE group_id=g.id);
-- Queries and individual transcript readings have no document of their own.
DELETE FROM embedding e WHERE NOT EXISTS(SELECT FROM document d WHERE d.text_hash=e.text_hash)
 AND NOT EXISTS(SELECT FROM embedding_send s WHERE s.model=e.model AND s.text_hash=e.text_hash);
DELETE FROM recording r WHERE r.receiver_profile_id IS NULL AND NOT EXISTS(SELECT FROM event WHERE recording_id=r.id);
