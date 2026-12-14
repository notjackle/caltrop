-- retry_later.lua: infrastructure failure -> back to queued, re-added after a delay.
-- The attempt count is kept, so the cap still applies across delayed retries.
-- KEYS: 1 run:{id}  2 caltrop:runs:delayed  3 caltrop:runs
-- ARGV: 1 id  2 attempt  3 msg_id  4 due_ms  5 group  6 reason
if redis.call('HGET', KEYS[1], 'state') ~= 'running' then return 0 end
if tonumber(redis.call('HGET', KEYS[1], 'attempt')) ~= tonumber(ARGV[2]) then return 0 end
redis.call('HSET', KEYS[1], 'state', 'queued', 'last_error', ARGV[6], 'lease_until', 0)
redis.call('HINCRBY', KEYS[1], 'infra_failures', 1)
redis.call('ZADD', KEYS[2], ARGV[4], ARGV[1])
redis.call('XACK', KEYS[3], ARGV[5], ARGV[3])
return 1
