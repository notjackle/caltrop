-- dead_letter.lua: give up on a run (or an unparseable message).
-- KEYS: 1 run:{id} (or a dummy key for a poison message)  2 caltrop:runs:dlq  3 caltrop:runs
-- ARGV: 1 id  2 reason  3 msg_id  4 group  5 now_ms
local st = redis.call('HGET', KEYS[1], 'state')
if ARGV[1] ~= '' and st and st ~= 'done' then
  redis.call('HSET', KEYS[1], 'state', 'dead', 'dead_reason', ARGV[2], 'dead_ms', ARGV[5])
end
redis.call('XADD', KEYS[2], '*', 'id', ARGV[1], 'reason', ARGV[2], 'msg', ARGV[3])
redis.call('XACK', KEYS[3], ARGV[4], ARGV[3])
return 1
