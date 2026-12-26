local state = redis.call('HGET', KEYS[1], 'state')
if state == false then return {'missing'} end
if state == 'settled' then
  return cjson.decode(redis.call('HGET', KEYS[1], 'result'))
end
if state ~= 'held' then return {state} end
local id, actual, has_lease = ARGV[1], tonumber(ARGV[2]), ARGV[3] == '1'
local policies = cjson.decode(ARGV[4])
local reserved = tonumber(redis.call('HGET', KEYS[1], 'amount'))
if has_lease then redis.call('ZREM', KEYS[2], id) end
if actual < 0 then
  redis.call('HSET', KEYS[1], 'state', 'pending_usage')
  return {'pending_usage'}
end
local result = {'settled'}
for i, policy in ipairs(policies) do
  local key = KEYS[i + 4]
  if redis.call('EXISTS', key) == 1 then
    redis.call('HINCRBY', key, 'used', string.format('%.0f', actual - reserved))
    redis.call('HINCRBY', key, 'settled', ARGV[2])
    local soft = tonumber(policy.soft)
    if soft > 0 and tonumber(redis.call('HGET', key, 'settled')) >= soft and redis.call('HSETNX', key, 'alerted', 1) == 1 then
      table.insert(result, policy.id)
    end
  end
end
redis.call('HSET', KEYS[1], 'state', 'settled', 'result', cjson.encode(result))
return result
