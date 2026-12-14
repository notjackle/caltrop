-- handoff.lua: the run finished and its audit chains verified -> enqueue grading, exactly once.
-- KEYS: 1 run:{id}  2 caltrop:grade  3 caltrop:runs
-- ARGV: 1 id  2 attempt  3 msg_id  4 group  5 heads_json  6 now_ms
if redis.call('HGET', KEYS[1], 'state') ~= 'running' then return 0 end
if tonumber(redis.call('HGET', KEYS[1], 'attempt')) ~= tonumber(ARGV[2]) then return 0 end
redis.call('HSET', KEYS[1], 'state', 'rollout_done', 'heads', ARGV[5], 'handoff_ms', ARGV[6], 'lease_until', 0)
redis.call('XADD', KEYS[2], '*', 'id', ARGV[1], 'att', ARGV[2])
redis.call('XACK', KEYS[3], ARGV[4], ARGV[3])
return 1
