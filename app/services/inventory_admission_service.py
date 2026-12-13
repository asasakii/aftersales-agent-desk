# dataclass 是标准库的装饰器，用来定义主要负责保存数据的类。
from dataclasses import dataclass

# Literal 是类型标注，用来列出某个返回值可能是哪些固定字符串。
from typing import Literal

# quote 会编码字符串里的特殊字符，避免标识中的冒号和 Redis 键的分隔符混淆。
from urllib.parse import quote

# UUID 是标准库的 UUID 类型，这里用来标识一次购买请求。
from uuid import UUID

# Redis 是 redis-py 的异步客户端类型，下面用它的 eval() 执行 Lua。
from redis.asyncio import Redis


# 初始化活动额度有三种结果：成功初始化、已经初始化、活动已结束。
InitializationResult = Literal["initialized", "already_initialized", "window_closed"]

# 请求准入有三种结果：获得名额、额度用完、当前没有可用的活动额度记录。
AdmissionResult = Literal["admitted", "quota_exhausted", "unavailable"]


# 初始化活动额度。检查、写入额度和设置过期时间由 Redis 在一次脚本中执行。
_INITIALIZE_QUOTA_LUA = """
-- Python 传入的第一个 Redis 键，指向这一场活动的额度 Hash。
local key = KEYS[1]

-- ARGV[1] 是初始额度，ARGV[2] 是活动截止时间。
-- 将截止时间转成数字，便于和 Redis 的当前时间比较。
local ends_at = tonumber(ARGV[2])

-- TIME 返回秒和微秒两部分，[1] 取 Unix 秒。
-- 由 Redis 自己判断是否到期，多个调用方都以同一个时钟为准。
if ends_at <= tonumber(redis.call("TIME")[1]) then
    return "window_closed"
end

-- 如果 Hash 已存在，直接返回已有结果。
-- 避免运营端重复初始化，把已扣减的额度又恢复成初始值。
if redis.call("EXISTS", key) == 1 then
    return "already_initialized"
end

-- HSET 在 Hash 中写入 remaining 字段，表示当前还能放行多少个请求。
redis.call("HSET", key, "remaining", ARGV[1])

-- EXPIREAT 用绝对 Unix 时间设置过期点。
-- 到活动截止时，整个 Hash 会过期，其中的余额和请求记录一起失效。
redis.call("EXPIREAT", key, ARGV[2])

-- 交给 Python 的结果，表示活动额度和截止时间已经设置。
return "initialized"
"""


# 为一次请求申请一个活动名额。查重和扣减在同一次 Redis 脚本执行中完成。
# tonumber(...) 把文本转成数字
_ADMIT_ONE_LUA = """
-- 取出这一场活动对应的 Redis 键。
local key = KEYS[1]

-- ARGV[1] 是购买请求的 UUID 字符串。
-- Lua 的 .. 用来拼接字符串，形成例如 request:abc123 的 Hash 字段名。
local request_field = "request:" .. ARGV[1]

-- 先从 Hash 取出剩余额度。键不存在或 remaining 字段缺失时，
-- HGET 在 Lua 中返回 false，可能是活动还没初始化，也可能是已经到期。
local stored_remaining = redis.call("HGET", key, "remaining")
if not stored_remaining then
    return "unavailable"
end

-- 再检查这次请求此前是否已经拿到过名额。
-- 把查重放在余额判断前，才能让已成功的请求在余额归零后仍可重试。
if redis.call("HEXISTS", key, request_field) == 1 then
    return "admitted"
end

-- Redis 取出的字段值先转成 Lua 数字，再校验它属于允许的非负整数范围。
-- math.floor(remaining) 会向下取整，例如 1.5 会变成 1，所以小数会被拒绝。
local remaining = tonumber(stored_remaining)
if not remaining or remaining < 0 or remaining > 2147483647
   or remaining ~= math.floor(remaining) then
    return redis.error_reply("Invalid inventory admission quota")
end

-- 走到这里说明是一个新请求。余额为零时，不能再给它发名额。
if remaining == 0 then
    return "quota_exhausted"
end

-- 用一次 HSET 同时更新两个字段。
-- remaining 减 1，占用一个名额。
-- request:<ID> 置为 "1"，下次收到同一请求时可以识别它已经获准。
-- HSET 更新现有 Hash 的字段，会保留整个键原来的过期时间。
redis.call("HSET", key, "remaining", remaining - 1, request_field, "1")

-- 向 Python 返回准入成功，购买请求可以进入下一阶段。
return "admitted"
"""


