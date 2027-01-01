-- 前置结构见 261019_agent_memory_cursor.sql。保持遗忘确认关闭，停写后执行。
-- ALTER TABLE 需要排他锁，部分索引构建扫描消息表。锁等待超时会回滚整次升级。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL search_path = pg_catalog, public;

LOCK TABLE public.t_agent_memory_cursor, public.t_agent_message IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF to_regclass('public.t_agent_memory') IS NULL OR EXISTS (
        SELECT 1
        FROM (VALUES ('source_message_id'), ('expressed_at'), ('update_time')) AS expected(name)
        WHERE NOT EXISTS (
            SELECT 1 FROM pg_attribute
            WHERE attrelid = to_regclass('public.t_agent_memory')
              AND attname = expected.name AND attnum > 0 AND NOT attisdropped
        )
    ) THEN
        RAISE EXCEPTION '现役长期记忆结构缺失，请核验 261019_agent_memory_cursor.sql 的前置结构';
    END IF;
END
$$;

ALTER TABLE public.t_agent_message
    ADD COLUMN IF NOT EXISTS memory_review VARCHAR(16),
    ADD COLUMN IF NOT EXISTS memory_review_targets TEXT;

ALTER TABLE public.t_agent_memory_cursor
    ADD COLUMN IF NOT EXISTS forget_message_id VARCHAR(20);

DO $$
BEGIN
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
END
$$;

CREATE INDEX IF NOT EXISTS idx_agent_memory_review_pending
    ON public.t_agent_message (user_id, conversation_id, id)
    WHERE memory_review IS NOT NULL OR memory_review_targets IS NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_index
        WHERE indexrelid = to_regclass('public.idx_agent_memory_review_pending')
          AND indisvalid AND indisready AND indislive
          AND pg_get_indexdef(indexrelid) =
              'CREATE INDEX idx_agent_memory_review_pending ON public.t_agent_message USING btree (user_id, conversation_id, id) WHERE ((memory_review IS NOT NULL) OR (memory_review_targets IS NOT NULL))'
    ) THEN
        RAISE EXCEPTION '长期记忆确认索引与预期结构冲突';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_attribute a JOIN pg_depend d
          ON d.refclassid = 'pg_class'::regclass AND d.refobjid = a.attrelid AND d.refobjsubid = a.attnum
        WHERE a.attnum > 0 AND NOT a.attisdropped
          AND ((a.attrelid = 'public.t_agent_message'::regclass AND a.attname IN ('memory_review', 'memory_review_targets'))
            OR (a.attrelid = 'public.t_agent_memory_cursor'::regclass AND a.attname = 'forget_message_id'))
          AND (d.classid, d.objid) <> ('pg_class'::regclass, to_regclass('public.idx_agent_memory_review_pending'))
    ) THEN
        RAISE EXCEPTION '长期记忆确认列存在额外依赖，拒绝删除';
    END IF;
END
$$;

COMMENT ON COLUMN public.t_agent_message.memory_review IS '长期记忆的待确认或结算状态';
COMMENT ON COLUMN public.t_agent_message.memory_review_targets IS '候选记忆条目 ID，以逗号分隔';
COMMENT ON COLUMN public.t_agent_memory_cursor.forget_message_id IS '最近一次确认遗忘时的用户消息边界';

COMMIT;
