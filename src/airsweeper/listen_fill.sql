-- The caller holds one import transaction and supplies a digest per source event.
CREATE TEMP TABLE removed ON COMMIT DROP AS
  SELECT e.id,e.recording_id,e.decoder_id,date_trunc('hour',e.t) AS hour
  FROM event e JOIN changed c ON e.uid=c.uid;
CREATE TEMP TABLE affected_party ON COMMIT DROP AS
  SELECT DISTINCT party_id FROM event_party JOIN removed ON removed.id=event_id;
DELETE FROM event USING removed WHERE event.id=removed.id;
-- Begin typed events
INSERT INTO protocol(name,family)
  SELECT DISTINCT protocol,protocol FROM incoming i WHERE NOT EXISTS (SELECT FROM protocol WHERE name=i.protocol);
INSERT INTO decoder(name,version)
  SELECT DISTINCT reader,version FROM incoming i WHERE NOT EXISTS
    (SELECT FROM decoder d WHERE d.name=i.reader AND d.version=i.version);
CREATE TEMP TABLE ready ON COMMIT DROP AS
  SELECT i.*,p.id pid,d.id did,nextval(pg_get_serial_sequence('event','id')) eid
  FROM incoming i JOIN protocol p ON p.name=i.protocol JOIN decoder d ON d.name=i.reader AND d.version=i.version;
INSERT INTO event(id,t,sample_start,freq_hz,uid,event_key,recording_id,seconds,bandwidth_hz,snr_db,level_db,
  protocol_id,decoder_id,kind,checked,encrypted,frame_type,fields,raw) OVERRIDING SYSTEM VALUE
 SELECT eid,t,(v->>'sample_offset')::bigint,hz,uid,event_key,rid,
 coalesce((v->>'seconds')::real,(f->>'duration_s')::real),(f->>'width_hz')::real,
 coalesce((v->>'snr')::real,(f->>'snr_db')::real),(f->>'level_db')::real,pid,did,kind,
 (CASE v->>'passed' WHEN '1' THEN 'passed' WHEN '0' THEN 'failed' ELSE 'none' END)::check_state,
 coalesce((v->>'encrypted')::boolean,false),v->>'frame_type',f,decode(v->>'raw','hex') FROM ready;
INSERT INTO document(event_id,t,freq_hz,protocol_id,text,text_hash)
 SELECT eid,t,hz,pid,v->>'text',substr(encode(sha256(convert_to(v->>'text','UTF8')),'hex'),1,32)::uuid
 FROM ready WHERE nullif(trim(v->>'text'),'') IS NOT NULL AND v->>'encrypted'='0';
INSERT INTO document(event_id,part,t,freq_hz,protocol_id,text,text_hash)
 SELECT eid,'transcript',t,hz,pid,v->>'transcript',
 substr(encode(sha256(convert_to(v->>'transcript','UTF8')),'hex'),1,32)::uuid
 FROM ready WHERE kind='call' AND nullif(trim(v->>'transcript'),'') IS NOT NULL AND v->>'encrypted'='0';
INSERT INTO call SELECT eid,coalesce(v->>'status','unknown'),(v->>'slot')::smallint,
 CASE WHEN lower(protocol)='dmr' THEN
   coalesce(f->>'colour',substring(f->>'code' FROM '^CC ([0-9]|1[0-5])$'))::smallint
 END,v->>'mp3',(v->>'seconds')::real FROM ready WHERE kind='call';
INSERT INTO signal_group(label) SELECT DISTINCT f->>'group_id' FROM ready
 WHERE f->>'group_id' IS NOT NULL ON CONFLICT DO NOTHING;
INSERT INTO signal_shape SELECT eid,g.id,f->>'modulation',(f->>'symbol_rate')::real,
 (f->>'deviation_hz')::real,f->>'sync',(f->>'frame_bits')::int,(f->>'repeat_seconds')::real,f
 FROM ready LEFT JOIN signal_group g ON g.label=f->>'group_id' WHERE kind='signal';
CREATE TEMP TABLE people ON COMMIT DROP AS
 SELECT DISTINCT eid,t,x->>'scheme' scheme,x->>'value' value,x->>'role' role FROM ready,
 jsonb_array_elements(f->'parties') x;
INSERT INTO party(scheme,value,first_t,last_t)
 SELECT scheme,value,min(t),max(t) FROM people GROUP BY scheme,value
 ON CONFLICT(scheme,value) DO UPDATE SET first_t=least(party.first_t,excluded.first_t),last_t=greatest(party.last_t,excluded.last_t);
INSERT INTO event_party SELECT eid,p.id,role,t FROM people JOIN party p USING(scheme,value);
CREATE TEMP TABLE owners ON COMMIT DROP AS
 SELECT eid,min(p.id) party_id FROM people JOIN party p USING(scheme,value)
 WHERE role IN ('sender','source','device') GROUP BY eid HAVING count(DISTINCT p.id)=1;
INSERT INTO position SELECT eid,party_id,t,
 ST_SetSRID(ST_MakePoint((v->>'longitude')::float8,(v->>'latitude')::float8),4326)::geography,
 coalesce(v->>'altitude',f->>'altitude_m')::real,
 coalesce(v->>'speed',f->>'speed_kmh')::real,
 coalesce(v->>'course',f->>'course_deg')::real,v->>'format'
 FROM ready LEFT JOIN owners USING(eid) WHERE v->>'latitude' IS NOT NULL AND v->>'passed'='1' AND v->>'encrypted'='0';
INSERT INTO measurement SELECT r.eid,coalesce(p.id,o.party_id),r.t,x->>'name',(x->>'value')::float8,x->>'unit'
 FROM ready r LEFT JOIN owners o USING(eid)
 CROSS JOIN LATERAL jsonb_array_elements(f->'measurements') x
 LEFT JOIN party p ON p.scheme=x->'party'->>'scheme' AND p.value=x->'party'->>'value';
-- Hourly rollup
CREATE TEMP TABLE changed_hours ON COMMIT DROP AS
 SELECT DISTINCT date_trunc('hour',t) AS hour FROM ready UNION SELECT hour FROM removed;
DELETE FROM activity_hour USING changed_hours c WHERE activity_hour.hour=c.hour;
INSERT INTO activity_hour SELECT c.hour,e.protocol_id,(e.freq_hz/1000000)::smallint,e.kind,count(*),coalesce(sum(e.seconds),0)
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
DELETE FROM embedding e WHERE NOT EXISTS(SELECT FROM document d WHERE d.text_hash=e.text_hash);
DELETE FROM recording r WHERE NOT EXISTS(SELECT FROM event WHERE recording_id=r.id);
