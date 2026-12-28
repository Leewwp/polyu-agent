INSERT INTO t_agent_conversation (id, conversation_id, user_id, title)
VALUES ('100110', '100111', '100001', 'Fixture source conversation');

INSERT INTO t_agent_message (id, conversation_id, user_id, role, content, blocks) VALUES
  ('100112', '100111', '100001', 'user', 'Fixture source question', NULL),
  ('100113', '100111', '100001', 'assistant', 'The synthetic campus archive opens at noon.', '[
      {"kind":"tool","name":"search_knowledge","status":"success","result":"private fixture tool detail",
       "sources":[{"docId":"100114","docName":"Synthetic campus archive","excerpt":"The fixture opens at noon.","sourceType":"file"}]}
  ]'::jsonb);
