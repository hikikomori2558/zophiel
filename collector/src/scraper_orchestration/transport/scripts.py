"""Lua-скрипты, которыми я делаю Redis-переходы атомарными."""

from __future__ import annotations

SCHEDULE_RETRY_SCRIPT = """
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[2])
local maxlen = tonumber(ARGV[7])
if maxlen and maxlen > 0 then
  if ARGV[8] == 'true' then
    redis.call('XADD', KEYS[2], 'MAXLEN', '~', maxlen, '*', 'payload', ARGV[3], 'retry', 'true')
  else
    redis.call('XADD', KEYS[2], 'MAXLEN', maxlen, '*', 'payload', ARGV[3], 'retry', 'true')
  end
else
  redis.call('XADD', KEYS[2], '*', 'payload', ARGV[3], 'retry', 'true')
end
local acked = redis.call('XACK', KEYS[3], ARGV[4], ARGV[5])
if KEYS[4] ~= '' then
  redis.call('SREM', KEYS[4], ARGV[6])
end
return acked
"""

DEFER_TASK_SCRIPT = """
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[2])
local acked = redis.call('XACK', KEYS[2], ARGV[3], ARGV[4])
if KEYS[3] ~= '' then
  redis.call('SREM', KEYS[3], ARGV[5])
end
return acked
"""

MOVE_TO_STREAM_AND_ACK_SCRIPT = """
local maxlen = tonumber(ARGV[5])
if maxlen and maxlen > 0 then
  if ARGV[6] == 'true' then
    redis.call('XADD', KEYS[1], 'MAXLEN', '~', maxlen, '*', 'payload', ARGV[1])
  else
    redis.call('XADD', KEYS[1], 'MAXLEN', maxlen, '*', 'payload', ARGV[1])
  end
else
  redis.call('XADD', KEYS[1], '*', 'payload', ARGV[1])
end
local acked = redis.call('XACK', KEYS[2], ARGV[2], ARGV[3])
if KEYS[3] ~= '' then
  redis.call('SREM', KEYS[3], ARGV[4])
end
return acked
"""

ACK_AND_REMOVE_DOMAIN_PENDING_SCRIPT = """
local acked = redis.call('XACK', KEYS[1], ARGV[1], ARGV[2])
if KEYS[2] ~= '' then
  redis.call('SREM', KEYS[2], ARGV[3])
end
return acked
"""

ENQUEUE_WITH_DEDUPE_SCRIPT = """
local inserted = redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2], 'NX')
if not inserted then
  return nil
end
local added = redis.pcall('XADD', KEYS[2], '*', 'payload', ARGV[3])
if type(added) == 'table' and added['err'] then
  redis.call('DEL', KEYS[1])
  error(added['err'])
end
if KEYS[3] ~= '' then
  redis.call('SADD', KEYS[3], KEYS[2] .. ':' .. added)
end
return added
"""

ENQUEUE_SCRIPT = """
local added = redis.call('XADD', KEYS[1], '*', 'payload', ARGV[1])
if KEYS[2] ~= '' then
  redis.call('SADD', KEYS[2], KEYS[1] .. ':' .. added)
end
return added
"""

FRONTIER_ENQUEUE_WITH_DEDUPE_SCRIPT = """
local inserted = redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2], 'NX')
if not inserted then
  return nil
end
local added = redis.pcall('ZADD', KEYS[2], ARGV[3], ARGV[4])
if type(added) == 'table' and added['err'] then
  redis.call('DEL', KEYS[1])
  error(added['err'])
end
if KEYS[3] ~= '' then
  redis.call('SADD', KEYS[3], ARGV[5])
end
return ARGV[5]
"""

FRONTIER_POP_DUE_SCRIPT = """
local items = redis.call('ZRANGEBYSCORE', KEYS[1], 0, ARGV[1], 'LIMIT', 0, ARGV[2])
local moved = {}
for _, item in ipairs(items) do
  local removed = redis.call('ZREM', KEYS[1], item)
  if removed == 1 then
    table.insert(moved, item)
  end
end
return moved
"""

PUMP_DUE_RETRY_SCRIPT = """
local items = redis.call('ZRANGEBYSCORE', KEYS[1], 0, ARGV[1], 'LIMIT', 0, ARGV[2])
local moved = {}
for _, item in ipairs(items) do
  local removed = redis.call('ZREM', KEYS[1], item)
  if removed == 1 then
    table.insert(moved, item)
  end
end
return moved
"""

REQUEUE_DLQ_SCRIPT = """
local messages = redis.call('XRANGE', KEYS[1], ARGV[1], ARGV[1], 'COUNT', 1)
if #messages == 0 then
  return nil
end
local fields = messages[1][2]
local payload = nil
for i = 1, #fields, 2 do
  if fields[i] == 'payload' then
    payload = fields[i + 1]
    break
  end
end
if not payload then
  return nil
end
local added = redis.call('XADD', KEYS[2], '*', 'payload', ARGV[2])
if KEYS[3] ~= '' then
  redis.call('SADD', KEYS[3], KEYS[2] .. ':' .. added)
end
if ARGV[3] == 'true' then
  redis.call('XDEL', KEYS[1], ARGV[1])
end
return added
"""

APPROVE_REQUEST_SCRIPT = """
local request_raw = redis.call('GET', KEYS[1])
if not request_raw then
  return 0
end
local request = cjson.decode(request_raw)
if request['request_id'] ~= ARGV[1] or request['state'] ~= 'pending' then
  return -1
end
if redis.call('EXISTS', KEYS[2]) == 1 then
  return -2
end
local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1]) + (tonumber(redis_time[2]) / 1000000)
if tonumber(ARGV[6]) <= now or tonumber(ARGV[7]) <= now then
  return -3
end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[4])
redis.call('SET', KEYS[2], ARGV[3], 'EX', ARGV[5])
return 1
"""

