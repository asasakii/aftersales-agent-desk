from langchain_openai import ChatOpenAI
"""聊天模型客户端类"""

from app.core.config import settings

"""* 表示后面的参数必须按名字传入"""
def create_chat_model(*, temperature: float | None = None) -> ChatOpenAI:
    if temperature is None:
        temperature = settings.llm_temperature
    return ChatOpenAI(
        model=settings.chat_model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        temperature=temperature,
        use_responses_api = False,
        #False → 走 https://api.deepseek.com/chat/completions  对话补全接口
        #True → 走 https://api.deepseek.com/responses
        extra_body={"thinking":{"type":"disabled"}}
    )
    