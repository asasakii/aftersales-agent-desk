"""milvus是向量数据库，保存政策切片的向量。MinIO 是一个存储服务"""
"""connections.connect() 是 PyMilvus 提供的连接方法。它让你的 Python 程序连上已经运行的 Milvus 服务"""
from pymilvus import Collection, CollectionSchema, DataType, FieldSchema, connections
from pymilvus.orm import utility
#connections 是第三方包 pymilvus 的连接管理对象
#ColletionSchema 类，`Collection(name="knowledge_chunks", using="default")` 通过指定连接打开已有集合。创建新集合时再传 schema=
#CollectionSchema 类，`CollectionSchema(fields=fields)` 把一组字段声明组合成集合结构。
from app.core.config import settings

class MilvusService:
    def __init__(self) -> None:
        self.alias = "default"
        self.collection_name = settings.milvus_collection

    def connect(self) -> None:
        connections.connect(
            alias=self.alias,
            host=settings.milvus_host,
            port=settings.milvus_port,
        )


    """检查 Milvus 集合的 embedding 字段有没有向量索引，缺少时就建一个。"""
    def ensure_index(self, collection: Collection) -> bool:
        if any(index.field_name == "embedding" for index in collection.indexes):
            return False

        collection.create_index(
            field_name="embedding",
            index_params={
                "index_type": "HNSW", # 邻居图
                "metric_type": "COSINE",
                "params": {"M": 16, "efConstruction": 200},
            },
        )
        return True

    def init_collection(self) -> dict:
        self.connect() #链接主机milvus
        #能找到knowledge_chunks吗
        exists = utility.has_collection(self.collection_name, using=self.alias)
        if exists:
            collection = Collection(name=self.collection_name, using=self.alias)
        else:
            fields = [
                FieldSchema(name="id", dtype=DataType.INT64, is_primary=True, auto_id=True),
                FieldSchema(name="chunk_id", dtype=DataType.VARCHAR, max_length=64),
                FieldSchema(name="document_id", dtype=DataType.VARCHAR, max_length=64),
                FieldSchema(name="heading_path", dtype=DataType.VARCHAR, max_length=512),
                FieldSchema(name="content", dtype=DataType.VARCHAR, max_length=4096),
                FieldSchema(
                    name="embedding",
                    dtype=DataType.FLOAT_VECTOR,
                    dim=settings.embedding_dimensions,
                ),
            ]
            #打包成集合结构
            schema = CollectionSchema(
                fields=fields,
                description="Knowledge base chunk vectors",
                enable_dynamic_field=True,
            )
            collection = Collection(
                name=self.collection_name, schema=schema, using=self.alias
            )

        index_created = self.ensure_index(collection)
        collection.load()
        return {
            "collection": self.collection_name,
            "created": not exists,
            "index_created": index_created,
        }
        
    def insert_chunks(self, chunks: list[dict]) -> list[str]:
        if not chunks:
            return []
        self.connect()
        collection = Collection(name=self.collection_name, using = self.alias)
        data = [
            [chunk["chunk_id"] for chunk in chunks],
            [chunk["document_id"] for chunk in chunks],
            [chunk["heading_path"] or "" for chunk in chunks],
            [chunk["content"][:4096] for chunk in chunks],
            [chunk["embedding"] for chunk in chunks],
        ]
        #返回一个 MutationResult 对象。可以把它理解成 Milvus 给这次插入操作的一张回执
        result = collection.insert(data)
        collection.flush()
        #返回 Milvus 生成的字符串主键列表
        return [str(primary_key) for primary_key in result.primary_keys]
        
        
    def search(self, query_embedding: list[float], top_k: int = 5) -> list[dict]:
        self.connect()
        collection = Collection(name=self.collection_name, using = self.alias)
        collection.load()
        search_params = {"metric_type":"COSINE", "params": {"ef": 64}} # ef决定 HNSW 搜索时保留多大的候选列表。
        results = collection.search(
            data = [query_embedding],
            anns_field = "embedding",
            param = search_params,
            limit = top_k,
            output_fields = ["chunk_id", "document_id", "heading_path", "content"],
        )
        if not results:
            return []
        hits: list[dict] = []
        for hit in results[0]:
            hits.append({
                "id": str(hit.id),
                "score": float(hit.score),
                "chunk_id": hit.entity.get("chunk_id"),
                "document_id": hit.entity.get("document_id"),
                "heading_path": hit.entity.get("heading_path") or None,
                "content": hit.entity.get("content"),
            })
        return hits
        
    #按主键删除指定的向量记录
    def delete_by_ids(self, ids: list[str]) -> None:
        if not ids:
            return

        id_values = ",".join(str(int(vector_id)) for vector_id in ids)
        self.connect()
        collection = Collection(name=self.collection_name, using=self.alias)
        collection.delete(expr=f"id in [{id_values}]") #xpr 是 delete() 的参数名，意思是“按什么条件删”
        collection.flush()    

