-- submit.lua: create the run record only if it is absent (deduplication), then enqueue it.
-- KEYS: 1 run:{id}  2 caltrop:runs  3 caltrop:run-index
-- ARGV: 1 id  2 task_id  3 policy  4 model  5 bucket  6 chaos_json  7 now_ms
if redis.call('EXISTS', KEYS[1]) == 1 then
  return {0, redis.call('HGET', KEYS[1], 'state')}
end
redis.call('HSET', KEYS[1], 'id', ARGV[1], 'task_id', ARGV[2], 'policy', ARGV[3], 'model', ARGV[4],
  'bucket', ARGV[5], 'chaos', ARGV[6], 'state', 'queued', 'attempt', 0, 'submitted_ms', ARGV[7])
local msg = redis.call('XADD', KEYS[2], '*', 'id', ARGV[1])
redis.call('ZADD', KEYS[3], ARGV[7], ARGV[1])
return {1, msg}
