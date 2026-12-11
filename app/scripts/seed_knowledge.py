# Python 标准库 pathlib 的路径类，用来取文件名、读取本地 Markdown。
from pathlib import Path

# 第三方 HTTP 客户端模块，用来请求知识库的查询和入库接口。
import httpx


# GET 用这个路径列出已有文档，POST 用同一个路径导入文档。
DOCUMENTS_PATH = "/api/v1/knowledge/documents"

# 固定提交的政策目录地址。括号内相邻的两个字符串会自动拼成一个。
# 后面接上文件名，就得到这一份政策的 GitHub 来源地址。
SOURCE_PREFIX = (
    "https://github.com/Kabuda/CustomServiceAgent/blob/"
    "ce3a76deb20dd7facdb110a178ab11feb42c378f/app/data/knowledge/"
)


def list_documents_by_source(client: httpx.Client) -> dict:
    # 保存「来源地址 → 已入库文档信息」，导入时可以按地址直接查找。
    existing = {}

    # offset 表示跳过多少条。第一页从第 0 条开始，每页最多请求 100 条。
    offset = 0
    limit = 100

    while True:
        # params 会变成 URL 查询参数，例如 ?limit=100&offset=0。
        response = client.get(
            DOCUMENTS_PATH, params={"limit": limit, "offset": offset}
        )

        # HTTP 请求失败时立即抛出异常。通过后，再取响应里的文档列表。
        response.raise_for_status()
        documents = response.json()["data"]

        # 遍历本页已有文档。只有来源地址有值的记录才放进查找表。
        for document in documents:
            if document["source_uri"]:
                # 第一次遇到某个地址时存进去。遇到同一个地址时保留先存的那条。
                existing.setdefault(document["source_uri"], document)

        # 这一页不足 limit 条，说明已经读到了最后一页。
        # 如果上一页刚好满 100 条，会再请求下一页，收到空列表后结束。
        if len(documents) < limit:
            return existing

        # 第一页查完后，offset 从 0 变成 100，从下一批文档继续查。
        offset += limit


def import_policy_files(client: httpx.Client, paths: list[Path]) -> dict[str, int]:
    # 先查询一次数据库里已有的文档，后面处理每份文件时复用这张查找表。
    existing = list_documents_by_source(client)

    # 分别统计本次新建了几份文档、复用了几份已有文档。
    counts = {"created": 0, "reused": 0}

    # paths 里的每一项都是一份本地 Markdown 的路径。
    for path in paths:
        # path.name 只取文件名，例如 12_payment_refund_timeline_policy.md。
        # 拼出的 GitHub 地址用于识别和记录这份政策的来源。
        source_uri = SOURCE_PREFIX + path.name

        # 查找这个来源是否已入库。字典里没有对应键时，get() 返回 None。
        document = existing.get(source_uri)

        if document is not None:
            # 只有文档状态和索引状态都为 active，才把已有记录算作可复用。
            if document["status"] != "active" or document["index_status"] != "active":
                # 来源已经存在但当前不可用，带上文档编号报错，便于定位。
                raise RuntimeError(
                    f"{path.name} already exists but is not ready: {document['document_id']}"
                )

            counts["reused"] += 1

            # 当前文件已经有可用文档，直接开始处理下一份文件。
            continue

        # 查找表中没有这个来源，读取本地 Markdown 的完整正文。
        content = path.read_text(encoding="utf-8")

        # 把正文按行拆开，取第一行作为标题。
        # 例如 "# 支付方式与退款到账政策" 会变成 "支付方式与退款到账政策"。
        # 这里按政策文件的格式约定处理，要求文件有内容且第一行是标题。
        title = content.splitlines()[0].removeprefix("# ").strip()

        # 把本地读出的正文交给入库接口，由后端完成切分和建立索引。
        # source_uri 随请求保存，下一次运行脚本时还能用同一个地址找到它。
        response = client.post(
            DOCUMENTS_PATH,
            json={
                "title": title,
                "content": content,
                "source_type": "manual",
                "source_uri": source_uri,
            },
        )

        # 先检查 HTTP 状态，再从响应的 data 中取出新文档信息。
        response.raise_for_status()
        document = response.json()["data"]

        # HTTP 请求成功后，再确认索引已经可用，而且至少产生了一条切片。
        if document["index_status"] != "active" or document["chunk_count"] <= 0:
            raise RuntimeError(f"Indexing did not complete: {path.name}")

        # 更新本次运行的查找表。若 paths 后面又遇到同一来源，就能直接复用。
        existing[source_uri] = document

        # 确认入库状态和切片数量后，才把这份政策计入 created。
        counts["created"] += 1

        # 打印本地文件名和入库后的文档编号，方便以后回查。
        print(f"{path.name}: {document['document_id']}")

    # 所有文件处理完后，返回本次新建和复用的数量。
    return counts