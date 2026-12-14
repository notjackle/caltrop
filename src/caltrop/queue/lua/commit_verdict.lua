-- commit_verdict.lua: store the verdict if none exists yet, mark the run done, ack the grade message.
-- A crashed grader's message is reclaimed and graded again; this keeps exactly one verdict.
-- KEYS: 1 verdict:{id}  2 run:{id}  3 caltrop:grade
-- ARGV: 1 verdict_json  2 msg_id  3 group  4 attempt  5 label  6 now_ms
local created = 0
if redis.call('EXISTS', KEYS[1]) == 0 then
  redis.call('SET', KEYS[1], ARGV[1])
  redis.call('HSET', KEYS[2], 'state', 'done', 'label', ARGV[5], 'graded_attempt', ARGV[4], 'done_ms', ARGV[6])
  created = 1
end
redis.call('XACK', KEYS[3], ARGV[3], ARGV[2])
return created
