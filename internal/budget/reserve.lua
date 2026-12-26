local id, amount, now, lease = ARGV[1], tonumber(ARGV[2]), tonumber(ARGV[3]), tonumber(ARGV[4])
local check_ledger, concurrency, repeat_limit = ARGV[5] == '1', tonumber(ARGV[6]), tonumber(ARGV[7])
local policies = cjson.decode(ARGV[8])
if check_ledger and redis.call('EXISTS', KEYS[4]) == 0 then
  return 'ledger_unavailable'
end
if redis.call('EXISTS', KEYS[1]) == 1 then
  return 'ok'
end
if concurrency > 0 then
  redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
  if redis.call('ZCARD', KEYS[2]) >= concurrency then return 'run_concurrency' end
end
if repeat_limit > 0 then
  local repeats = tonumber(redis.call('GET', KEYS[3]) or 0)
  if repeats >= repeat_limit then return 'prompt_loop' end
end
local reservation_expires = lease
for i, policy in ipairs(policies) do
  local used = tonumber(redis.call('HGET', KEYS[i + 4], 'used') or 0)
  local hard = tonumber(policy.hard)
  if amount > 9007199254740991 - used then return 'budget_exceeded' end
  if hard > 0 and used + amount > hard then return 'budget_exceeded' end
  reservation_expires = math.max(reservation_expires, policy.expires)
end
for i, policy in ipairs(policies) do
  redis.call('HINCRBY', KEYS[i + 4], 'used', ARGV[2])
  redis.call('PEXPIREAT', KEYS[i + 4], policy.expires)
end
if concurrency > 0 then
  redis.call('ZADD', KEYS[2], lease, id)
  redis.call('PEXPIREAT', KEYS[2], lease)
end
if repeat_limit > 0 then
  redis.call('INCR', KEYS[3])
  redis.call('PEXPIREAT', KEYS[3], now + 86400000)
end
redis.call('HSET', KEYS[1], 'state', 'held', 'amount', ARGV[2])
redis.call('PEXPIREAT', KEYS[1], reservation_expires)
return 'ok'