DENY_REQUEST_SCRIPT = """
local request_raw = redis.call('GET', KEYS[1])
if not request_raw then
  return 0
end
local request = cjson.decode(request_raw)
if request['request_id'] ~= ARGV[1] or request['state'] ~= 'pending' then
  return -1
end
local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1]) + (tonumber(redis_time[2]) / 1000000)
if tonumber(ARGV[4]) <= now then
  return -2
end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
"""

BIND_APPROVAL_AND_REQUEUE_SCRIPT = """
local lease_raw = redis.call('GET', KEYS[4])
if not lease_raw then
  return {0, 'approval_not_found'}
end
local lease = cjson.decode(lease_raw)
if lease['approval_id'] ~= ARGV[2] or lease['signature'] ~= ARGV[3] then
  return {0, 'approval_mismatch'}
end
if lease['state'] ~= 'active' then
  return {0, 'approval_not_active'}
end
local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1]) + (tonumber(redis_time[2]) / 1000000)
if tonumber(ARGV[5]) <= now then
  return {0, 'approval_expired'}
end
local messages = redis.call('XRANGE', KEYS[1], ARGV[1], ARGV[1], 'COUNT', 1)
if #messages == 0 then
  return {0, 'challenge_not_found'}
end
local added = redis.call('XADD', KEYS[2], '*', 'payload', ARGV[4])
if KEYS[3] ~= '' then
  redis.call('SADD', KEYS[3], KEYS[2] .. ':' .. added)
end
redis.call('XDEL', KEYS[1], ARGV[1])
lease['state'] = 'bound'
lease['bound_stream_message_id'] = added
redis.call('SET', KEYS[4], cjson.encode(lease), 'KEEPTTL')
return {1, added}
"""

CLAIM_APPROVAL_SCRIPT = """
local lease_raw = redis.call('GET', KEYS[1])
if not lease_raw then
  return {0, 'approval_not_found'}
end
local lease = cjson.decode(lease_raw)
if lease['approval_id'] ~= ARGV[1] or lease['signature'] ~= ARGV[2] then
  return {0, 'approval_mismatch'}
end
if lease['bound_stream_message_id'] ~= ARGV[3] then
  return {0, 'approval_wrong_message'}
end
local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1]) + (tonumber(redis_time[2]) / 1000000)
if tonumber(ARGV[5]) <= now then
  return {0, 'approval_expired'}
end
if lease['state'] == 'consumed' then
  return {1, 'already_consumed_for_message'}
end
if lease['state'] ~= 'bound' then
  return {0, 'approval_not_bound'}
end
lease['state'] = 'consumed'
lease['consumed_at'] = ARGV[4]
redis.call('SET', KEYS[1], cjson.encode(lease), 'KEEPTTL')
return {1, 'consumed'}
"""

REVOKE_APPROVAL_SCRIPT = """
local lease_raw = redis.call('GET', KEYS[1])
if not lease_raw then
  return 0
end
local lease = cjson.decode(lease_raw)
if lease['approval_id'] ~= ARGV[1] or lease['signature'] ~= ARGV[2] then
  return -1
end
if lease['state'] == 'consumed' then
  return -2
end
if lease['state'] == 'revoked' then
  return 1
end
redis.call('SET', KEYS[1], ARGV[3], 'KEEPTTL')
return 1
"""

CIRCUIT_BREAKER_REMAINING_SCRIPT = """
local opened_until = redis.call('GET', KEYS[2])
if not opened_until then
    return 0
end

local redis_time = redis.call('TIME')
local now_us = (tonumber(redis_time[1]) * 1000000) + tonumber(redis_time[2])
local opened_us = tonumber(opened_until)
if opened_us < 100000000000 then
    opened_us = opened_us * 1000000
end

local remaining_us = opened_us - now_us
if remaining_us <= 0 then
    redis.call('DEL', KEYS[1])
    redis.call('DEL', KEYS[2])
    return 0
end
return math.ceil(remaining_us)
"""

CIRCUIT_BREAKER_RECORD_FAILURE_SCRIPT = """
local redis_time = redis.call('TIME')
local now_us = (tonumber(redis_time[1]) * 1000000) + tonumber(redis_time[2])
local opened_until = redis.call('GET', KEYS[2])

if opened_until then
    if tonumber(opened_until) > now_us then
        return 0
    end
    redis.call('DEL', KEYS[1])
    redis.call('DEL', KEYS[2])
end

local failures = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], ARGV[2])
if tonumber(failures) >= tonumber(ARGV[1]) then
    redis.call('SET', KEYS[2], now_us + tonumber(ARGV[3]), 'EX', ARGV[4])
    return 1
end
return 0
"""

DOMAIN_RATE_LIMIT_SCRIPT = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1]) + (tonumber(redis_time[2]) / 1000000)

local data = redis.call('HMGET', key, 'tokens', 'last_refill')
local tokens = tonumber(data[1]) or capacity
local last_refill = tonumber(data[2]) or now

local elapsed = math.max(0, now - last_refill)
tokens = math.min(capacity, tokens + elapsed * refill_rate)

if tokens < cost then
    redis.call('HMSET', key, 'tokens', tokens, 'last_refill', now)
    redis.call('EXPIRE', key, 3600)
    return 0
end

tokens = tokens - cost
redis.call('HMSET', key, 'tokens', tokens, 'last_refill', now)
redis.call('EXPIRE', key, 3600)
return 1
"""
