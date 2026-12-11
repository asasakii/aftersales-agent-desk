from elasticsearch import AsyncElasticsearch
"""AsyncElasticsearch(hosts=["http://127.0.0.1:9200"]) 创建一个客户端实例"""
from elasticsearch.helpers import async_bulk
"""await async_bulk(client=self.client, actions=[]) 得到 (0, [])"""
from app.core.config import settings

class ElasticsearchService:
    index_name: str

    def __init__(self) -> None:
        #`basic_auth` 接收 (用户名, 密码) 或 None
        username = settings.elasticsearch_username
        password = settings.elasticsearch_password
        basic_auth = None
        if username is not None and password is not None:
            basic_auth = (username, password)
        self.client = AsyncElasticsearch(
            hosts=[settings.elasticsearch_url],
            basic_auth=basic_auth
        ) #创建一个客户端实例
        self.index_name = settings.elasticsearch_index
        self.analyzer = settings.elasticsearch_analyzer
        
    async def health_check(self) -> dict:
        info = await self.client.info() #可以像字典一样取字段的响应对象
        version_info = info.get("version",{}) #接收键名和默认值
        expected = {
            "connected": True,
            "cluster_name": info["cluster_name"],
            "version": version_info["number"],
            "index": self.index_name,
        }
        return expected
        
    async def close(self) -> None:
        await self.client.close()

    #init_index() 做的是确保 Elasticsearch 里有一个能存放政策切片的索引。
    async def init_index(self) -> dict:
        exists_response = await self.client.indices.exists(index=self.index_name) #客户端里管理索引的一组方法
        #`.body` 取出其中的布尔值
        if exists_response.body:
            result = {
                "index": self.index_name,
                "created": False,
                "analyzer": self.analyzer,
            }
            return result
            
        #Elasticsearch 索引的字段定义。可以把它类比成 MySQL 建表时指定列类型
        mappings = {
            "properties": {
                "chunk_id": {"type": "keyword"}, #完整值
                "heading_path": {"type": "text", "analyzer": self.analyzer}, 
                #由 self.analyzer 指定的分析器处理，生成用于全文检索的词项
                "document_id": {"type": "keyword"},
                "status": {"type": "keyword"},
                "content": {"type": "text", "analyzer": self.analyzer},
                "created_at": {"type": "date"}
            }
        }
        index_settings = {"number_of_shards": 1, "number_of_replicas": 0} # 主分片，副本
        await self.client.indices.create(
            index=self.index_name,
            mappings=mappings,
            settings=index_settings,
        )
        result = {
                "index": self.index_name,
                "created": True,
                "analyzer": self.analyzer,
            }
        return result

    #就是把已经切好的政策段落，批量写进 Elasticsearch。
    async def index_chunks(self, chunks: list[dict]) -> dict:
        actions = []
        for chunk in chunks:
            action = {
                "_op_type": "index", #指定写入操作
                "_index": self.index_name, #指定写的位置
                "_id": chunk["chunk_id"], #让 Elasticsearch 用切片自己的编号来定位记录
                # 真正作为政策切片内容保存的是 "_source" 里的字典
                "_source": {
                    "chunk_id": chunk["chunk_id"],
                    "document_id": chunk["document_id"],
                    "heading_path": chunk.get("heading_path"),
                    "content": chunk["content"],
                    "status": chunk.get("status", "active"),
                    #`.get()` 的第一个参数是要找的键，第二个参数是找不到时使用的默认值。
                },
            }
            actions.append(action)
        success_count, errors = await async_bulk(
            client=self.client,
            actions=actions,
            raise_on_error=False, #`raise_on_error=False` 会把响应里的逐条写入失败收进 errors
        )
        result = {"success_count": success_count, "errors": errors}
        return result #返回成功条数和错误列表

    """
    假设索引里有两份「30天退款窗口」切片，内容一样，一份启用，一份停用。同一句查询能匹配两份内容，但停用的那份应该在筛选时被排除
    """
    #只搜索启用的切片，再按关键词匹配度选出前 top_k 条
    async def search_chunks(self, query: str, top_k: int = 5) -> list[dict]:
        status_filter = {"term": {"status": "active"}}
        #query,fields,type是规定的字段名，^2是指匹配分数乘二
        text_match = {
            "multi_match": { # Elasticsearch 查询类型，名称固定
                "query": query,
                "fields": ["heading_path^2", "content"],
                "type": "best_fields",
            }
        }
        request_query = {
            "bool": {
                "filter": [status_filter],
                "must": [text_match],
            }
        }
        response = await self.client.search(
            index = self.index_name,
            query = request_query,
            size = top_k,
        ) #这里返回的格式决定下面两行的写法
        hits_info = response.get("hits", {})
        raw_hits = hits_info.get("hits", [])
        results = []
        for hit in raw_hits:
            source = hit["_source"]
            result = {
                "chunk_id": source["chunk_id"],
                "score": float(hit["_score"] or 0),
                "document_id": source["document_id"],
                "heading_path": source.get("heading_path"),
                "content": source["content"]
            }
            results.append(result)
        return results