# 保存活动额度的查询范围。四个字段共同决定使用哪个 Redis 键。
# frozen=True 让实例创建后不能重新赋值这些字段，避免范围在请求处理中被改动。
@dataclass(frozen=True)
class InventoryAdmissionScope:
    tenant_id: str       # 哪个租户的活动
    campaign_id: str     # 哪一场活动
    warehouse_id: str    # 使用哪个仓库的活动额度
    sku: str             # 使用哪个商品规格的活动额度

    # 将四段业务标识编码成一个 Redis 键，供两个 Lua 脚本共用。
    def redis_key(self) -> str:
        # 固定四段的排列顺序，让初始化和准入始终访问同一个键。
        parts = (self.tenant_id, self.campaign_id, self.warehouse_id, self.sku)

        # 任意一段为空就拒绝生成键，防止把请求写进不完整的活动范围。
        if any(not part for part in parts):
            raise ValueError("Inventory admission identifiers must not be empty")

        # 先分别编码，再用冒号连接。
        # 例如仓库 ID "WH:DE" 会编码为 "WH%3ADE"，
        # 这样键里的冒号仍能清楚地区分租户、活动、仓库和 SKU。
        return "inventory:admission:" + ":".join(
            quote(part, safe="") for part in parts
        )
        
    # Hash tag 与额度键全文相同，两个键在 Redis Cluster 中同槽。
    def stream_key(self) -> str:
        return f"inventory:admission:stream:{{{self.redis_key()}}}"
        

# 活动准备阶段调用。把指定的总额度和截止时间初始化到 Redis。
async def initialize_admission_quota(
    client: Redis,
    scope: InventoryAdmissionScope,
    *,  # 星号后面的 quota 和 ends_at_epoch 必须按参数名传入。
    quota: int,
    ends_at_epoch: int,
) -> InitializationResult:
    # 额度必须是范围内的整数。使用 type(...) is int 也会拒绝 True 和 False。
    # 允许初始化为 0，表示这一活动范围暂时没有可放行的名额。
    if type(quota) is not int or not 0 <= quota <= 2_147_483_647:
        raise ValueError("quota must be an integer between 0 and 2147483647")

    # 截止时间使用 Unix 秒。这里先校验类型和数值范围；
    # 是否已经过期，由 Lua 使用 Redis 的当前时间判断。
    if type(ends_at_epoch) is not int or not 0 < ends_at_epoch <= 253_402_300_799:
        raise ValueError("ends_at_epoch must be a valid positive Unix timestamp in seconds")

    # eval(script, numkeys, *keys_and_args) 中的 1 表示后面第一个值是 Redis 键。
    # scope.redis_key() → Lua 的 KEYS[1]
    # quota            → Lua 的 ARGV[1]
    # ends_at_epoch    → Lua 的 ARGV[2]
    # await 等待 Redis 执行完脚本，并把返回的状态交给调用方。
    return await client.eval(
        _INITIALIZE_QUOTA_LUA, 1, scope.redis_key(), quota, ends_at_epoch
    )#这里的 1 表示接下来的第一个值是 Redis 键


# 为本次购买请求申请一个活动名额。同一个请求重试时沿用原 request_id。
async def admit_one(
    client: Redis,
    scope: InventoryAdmissionScope,
    request_id: UUID,
) -> AdmissionResult:
    # 这里同样传 1 个 Redis 键，即这个活动范围的额度 Hash。
    # request_id.hex 把 UUID 转成不带连字符的字符串，作为 Lua 的 ARGV[1]。
    # Lua 会先检查这个 ID 是否已经获准，再决定是否扣减 remaining。
    return await client.eval(
        _ADMIT_ONE_LUA, 1, scope.redis_key(), request_id.hex
    )
    

