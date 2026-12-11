"""
MinerU 是一个文档解析工具
在这个客服项目里，它负责把 PDF 里的政策正文、标题和表格提取出来，整理成 Markdown
交给你已经写好的知识库入库流程
"""
import httpx
from io import BytesIO
from app.core.config import settings
#`BytesIO(zip_bytes)` 把字节包成一个可读取、可定位的内存文件，供 ZipFile 访问
from pathlib import PurePosixPath
#路径类`PurePosixPath("result/full.md").name` 返回 "full.md"。它在这里仅处理路径字符串
from zipfile import ZipFile
#`ZipFile(BytesIO(zip_bytes), "r")` 以读取模式打开 ZIP

class MinerUService:
    #为调用 MinerU API 准备 HTTP 请求头
    def _api_headers(self) -> dict[str, str]:
        key = settings.mineru_api_key
        if not key:
            raise RuntimeError("MinerU API key is not configured")

        return {
            "Authorization": f"Bearer {key}",#把 Key 按 Bearer <key> 的格式传给 MinerU，用于验证请求身份
            "Content-Type": "application/json",#告诉 MinerU，这次请求的正文是 JSON
            "Accept": "*/*",#	告诉 MinerU，客户端可以接收任意媒体类型的响应。
        }

    #把文档地址和解析选项发给 MinerU，创建一个解析任务，然后返回 MinerU 的响应字典
    async def create_parse_task(
        self,
        file_url: str,
        data_id: str | None = None,
        page_ranges: str | None = None,
        *,
        model_version: str | None = None,
        language: str | None = None,
    ) -> dict:
        payload = {
            "url": file_url,
            "model_version": model_version or settings.mineru_model_version,
            "language": language or settings.mineru_language,
            "enable_formula": settings.mineru_enable_formula,
            "enable_table": settings.mineru_enable_table,
            "is_ocr": settings.mineru_is_ocr,
        }
        if data_id:
            payload["data_id"] = data_id
        if page_ranges:
            payload["page_ranges"] = page_ranges

        base_url = settings.mineru_base_url.rstrip("/")#去掉基础地址末尾的斜杠
        headers = self._api_headers()
        #`POST` 用来创建解析任务
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                f"{base_url}/extract/task",
                headers=headers,
                json=payload,
            )

        if not response.is_success:
            raise RuntimeError(
                f"MinerU create parse task failed: status_code={response.status_code}"
            )

        result = response.json()
        #code 是 响应正文里的 MinerU 业务状态码
        if not isinstance(result, dict) or result.get("code") != 0:
            raise RuntimeError("MinerU create parse task failed: API rejected the request")

        return result

    #用已有的 task_id 向 MinerU 查询一次文档解析任务的当前状态
    #task_id 是 MinerU 创建解析任务时生成的
    async def get_parse_task(self, task_id: str) -> dict:
        base_url = settings.mineru_base_url.rstrip("/")
        headers = self._api_headers()
        
        #`GET` 用来查询已有任务
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.get(
                f"{base_url}/extract/task/{task_id}",
                headers=headers,
            )

        if not response.is_success:
            raise RuntimeError(
                f"MinerU get parse task failed: status_code={response.status_code}"
            )

        result = response.json()
        if not isinstance(result, dict) or result.get("code") != 0:
            raise RuntimeError("MinerU get parse task failed: API rejected the request")

        return result

    #从压缩文件中提取md文件
    def _extract_markdown_from_zip(self, zip_bytes: bytes) -> str:
        with ZipFile(BytesIO(zip_bytes), "r") as archive:
            #archive.infolist() 会列出 ZIP 压缩包里的所有条目，并返回每个条目的详细信息
            markdown_entries = [
                entry
                for entry in archive.infolist()
                #挑出 Markdown 文件
                if not entry.is_dir() and entry.filename.endswith(".md")
            ]
            if not markdown_entries:
                raise RuntimeError("MinerU result markdown file not found")
            #优先选文件名为 full.md 的条目，找不到时就用列表里的第一个
            selected = markdown_entries[0]
            for entry in markdown_entries:
                if PurePosixPath(entry.filename).name == "full.md":
                    selected = entry
                    break
            #读回文件字节，`.decode("utf-8")` 把它转成 Python 字符串
            markdown = archive.read(selected).decode("utf-8")
        if not markdown.strip(): #去掉首尾为""，表示False，即如果字符串只有空格或换行或制表符
            raise RuntimeError("MinerU result markdown content is empty")

        return markdown

    #下载提取md
    async def download_and_extract_markdown(self, full_zip_url: str) -> str:
        #`httpx.AsyncClient`创建异步客户端，超时参数以秒计
        async with httpx.AsyncClient(timeout=60) as client:
            #发送 GET 请求并取得响应对象
            response = await client.get(full_zip_url)

        if not response.is_success:
            raise RuntimeError(
                f"Download MinerU result failed: status_code={response.status_code}"
            )

        return self._extract_markdown_from_zip(response.content)