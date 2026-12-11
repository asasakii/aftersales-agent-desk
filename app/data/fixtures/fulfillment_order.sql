-- 为独立测试库准备一笔已支付、已发货但物流丢失的合成订单。
-- 使用与模拟 OMS 一致的订单号，方便把本地订单状态和 OMS 商品明细串起来。
INSERT INTO orders (
    order_no,
    user_id,
    platform,
    country,
    currency,
    total_amount,
    payment_status,
    fulfillment_status,
    logistics_status,
    shipped_at,
    delivered_at
)
VALUES (
    -- 合成身份、店铺渠道和订单金额。
    'ORDER900001',
    'USER-FULFILLMENT-TEST',
    'independent_site',
    'DE',
    'EUR',
    19.90,

    -- 已支付、已履约发货、物流丢失，用于触发补发人工审核。
    'paid',
    'fulfilled',
    'lost',

    -- 发货时间固定，签收时间留空，符合发货后丢件的场景。
    '2026-01-15 10:00:00',
    NULL
);