# 保存活动准入和 Stream 入队结果。
@dataclass(frozen=True)
class InventoryQueueResult:

    # 只有 queued 表示已经获得消息编号。
    status: Literal[
        "queued",
        "quota_exhausted",
        "unavailable",
        "owner_conflict",
        "purchase_limit",
        "not_started",
        "ended",
    ]

    stream_id: str | None = None


_ENQUEUE_ADMISSION_LUA = """
-- KEYS 是 Python 传入的 Redis 键，Lua 的索引从 1 开始。
-- 第一个键存放名额和请求记录，第二个键存放待处理的购买消息。
local quota_key = KEYS[1]
local stream_key = KEYS[2]

-- ARGV[1] 是请求 ID。相同请求重试时会访问同一个 Hash 字段。
local request_field = "request:" .. ARGV[1]

-- 读取交易服务传入的可信账号编号。
-- 保留原来的内部压测调用方式。
local buyer = ARGV[6] or ""

-- 保存请求归属和账号限购状态。
local owner_field = "owner:" .. ARGV[1]
local buyer_field = "buyer:" .. buyer

if buyer ~= "" then

    -- 使用 Redis 自身的时间判断活动窗口。
    local now = tonumber(redis.call("TIME")[1])

    -- 活动尚未开始。
    if now < tonumber(ARGV[7]) then
        return {"not_started"}
    end

    -- 活动已经结束。
    if now >= tonumber(ARGV[8]) then
        return {"ended"}
    end

    -- 校验 Redis 中的活动截止时间是否与服务配置一致。
    if redis.call("EXPIRETIME", quota_key) ~= tonumber(ARGV[8]) then
        return {"unavailable"}
    end
end

-- 未初始化或已过期的额度键无法提供 remaining，直接停止。
local raw_remaining = redis.call("HGET", quota_key, "remaining")
if not raw_remaining then
    return {"unavailable"}
end

-- 旧版准入用 "1" 表示请求已经占过名额。
-- 这里如果读到了 Stream ID，说明这个请求 从下面的stream的lua脚本 已经入队，直接返回原消息编号。请求数量只能是 1
local recorded = redis.call("HGET", quota_key, request_field)

-- 先校验请求是否属于当前用户，再允许重试。
if buyer ~= "" then

    -- 同一个业务请求已经由其他账号提交时，拒绝复用。
    if recorded and redis.call(
        "HGET",
        quota_key,
        owner_field
    ) ~= buyer then
        return {"owner_conflict"}
    end

    -- 查询该用户是否已经成功进入过当前活动队列。
    local previous = redis.call(
        "HGET",
        quota_key,
        buyer_field
    )

    -- 同一账号使用新的请求编号再次抢购时，触发限购。
    if previous and previous ~= ARGV[1] then
        return {"purchase_limit"}
    end

end

if recorded and recorded ~= "1" then
    return {"queued", recorded}
end

-- HGET 读出的是字符串。校验后再进行减法，避免用错误的额度继续入队。
local remaining = tonumber(raw_remaining)
if not remaining or remaining < 0 or remaining > 2147483647
   or remaining ~= math.floor(remaining) then
    return redis.error_reply("ERR Invalid inventory admission quota")
end

-- 只有新请求才需要再占一个名额。
-- recorded == "1" 的请求以前已经占过，即使余量为 0，也可以完成入队。
if not recorded then
    if remaining == 0 then
        return {"quota_exhausted"}
    end
    -- 先改 Lua 里的局部变量，真正的 Redis 余额在后面的 HSET 才更新。
    remaining = remaining - 1
end

-- 写入前确认当前账号可以执行补偿用的 XDEL。
-- "0-0" 只是权限检查时使用的占位消息 ID，这里不会真的删除消息。
if not redis.acl_check_cmd("XDEL", stream_key, "0-0") then
    return redis.error_reply("ERR Missing XDEL permission for inventory Stream")
end

-- 向 Stream 追加购买请求。* 让 Redis 自动生成消息 ID。
-- 本接口每次占用一个活动名额，消息里的购买数量也固定为 1。
-- 如果 XADD 抛错，脚本会停在这里，后面的 HSET 不会执行。
local stream_id = redis.call(
    "XADD", stream_key, "*",
    "request_id", ARGV[1],
    "tenant_id", ARGV[2],
    "campaign_id", ARGV[3],
    "warehouse_id", ARGV[4],
    "sku", ARGV[5],
    "quantity", "1",

    -- 为后续创建 OMS 订单和查询购买归属保留购买者信息。
    "buyer_id", buyer
)

-- 一次 HSET 同时保存余额和消息编号。
-- redis.pcall 会把错误作为返回值交回来，让脚本还有机会清理刚写入的消息。
-- 一次写入两个，一个"remaining" 一个request_field
-- 一次 HSET 写入余额和相关业务记录。
-- 避免出现已经扣减名额却没有记录账号归属的情况。
local saved

if buyer ~= "" then

    saved = redis.pcall(
        "HSET",
        quota_key,

        "remaining", remaining,

        request_field, stream_id,

        owner_field, buyer,

        buyer_field, ARGV[1]
    )

else

    -- 兼容之前不携带登录账号的内部库存压测。
    saved = redis.pcall(
        "HSET",
        quota_key,
        "remaining", remaining,
        request_field, stream_id
    )

end
if type(saved) == "table" and saved.err then
    -- saved成功就是数字，失败就是包含错误的table
    -- Lua 命令报错时，Redis 不会自动撤销前面成功的写入。
    -- 用本次 XADD 返回的 ID 删除刚追加的这条消息，再把原错误返回给调用方。
    redis.call("XDEL", stream_key, stream_id)
    --假设刚才的 XADD 成功了，但是 HSET 因权限等原因失败
    --Stream 中已经存在购买任务
    --Hash 中却没有扣除名额和记录请求
    return saved
end
--扣减quota_key的remaining之前要先写入steam
return {"queued", stream_id}
"""
#在hash的remain-1
#在stream增加一个条目
#Redis Lua 能保证脚本执行期间其他客户端的命令不会插进来，但是脚本出现运行错误时，不会自动回滚此前已经成功执行的写操作。

