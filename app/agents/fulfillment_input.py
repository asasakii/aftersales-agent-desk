import re
from dataclasses import dataclass


# 识别补发用语，以及需要排除的明确否定表达。
RESEND_VERB = r"(?:补发|补寄)"
RESEND_PATTERN = re.compile(RESEND_VERB)
NEGATED_RESEND_PATTERN = re.compile(
    rf"(?:不要|不用|不需要|无需|不想|不必|不)\s*{RESEND_VERB}"
)

# 商品标识必须跟在明确的字段名之后，字段名和值之间用冒号或空格隔开。
# 限定首版标识的字符格式，并检查结尾，避免只截取不支持的编码前半段。
LABEL_SEPARATOR = r"(?:\s*[:：]\s*|\s+)"
ITEM_VALUE = (
    r"([A-Z0-9]+(?:[._-][A-Z0-9]+)*)"
    r"(?=$|[\s,，。!?！？;；、]|\.(?=\s|$))"
)
SKU_PATTERN = re.compile(
    rf"\bSKU{LABEL_SEPARATOR}{ITEM_VALUE}",
    re.IGNORECASE | re.ASCII,
)
LINE_ID_PATTERN = re.compile(
    rf"(?:订单行(?:号|ID)?|\bLINE_ID){LABEL_SEPARATOR}{ITEM_VALUE}",
    re.IGNORECASE | re.ASCII,
)

# 一个表达式识别消息里所有以「件」为单位的数量，另一个只识别紧跟「补发」的数量。
# 先识别小数和负数的完整写法，再在转换时拒绝它们，防止误取其中一段。
QUANTITY_WITH_UNIT = r"([+-]?[0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十百千万]+)\s*件"
PIECE_COUNT_PATTERN = re.compile(QUANTITY_WITH_UNIT)
RESEND_QUANTITY_PATTERN = re.compile(rf"{RESEND_VERB}\s*{QUANTITY_WITH_UNIT}")
CHINESE_QUANTITIES = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


# 保存从一轮消息里明确提取到的补发信息，以及是否需要向客户澄清。
@dataclass(frozen=True)
class ResendRequest:
    sku: str | None
    line_id: str | None
    quantity: int | None
    needs_clarification: bool


# 从当前客户消息中提取补发商品和数量，由后续售后节点使用。
def parse_resend_request(message: str) -> ResendRequest | None:
    # 普通查单、退款问题或明确表示不补发时，交回原有对话流程。
    if not RESEND_PATTERN.search(message) or NEGATED_RESEND_PATTERN.search(message):
        return None

    # 对同一个标识的重复提及去重。不同候选同时出现时，留给客户确认。
    skus = set(SKU_PATTERN.findall(message))
    line_ids = set(LINE_ID_PATTERN.findall(message))
    sku = next(iter(skus)) if len(skus) == 1 else None
    line_id = next(iter(line_ids)) if len(line_ids) == 1 else None

    # 首版仅接受一个明确的件数，并要求它直接跟在「补发」或「补寄」后面。
    quantity = None
    count = RESEND_QUANTITY_PATTERN.search(message)
    if count is not None and len(PIECE_COUNT_PATTERN.findall(message)) == 1:
        raw_quantity = count.group(1)

        # 把阿拉伯数字或支持的常见中文件数转换成整数。
        if raw_quantity.isdecimal() and len(raw_quantity) <= 9:
            quantity = int(raw_quantity)
        else:
            quantity = CHINESE_QUANTITIES.get(raw_quantity)

    # 保留已识别的字段，同时告诉后续节点哪些情况必须先澄清。
    return ResendRequest(
        sku=sku,
        line_id=line_id,
        quantity=quantity,
        needs_clarification=(
            len(skus) > 1
            or len(line_ids) > 1
            or (sku is None and line_id is None)
            or quantity is None
            or quantity <= 0
        ),
    )