-- start_attempt.lua: decide what to do with a delivered run message, and take the lease.
-- The run record's `attempt` field is the ONLY retry counter (Redis delivery counts reset on re-add).
-- KEYS: 1 run:{id}
-- ARGV: 1 worker  2 now_ms  3 lease_ms  4 max_attempts
-- Returns {action, attempt}: run | dead | busy | skip | missing
if redis.call('EXISTS', KEYS[1]) == 0 then
  return {'missing', 0}
end
local state = redis.call('HGET', KEYS[1], 'state')
local attempt = tonumber(redis.call('HGET', KEYS[1], 'attempt') or '0')
local now = tonumber(ARGV[2])
if state == 'running' then
  local lease = tonumber(redis.call('HGET', KEYS[1], 'lease_until') or '0')
  if lease > now then
    return {'busy', attempt}
  end
elseif state ~= 'queued' then
  -- rollout_done, done, dead: the hand-off already happened atomically (or the run is over)
  return {'skip', attempt}
end
attempt = attempt + 1
if attempt > tonumber(ARGV[4]) then
  return {'dead', attempt - 1}
end
redis.call('HSET', KEYS[1], 'state', 'running', 'attempt', attempt, 'worker', ARGV[1],
  'lease_until', now + tonumber(ARGV[3]), 'started_ms_' .. attempt, now)
return {'run', attempt}
