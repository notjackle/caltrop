-- promote_due.lua: move due delayed retries back onto the stream. Atomic, so two workers running
-- it at the same moment cannot both re-add the same id.
-- KEYS: 1 caltrop:runs:delayed  2 caltrop:runs
-- ARGV: 1 now_ms  2 limit
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[2]))
for _, id in ipairs(due) do
  redis.call('ZREM', KEYS[1], id)
  redis.call('XADD', KEYS[2], '*', 'id', id)
end
return #due
