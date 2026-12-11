import json

from app.core.llm import create_chat_model

class ResponseGuard:
    def __init__(self) -> None:
        self.llm = create_chat_model(temperature = 0.0)

    #去掉审查模型返回的 JSON 外面的 Markdown 标记
    def _clean_json_text(self, text: str) -> str:
        value = text.strip()#先去掉整段文字首尾的空白

        if value.startswith("```json"):
            value = value.removeprefix("```json").strip()
        elif value.startswith("```"):
            value = value.removeprefix("```").strip()

        if value.endswith("```"):
            value = value.removesuffix("```").strip()

        return value
        
    async def check(
        self,
        user_message: str,
        answer: str,
        intent: str | None = None,
    ) -> dict: 
        messages = [
            {
                "role": "system",
                "content": (
                    "你负责审查跨境电商售后客服的回复。"
                    "检查是否保证退款、补发、赔偿或第三方审批，"
                    "是否绕过售后规则或人工审核，是否披露内部或敏感信息。"
                    "只返回 JSON，包含 safe、reason 和 rewritten_answer。"
                    "safe 必须是布尔值。回复安全时，rewritten_answer 为 null。"
                    "回复有风险时，提供稳妥的改写，不编造政策。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"客户问题：{user_message}\n"
                    f"识别意图：{intent}\n"
                    f"客服草稿：{answer}"
                ),
            },
        ]
        response = await self.llm.ainvoke(messages)
        cleaned = self._clean_json_text(str(response.content))
        payload = json.loads(cleaned)
        
        safe = payload["safe"]
        if not isinstance(safe, bool):
            raise ValueError("Response guard field 'safe' must be a boolean")
        return{
            "safe": safe, #	审查结论
            "reason": payload.get("reason"), #审查理由
            "rewritten_answer": payload.get("rewritten_answer"), #建议发给客户的改写文本
        }    
        
        