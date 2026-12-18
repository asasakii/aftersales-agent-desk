from verify import Model
import asyncio,os,json,hashlib,httpx
from uuid import uuid4
from types import SimpleNamespace
from fastapi import FastAPI
from app.api.v1 import support as api, chat
from app.api.v1.router import api_router
from app.agents import support_graph
from app.core.database import engine,AsyncSessionLocal
from app.models.base import Base
from sqlalchemy import select,func

async def main():
    # 测试会建表和插入合成订单，只允许连接一次性本地实例。
    if (engine.url.host, engine.url.port, engine.url.database) != ('127.0.0.1',33989,'review_test'):
        raise RuntimeError('Use an isolated review_test database on 127.0.0.1:33989')
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal.begin() as db:
        db.add(api.Order(order_no="ORD1",user_id="alice",platform="demo",country="US",currency="USD",total_amount=1,payment_status="paid",fulfillment_status="shipped",logistics_status="lost"))
    class Supply:
        async def check(self,**kw):
            return SimpleNamespace(status='available')
    api._build_agent_context=lambda req:dict(fulfillment_service=Supply())
    support_graph.create_chat_model=lambda **kw: Model(['query_order','check_aftersales','check_resend_inventory'])
    os.environ['SUPPORT_ACCOUNTS']=json.dumps([[role,user,hashlib.sha256(user.encode()).hexdigest()] for role,user in [('customer','alice'),('customer','bob'),('reviewer','admin')]])
    app=FastAPI()
    app.include_router(api_router)
    chat._build_agent_context = api._build_agent_context
    def headers(user):
        return {'Authorization':'Bearer '+user}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test/') as client:
        body=dict(question='请补发1件 SKU: BLACK',order_no='ORD1',review_key=str(uuid4()))
        assert (await client.post('support/messages',headers=headers('bob'),json=body)).status_code==404
        r=await client.post('support/messages',headers=headers('alice'),json=body)
        print(r.text)
        key=r.json()['review']['id']
        stream=await client.post('support/messages/stream',headers=headers('alice'),json=body)
        assert key in stream.text
        # 通过正式聊天会话发起同一请求。检查跨用户、两种响应模式和追问。
        session = await client.post('/chat/sessions',headers=headers('alice'),json={})
        sid = session.json()['data']['session_id']
        message = dict(session_id=sid, content="查 ORD1 请补发1件 SKU: BLACK", review_key=body['review_key'])
        for path in ('messages','messages/stream','agent/messages','agent/messages/stream'):
            url = '/chat/'+path
            assert (await client.post(url,json=message)).status_code == 401
            assert (await client.post(url,json=message,headers=headers('bob'))).status_code == 404
            response = await client.post(url,json=message,headers=headers('alice'))
            assert key in response.text, response.text
        # 没有申请键的追问不能恢复上一轮的审批意图。
        follow = await client.post('/chat/messages',headers=headers('alice'),
                                   json=dict(session_id=sid,content="那这单能补发1件 SKU: BLACK 吗"))
        data = follow.json()['data']
        assert data['order_no']=='ORD1' and data['review'] is None, data

        # 同键修改申请数量应被拒绝，即使库存服务返回可用。
        changed = dict(body, question='请补发2件 SKU: BLACK')
        conflict = await client.post('support/messages',headers=headers('alice'),json=changed)
        assert conflict.status_code == 409, conflict.text
        assert (await client.get('/tickets',headers=headers('alice'))).status_code == 403
        assert (await client.get('/tickets',headers=headers('admin'))).status_code == 200

        async def decision(user,ok):
            return await client.post('support/reviews/'+key,headers=headers(user),json={'approve':ok})
        assert (await decision('alice',True)).status_code==403
        responses=await asyncio.gather(*(decision('admin',True) for _ in range(8)))
        assert len({r.json()['ticket_no'] for r in responses})==1
        body['review_key']=str(uuid4())
        key=(await client.post('support/messages',headers=headers('alice'),json=body)).json()['review']['id']
        assert (await decision('admin',False)).json()['status']=='rejected'
        # 将第三张申请置为已到期，审批和重放都不应产生第二张工单。
        from datetime import datetime
        body['review_key']=str(uuid4())
        key=(await client.post('support/messages',headers=headers('alice'),json=body)).json()['review']['id']
        async with AsyncSessionLocal.begin() as db:
            row=await db.get(api.SupportReview,key)
            row.expires_at=datetime(2020,1,1)
        assert (await decision('admin',True)).json()['status']=='expired'
        async with AsyncSessionLocal() as db:
            for m in [api.Ticket,api.TicketLog]:
                assert await db.scalar(select(func.count()).select_from(m))==1
        print('PASS HTTP, SSE, cross-owner denial, reviewer ACL, 8 approvals, rejection, 1 ticket and log')
    await engine.dispose()
if __name__ == "__main__":
    asyncio.run(main())
