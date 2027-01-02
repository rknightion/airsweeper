-- Radio migration 0107 remaps legacy party_network() values to radio.scoped_network()
-- values (for example dmr-group:72:1 -> dmr-group:sys%3A72:1). Preserve saved scoped
-- names and entity memberships on the active identity without overwriting existing
-- target edits or guessing when multiple saved subjects map to one target.
DO $remap$
DECLARE
    row_rec record;
    parts text[];
    part_scheme text;
    part_network text;
    part_value text;
BEGIN
    IF pg_catalog.to_regclass('viewer.edit') IS NULL
        OR pg_catalog.to_regclass('radio.event') IS NULL
        OR pg_catalog.to_regclass('radio.party') IS NULL
        OR pg_catalog.to_regclass('radio.event_party') IS NULL
        OR pg_catalog.to_regclass('radio.protocol') IS NULL
        OR pg_catalog.to_regprocedure('radio.party_network(jsonb,jsonb)') IS NULL
        OR pg_catalog.to_regprocedure('radio.scoped_network(jsonb,jsonb,text,bigint)') IS NULL
        OR NOT pg_catalog.has_schema_privilege('radio', 'USAGE')
        OR NOT pg_catalog.has_table_privilege('radio.event', 'SELECT')
        OR NOT pg_catalog.has_table_privilege('radio.party', 'SELECT')
        OR NOT pg_catalog.has_table_privilege('radio.event_party', 'SELECT')
        OR NOT pg_catalog.has_table_privilege('radio.protocol', 'SELECT')
    THEN
        RETURN;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM viewer.edit
        WHERE kind IN ('name', 'entity')
          AND item IS NULL
          AND subject LIKE '%:%:%'
          AND pg_catalog.split_part(subject, ':', 1) <> 'channel'
          AND pg_catalog.split_part(subject, ':', 2) <> ''
    ) THEN
        RETURN;
    END IF;

    DROP TABLE IF EXISTS pg_temp.saved_scoped_edit, pg_temp.scoped_remap,
        pg_temp.scoped_target, pg_temp.scoped_apply, pg_temp.scoped_old;

    CREATE TEMP TABLE saved_scoped_edit (
        kind text NOT NULL,
        old_subject text NOT NULL,
        source text NOT NULL,
        value jsonb NOT NULL,
        at timestamptz NOT NULL,
        scheme text NOT NULL,
        old_network text NOT NULL,
        val text NOT NULL
    ) ON COMMIT DROP;

    FOR row_rec IN
        SELECT kind, subject, source, value, at
        FROM viewer.edit
        WHERE kind IN ('name', 'entity')
          AND item IS NULL
          AND subject LIKE '%:%:%'
          AND pg_catalog.split_part(subject, ':', 1) <> 'channel'
          AND pg_catalog.split_part(subject, ':', 2) <> ''
    LOOP
        parts := pg_catalog.string_to_array(row_rec.subject, ':');
        IF pg_catalog.array_length(parts, 1) <> 3 THEN
            CONTINUE;
        END IF;
        BEGIN
            SELECT pg_catalog.convert_from(
                pg_catalog.decode(
                    coalesce(pg_catalog.string_agg(
                        CASE WHEN t.m[1] ~ '^%[0-9A-Fa-f]{2}$'
                             THEN pg_catalog.substr(t.m[1], 2, 2)
                             ELSE pg_catalog.encode(pg_catalog.convert_to(t.m[1], 'UTF8'), 'hex')
                        END, '' ORDER BY t.ord
                    ), ''),
                    'hex'
                ),
                'UTF8'
            ) INTO part_scheme
            FROM pg_catalog.regexp_matches(parts[1], '%[0-9A-Fa-f]{2}|.', 'g')
                WITH ORDINALITY AS t(m, ord);

            SELECT pg_catalog.convert_from(
                pg_catalog.decode(
                    coalesce(pg_catalog.string_agg(
                        CASE WHEN t.m[1] ~ '^%[0-9A-Fa-f]{2}$'
                             THEN pg_catalog.substr(t.m[1], 2, 2)
                             ELSE pg_catalog.encode(pg_catalog.convert_to(t.m[1], 'UTF8'), 'hex')
                        END, '' ORDER BY t.ord
                    ), ''),
                    'hex'
                ),
                'UTF8'
            ) INTO part_network
            FROM pg_catalog.regexp_matches(parts[2], '%[0-9A-Fa-f]{2}|.', 'g')
                WITH ORDINALITY AS t(m, ord);

            SELECT pg_catalog.convert_from(
                pg_catalog.decode(
                    coalesce(pg_catalog.string_agg(
                        CASE WHEN t.m[1] ~ '^%[0-9A-Fa-f]{2}$'
                             THEN pg_catalog.substr(t.m[1], 2, 2)
                             ELSE pg_catalog.encode(pg_catalog.convert_to(t.m[1], 'UTF8'), 'hex')
                        END, '' ORDER BY t.ord
                    ), ''),
                    'hex'
                ),
                'UTF8'
            ) INTO part_value
            FROM pg_catalog.regexp_matches(parts[3], '%[0-9A-Fa-f]{2}|.', 'g')
                WITH ORDINALITY AS t(m, ord);
        EXCEPTION WHEN invalid_parameter_value OR character_not_in_repertoire OR untranslatable_character THEN
            CONTINUE;
        END;

        IF part_scheme = '' OR part_network = '' OR part_value = '' OR part_scheme = 'channel' THEN
            CONTINUE;
        END IF;

        INSERT INTO pg_temp.saved_scoped_edit(
            kind, old_subject, source, value, at, scheme, old_network, val
        )
        VALUES (
            row_rec.kind, row_rec.subject, row_rec.source, row_rec.value, row_rec.at,
            part_scheme, part_network, part_value
        );
    END LOOP;

    -- Match each saved scoped subject against current radio.party rows that received
    -- at least one event whose pre-0107 party_network() equalled old_network.
    CREATE TEMP TABLE scoped_remap ON COMMIT DROP AS
    SELECT s.kind, s.old_subject, s.source, s.value, s.at,
        s.scheme, s.old_network, s.val, p.network AS new_network,
        (
            SELECT coalesce(pg_catalog.string_agg(
                CASE WHEN (b BETWEEN 48 AND 57) OR (b BETWEEN 65 AND 90) OR (b BETWEEN 97 AND 122)
                       OR b IN (45, 46, 95, 126)
                     THEN pg_catalog.chr(b)
                     ELSE '%' || pg_catalog.upper(pg_catalog.lpad(pg_catalog.to_hex(b), 2, '0'))
                END, '' ORDER BY pos
            ), '')
            FROM (SELECT pg_catalog.convert_to(p.scheme, 'UTF8') AS raw) r,
                 pg_catalog.generate_series(1, pg_catalog.octet_length(r.raw)) AS pos,
                 LATERAL (SELECT pg_catalog.get_byte(r.raw, pos - 1) AS b) byte
        ) || ':' || (
            SELECT coalesce(pg_catalog.string_agg(
                CASE WHEN (b BETWEEN 48 AND 57) OR (b BETWEEN 65 AND 90) OR (b BETWEEN 97 AND 122)
                       OR b IN (45, 46, 95, 126)
                     THEN pg_catalog.chr(b)
                     ELSE '%' || pg_catalog.upper(pg_catalog.lpad(pg_catalog.to_hex(b), 2, '0'))
                END, '' ORDER BY pos
            ), '')
            FROM (SELECT pg_catalog.convert_to(p.network, 'UTF8') AS raw) r,
                 pg_catalog.generate_series(1, pg_catalog.octet_length(r.raw)) AS pos,
                 LATERAL (SELECT pg_catalog.get_byte(r.raw, pos - 1) AS b) byte
        ) || ':' || (
            SELECT coalesce(pg_catalog.string_agg(
                CASE WHEN (b BETWEEN 48 AND 57) OR (b BETWEEN 65 AND 90) OR (b BETWEEN 97 AND 122)
                       OR b IN (45, 46, 95, 126)
                     THEN pg_catalog.chr(b)
                     ELSE '%' || pg_catalog.upper(pg_catalog.lpad(pg_catalog.to_hex(b), 2, '0'))
                END, '' ORDER BY pos
            ), '')
            FROM (SELECT pg_catalog.convert_to(p.value, 'UTF8') AS raw) r,
                 pg_catalog.generate_series(1, pg_catalog.octet_length(r.raw)) AS pos,
                 LATERAL (SELECT pg_catalog.get_byte(r.raw, pos - 1) AS b) byte
        ) AS new_subject
    FROM pg_temp.saved_scoped_edit s
    JOIN radio.party p ON p.scheme = s.scheme AND p.value = s.val AND p.network <> s.old_network
    WHERE EXISTS (
        SELECT 1
        FROM radio.event_party ep
        JOIN radio.event e ON e.id = ep.event_id AND e.t = ep.t
        LEFT JOIN radio.protocol pr ON pr.id = e.protocol_id
        WHERE ep.party_id = p.id
          AND pg_catalog.jsonb_typeof(e.fields->'parties') = 'array'
          AND (
              SELECT pg_catalog.min(radio.scoped_network(x, e.fields, pr.name, e.freq_hz))
              FROM pg_catalog.jsonb_array_elements(e.fields->'parties') AS x
              WHERE x->>'scheme' = p.scheme
                AND x->>'value' = p.value
                AND x->>'role' = ep.role
                AND coalesce(radio.party_network(x, e.fields), '') = s.old_network
          ) = p.network
    );

    -- Only apply targets that are absent from viewer.edit and claimed by one old subject.
    CREATE TEMP TABLE scoped_target ON COMMIT DROP AS
    SELECT kind, source, new_subject, count(DISTINCT old_subject) AS sources
    FROM pg_temp.scoped_remap
    GROUP BY kind, source, new_subject;

    CREATE TEMP TABLE scoped_apply ON COMMIT DROP AS
    SELECT r.*
    FROM pg_temp.scoped_remap r
    JOIN pg_temp.scoped_target t
      ON t.kind = r.kind AND t.source = r.source AND t.new_subject = r.new_subject
    WHERE t.sources = 1
      AND NOT EXISTS (
          SELECT 1 FROM viewer.edit e
          WHERE e.kind = r.kind AND e.subject = r.new_subject
            AND e.source = r.source AND e.item IS NULL
      );

    -- Remove an old subject only when its old radio.party is gone and every mapped target
    -- received the saved edit (no skipped target from conflict or existing edit).
    CREATE TEMP TABLE scoped_old ON COMMIT DROP AS
    SELECT r.kind, r.old_subject, r.source,
        count(*) AS total_targets,
        count(a.new_subject) AS applied_targets,
        min(a.new_subject) AS only_target
    FROM pg_temp.scoped_remap r
    LEFT JOIN pg_temp.scoped_apply a
      ON a.kind = r.kind AND a.old_subject = r.old_subject
     AND a.source = r.source AND a.new_subject = r.new_subject
    WHERE NOT EXISTS (
        SELECT 1 FROM radio.party p
        WHERE p.scheme = r.scheme AND p.network = r.old_network AND p.value = r.val
    )
    GROUP BY r.kind, r.old_subject, r.source
    HAVING count(*) = count(a.new_subject);

    -- Clean 1-to-1 move: update viewer.edit in place and keep undo history aligned when
    -- the target has no prior change history of its own.
    UPDATE viewer.edit e
    SET subject = o.only_target
    FROM pg_temp.scoped_old o
    WHERE o.total_targets = 1
      AND e.kind = o.kind AND e.subject = o.old_subject
      AND e.source = o.source AND e.item IS NULL;

    UPDATE viewer.change c
    SET subject = o.only_target
    FROM pg_temp.scoped_old o
    WHERE o.total_targets = 1
      AND c.kind = o.kind AND c.subject = o.old_subject
      AND c.source = o.source AND c.item IS NULL
      AND NOT EXISTS (
          SELECT 1 FROM viewer.change existing
          WHERE existing.kind = o.kind AND existing.subject = o.only_target
            AND existing.source = o.source AND existing.item IS NULL
      );

    -- Split or partial-retention remap: copy onto each safe new target, and drop old
    -- subjects whose old party is gone and whose targets were all copied.
    INSERT INTO viewer.edit(kind, subject, source, item, value, at)
    SELECT a.kind, a.new_subject, a.source, NULL, a.value, a.at
    FROM pg_temp.scoped_apply a
    WHERE NOT EXISTS (
        SELECT 1 FROM pg_temp.scoped_old o
        WHERE o.total_targets = 1
          AND o.kind = a.kind AND o.old_subject = a.old_subject AND o.source = a.source
    )
    ON CONFLICT (kind, subject, source, (coalesce(item, 0))) DO NOTHING;

    DELETE FROM viewer.edit e
    USING pg_temp.scoped_old o
    WHERE o.total_targets > 1
      AND e.kind = o.kind AND e.subject = o.old_subject
      AND e.source = o.source AND e.item IS NULL;
END
$remap$;
