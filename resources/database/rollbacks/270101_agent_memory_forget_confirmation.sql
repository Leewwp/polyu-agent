-- 独立回退，执行前必须停写并关闭所有实例的长期记忆。
-- 任一确认痕迹或意外定义都会使整笔事务回滚。
BEGIN ISOLATION LEVEL READ COMMITTED;
SET LOCAL lock_timeout = '5s';
SET LOCAL search_path = pg_catalog, public;

LOCK TABLE public.t_agent_memory_cursor, public.t_agent_message IN ACCESS EXCLUSIVE MODE;
LOCK TABLE public.t_agent_memory IN SHARE MODE;

DO $$
DECLARE
    installed_columns integer;
    review_index oid := to_regclass('public.idx_agent_memory_review_pending');
BEGIN
    IF EXISTS (SELECT 1 FROM public.t_agent_memory WHERE source_type = 'CONFIRMED') THEN
        RAISE EXCEPTION '存在确认写入的长期记忆，拒绝删除确认结构';
    END IF;

    SELECT count(*) INTO installed_columns
    FROM pg_attribute
    WHERE attnum > 0 AND NOT attisdropped
      AND ((attrelid = 'public.t_agent_message'::regclass AND attname IN ('memory_review', 'memory_review_targets'))
        OR (attrelid = 'public.t_agent_memory_cursor'::regclass AND attname = 'forget_message_id'));

    IF installed_columns = 0 AND review_index IS NULL THEN
        RETURN;
    END IF;
    IF installed_columns <> 3 OR NOT EXISTS (
        SELECT 1 FROM pg_index
        WHERE indexrelid = review_index AND indisvalid AND indisready AND indislive
          AND pg_get_indexdef(indexrelid) =
              'CREATE INDEX idx_agent_memory_review_pending ON public.t_agent_message USING btree (user_id, conversation_id, id) WHERE ((memory_review IS NOT NULL) OR (memory_review_targets IS NOT NULL))'
    ) THEN
        RAISE EXCEPTION '长期记忆确认结构不完整或存在冲突，拒绝删除';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM (VALUES
            ('public.t_agent_message'::regclass, 'memory_review', 'character varying(16)'),
            ('public.t_agent_message'::regclass, 'memory_review_targets', 'text'),
            ('public.t_agent_memory_cursor'::regclass, 'forget_message_id', 'character varying(20)')
        ) AS expected(relation, name, column_type)
        WHERE NOT EXISTS (
            SELECT 1 FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
            WHERE a.attrelid = expected.relation AND a.attname = expected.name
              AND a.attnum > 0 AND NOT a.attisdropped
              AND format_type(a.atttypid, a.atttypmod) = expected.column_type
              AND NOT a.attnotnull AND NOT a.atthasdef
              AND a.attcollation = t.typcollation
              AND a.attgenerated = '' AND a.attidentity = ''
              AND a.attislocal AND a.attinhcount = 0
        )
    ) THEN
        RAISE EXCEPTION '长期记忆确认列与预期结构冲突';
    END IF;

    IF EXISTS (SELECT 1 FROM public.t_agent_message
               WHERE memory_review IS NOT NULL OR memory_review_targets IS NOT NULL)
       OR EXISTS (SELECT 1 FROM public.t_agent_memory_cursor WHERE forget_message_id IS NOT NULL) THEN
        RAISE EXCEPTION '存在长期记忆确认状态、目标或遗忘边界，拒绝删除确认结构';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_attribute a JOIN pg_depend d
          ON d.refclassid = 'pg_class'::regclass AND d.refobjid = a.attrelid AND d.refobjsubid = a.attnum
        WHERE a.attnum > 0 AND NOT a.attisdropped
          AND ((a.attrelid = 'public.t_agent_message'::regclass AND a.attname IN ('memory_review', 'memory_review_targets'))
            OR (a.attrelid = 'public.t_agent_memory_cursor'::regclass AND a.attname = 'forget_message_id'))
          AND (d.classid, d.objid) <> ('pg_class'::regclass, review_index)
    ) THEN
        RAISE EXCEPTION '长期记忆确认列存在额外依赖，拒绝删除';
    END IF;

    DROP INDEX public.idx_agent_memory_review_pending;
    ALTER TABLE public.t_agent_message DROP COLUMN memory_review, DROP COLUMN memory_review_targets;
    ALTER TABLE public.t_agent_memory_cursor DROP COLUMN forget_message_id;
END
$$;

COMMIT;
