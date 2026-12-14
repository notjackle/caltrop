-- heartbeat.lua: extend the lease, but only for the attempt this worker owns (fencing).
-- KEYS: 1 run:{id}
-- ARGV: 1 attempt  2 worker  3 now_ms  4 lease_ms
if redis.call('HGET', KEYS[1], 'state') ~= 'running' then return 0 end
if tonumber(redis.call('HGET', KEYS[1], 'attempt')) ~= tonumber(ARGV[1]) then return 0 end
if redis.call('HGET', KEYS[1], 'worker') ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], 'lease_until', tonumber(ARGV[3]) + tonumber(ARGV[4]))
return 1
