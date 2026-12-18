import asyncio
from langchain_core.messages import AIMessage,ToolMessage
from app.api.v1.support import router
from app.agents.support_graph import run_turn
from app.agents import support_tools as t
from types import SimpleNamespace

# 使用可控的订单对象和模型输出，MCP 协议、工具注册、调用与 LangGraph 都走真实代码。
async def fake_order(user,number):
    return SimpleNamespace(payment_status='paid',fulfillment_status='shipped',logistics_status='lost')

class Model:
    def __init__(self, names):
        self.names=iter(names)
    def bind_tools(self,tools,**kwargs):
        return self
    async def ainvoke(self,messages):
        if len(messages)>2:
            assert isinstance(messages[-1],ToolMessage)
        name=next(self.names,None)
        args={'user_id':'forged'} if name=='fake' else {}
        return AIMessage(content='',tool_calls=[dict(name='query_order' if name=='fake' else name,args=args,id=str(len(messages)))] if name else [])

async def main():
    t.owned_order=fake_order
    for steps,status in [(['query_order','check_aftersales'],'complete'),(['fake'],'invalid_args'),(['query_order','query_order'],'invalid_call'),(['check_resend_inventory'],'invalid_call')]:
        result=await run_turn(t.build_tools('alice','A',None,None),'A',None,'测试',Model(steps))
        print(result['stop'], result['actions'])
        assert result['stop']==status
if __name__=="__main__": asyncio.run(main())