# 向 Stream 写入一条购买任务，里面有请求 ID、租户、活动、仓库、SKU 和数量。
# 然后把 request:A 存成这条消息的 Stream ID，方便重试时找到它。
# 判断购买请求是否允许进入队列。
# 交易接口需要提供认证账号和活动时间。
# 原有内部压测仍可以使用之前的三个位置参数。
async def admit_and_enqueue(
    client: Redis,
    scope: InventoryAdmissionScope,
    request_id: UUID,
    *,
    buyer_id: str | None = None,
    starts_at: int = 0,
    ends_at: int = 0,
) -> InventoryQueueResult:

    # 如果调用方提供了购买者身份，
    # 必须同时具备合法账号和有效的活动时间范围。
    if buyer_id is not None and (
        not buyer_id.strip()
        or not 0 < starts_at < ends_at
    ):
        raise ValueError(
            "Invalid buyer or campaign window"
        )

    # 在同一个 Redis Lua 脚本中执行身份归属、
    # 活动时间、账号限购、额度判断和消息入队。
    result = await client.eval(
        _ENQUEUE_ADMISSION_LUA,

        # 两个 Redis Key。
        2,

        scope.redis_key(),
        scope.stream_key(),

        # 以下参数依次进入 Lua 的 ARGV。
        request_id.hex,
        scope.tenant_id,
        scope.campaign_id,
        scope.warehouse_id,
        scope.sku,
        buyer_id or "",
        starts_at,
        ends_at,
    )

    # 成功入队时返回消息编号。
    if result[0] == "queued":
        return InventoryQueueResult(
            status="queued",
            stream_id=result[1],
        )

    # 其他结果直接返回对应的业务状态。
    return InventoryQueueResult(
        status=result[0],
    )
# | Python 参数 | Lua 接收位置 |
# |---|---|
# | `scope.redis_key()` | `KEYS[1]` |
# | `scope.stream_key()` | `KEYS[2]` |
# | `request_id.hex` | `ARGV[1]` |
# | `scope.tenant_id` | `ARGV[2]` |
# | `scope.campaign_id` | `ARGV[3]` |
# | `scope.warehouse_id` | `ARGV[4]` |
# | `scope.sku` | `ARGV[5]` |
# | `buyer_id` | `ARGV[6]` |
# | `starts_at` | `ARGV[7]` |
# | `ends_at` | `ARGV[8]` |
