-- Talkgroups get a deterministic system or channel scope when the observation
-- has no explicit network. Existing copies keep the old party_network() values
-- until this backfill recomputes the party links from the stored event fields.
CREATE OR REPLACE FUNCTION radio.scoped_network(person jsonb, fields jsonb, protocol text, freq bigint)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
 SELECT coalesce(
  nullif(person->>'network',''),
  nullif(fields->>'network',''),
  nullif(fields#>>'{decoded,network}',''),
  CASE WHEN coalesce(person->>'scheme','') LIKE '%-group' THEN
   coalesce(
    CASE WHEN lower(coalesce(protocol,'')) LIKE 'dmr%' THEN
     CASE
      WHEN nullif(coalesce(fields->>'system',fields#>>'{decoded,system}'),'') IS NOT NULL
       THEN 'sys:'||coalesce(fields->>'system',fields#>>'{decoded,system}')
      WHEN nullif(coalesce(fields->>'colour',fields#>>'{decoded,colour}',
        substring(coalesce(fields->>'code',fields#>>'{decoded,code}') FROM '^CC (0?[0-9]|1[0-5])$')),'') IS NOT NULL
        AND freq IS NOT NULL
       THEN 'cc:'||coalesce(fields->>'colour',fields#>>'{decoded,colour}',
        substring(coalesce(fields->>'code',fields#>>'{decoded,code}') FROM '^CC (0?[0-9]|1[0-5])$'))||'@'||freq
     END
    WHEN lower(coalesce(protocol,'')) LIKE 'nxdn%' THEN
     CASE
      WHEN nullif(coalesce(fields->>'ran',fields#>>'{decoded,ran}'),'') IS NOT NULL AND freq IS NOT NULL
       THEN 'ran:'||coalesce(fields->>'ran',fields#>>'{decoded,ran}')||'@'||freq
      WHEN nullif(coalesce(fields->>'system',fields#>>'{decoded,system}'),'') IS NOT NULL
       THEN 'sys:'||coalesce(fields->>'system',fields#>>'{decoded,system}')
     END
    WHEN lower(coalesce(protocol,'')) LIKE 'p25%' THEN
     CASE
      WHEN nullif(coalesce(fields->>'wacn',fields#>>'{decoded,wacn}'),'') IS NOT NULL
       AND nullif(coalesce(fields->>'system',fields#>>'{decoded,system}'),'') IS NOT NULL
       THEN 'wacn:'||coalesce(fields->>'wacn',fields#>>'{decoded,wacn}')
         ||'-sys:'||coalesce(fields->>'system',fields#>>'{decoded,system}')
      WHEN nullif(coalesce(fields->>'nac',fields#>>'{decoded,nac}'),'') IS NOT NULL
       THEN 'nac:'||coalesce(fields->>'nac',fields#>>'{decoded,nac}')
      WHEN nullif(coalesce(fields->>'system',fields#>>'{decoded,system}'),'') IS NOT NULL
       THEN 'sys:'||coalesce(fields->>'system',fields#>>'{decoded,system}')
     END
    WHEN lower(coalesce(protocol,'')) LIKE 'tetra%' THEN
     CASE WHEN nullif(coalesce(fields->>'mcc',fields#>>'{decoded,mcc}'),'') IS NOT NULL
      AND nullif(coalesce(fields->>'mnc',fields#>>'{decoded,mnc}'),'') IS NOT NULL
      THEN 'mcc:'||coalesce(fields->>'mcc',fields#>>'{decoded,mcc}')
        ||'-mnc:'||coalesce(fields->>'mnc',fields#>>'{decoded,mnc}') END
    WHEN lower(coalesce(protocol,'')) LIKE 'smartnet%' THEN
     CASE WHEN nullif(coalesce(fields->>'system',fields#>>'{decoded,system}'),'') IS NOT NULL
      THEN 'sys:'||coalesce(fields->>'system',fields#>>'{decoded,system}') END
    WHEN lower(coalesce(protocol,'')) IN ('edacs','provoice') THEN
     CASE WHEN nullif(coalesce(fields->>'system',fields#>>'{decoded,system}'),'') IS NOT NULL
      THEN 'sys:'||coalesce(fields->>'system',fields#>>'{decoded,system}')
      WHEN nullif(coalesce(fields->>'site',fields#>>'{decoded,site}'),'') IS NOT NULL
      THEN 'sys:'||coalesce(fields->>'area',fields#>>'{decoded,area}','0')
        ||'-'||coalesce(fields->>'site',fields#>>'{decoded,site}') END
    WHEN lower(coalesce(protocol,'')) LIKE 'mpt%' THEN
     CASE WHEN nullif(coalesce(fields->>'system',fields#>>'{decoded,system}'),'') IS NOT NULL
      THEN 'sys:'||coalesce(fields->>'system',fields#>>'{decoded,system}') END
    END,
    nullif(fields->>'system_id',''),
    nullif(fields#>>'{decoded,system_id}',''),
    nullif(fields->>'system',''),
    nullif(fields#>>'{decoded,system}','')
   )
  END,
  ''
 )
$$;

-- A copy that predates 0082 has no party network column yet; 0082 will run
-- before this file in a real upgrade and add it. The test that installs an
-- older folder without 0082 still records this file as applied, so skip only
-- the backfill in that case.
DO $backfill$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = to_regclass('radio.party')
          AND attname = 'network' AND NOT attisdropped
    ) THEN
        RETURN;
    END IF;
    DROP TABLE IF EXISTS pg_temp.party_scope, pg_temp.party_remap, pg_temp.party_move,
        pg_temp.event_party_move, pg_temp.affected_party;
    -- One new scope per party on each event. Old rows whose fields are gone (for
    -- example archived facts) keep their existing network.
    CREATE TEMP TABLE party_scope ON COMMIT DROP AS
    SELECT e.id AS event_id,x->>'scheme' AS scheme,x->>'value' AS value,x->>'role' AS role,
        coalesce(radio.party_network(x,e.fields),'') AS old_network,
        min(radio.scoped_network(x,e.fields,p.name,e.freq_hz)) AS new_network
    FROM radio.event e
    LEFT JOIN radio.protocol p ON p.id=e.protocol_id
    CROSS JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(e.fields->'parties')='array' THEN e.fields->'parties' ELSE '[]'::jsonb END) x
    GROUP BY 1,2,3,4,5;

    CREATE TEMP TABLE party_remap ON COMMIT DROP AS
    SELECT ep.event_id,ep.party_id AS old_party_id,ep.role,ep.t,
        q.scheme,q.value,q.network AS old_network,
        coalesce(s.new_network,q.network) AS new_network
    FROM radio.event_party ep
    JOIN radio.party q ON q.id=ep.party_id
    LEFT JOIN party_scope s ON s.event_id=ep.event_id AND s.scheme=q.scheme
        AND s.value=q.value AND s.role=ep.role AND s.old_network=q.network;

    INSERT INTO radio.party(scheme,network,value,first_t,last_t)
    SELECT r.scheme,r.new_network,r.value,min(r.t),max(r.t)
    FROM party_remap r
    WHERE r.new_network<>r.old_network
      AND NOT EXISTS(SELECT FROM radio.party p
          WHERE p.scheme=r.scheme AND p.network=r.new_network AND p.value=r.value)
    GROUP BY r.scheme,r.new_network,r.value;

    CREATE TEMP TABLE party_move ON COMMIT DROP AS
    SELECT DISTINCT r.event_id,r.old_party_id,r.role,
        p.id AS new_party_id
    FROM party_remap r
    JOIN radio.party p ON p.scheme=r.scheme AND p.value=r.value AND p.network=r.new_network
    WHERE r.new_network<>r.old_network;

    -- An event that already names the target party in the same role keeps one link.
    DELETE FROM radio.event_party ep
    USING party_move m
    WHERE ep.event_id=m.event_id AND ep.party_id=m.old_party_id AND ep.role=m.role
      AND EXISTS(SELECT FROM radio.event_party t
          WHERE t.event_id=m.event_id AND t.party_id=m.new_party_id AND t.role=m.role);

    UPDATE radio.event_party ep
    SET party_id=m.new_party_id
    FROM party_move m
    WHERE ep.event_id=m.event_id AND ep.party_id=m.old_party_id AND ep.role=m.role;

    CREATE TEMP TABLE event_party_move ON COMMIT DROP AS
    SELECT DISTINCT event_id,old_party_id,new_party_id FROM party_move;

    UPDATE radio.position x
    SET party_id=m.new_party_id
    FROM event_party_move m
    WHERE x.event_id=m.event_id AND x.party_id=m.old_party_id;

    UPDATE radio.measurement x
    SET party_id=m.new_party_id
    FROM event_party_move m
    WHERE x.event_id=m.event_id AND x.party_id=m.old_party_id;

    CREATE TEMP TABLE affected_party ON COMMIT DROP AS
    SELECT old_party_id AS party_id FROM party_move
    UNION
    SELECT new_party_id FROM party_move;

    UPDATE radio.party p
    SET first_t=s.a,last_t=s.b
    FROM (SELECT ep.party_id,min(ep.t) AS a,max(ep.t) AS b
        FROM radio.event_party ep JOIN affected_party a ON a.party_id=ep.party_id
        GROUP BY ep.party_id) s
    WHERE p.id=s.party_id;

    UPDATE radio.party p
    SET first_t=NULL,last_t=NULL
    WHERE p.id IN (SELECT party_id FROM affected_party)
      AND NOT EXISTS(SELECT FROM radio.event_party ep WHERE ep.party_id=p.id);

    DELETE FROM radio.party p
    WHERE p.id IN (SELECT party_id FROM affected_party)
      AND NOT EXISTS(SELECT FROM radio.event_party ep WHERE ep.party_id=p.id)
      AND NOT EXISTS(SELECT FROM radio.position x WHERE x.party_id=p.id)
      AND NOT EXISTS(SELECT FROM radio.measurement x WHERE x.party_id=p.id);
END
$backfill$;
