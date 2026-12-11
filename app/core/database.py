from app.core.config import settings
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker #用于创建异步数据库引擎，异步数据库会话工厂
from collections.abc import AsyncGenerator #标注异步生成器，可以暂停之后继续运行并交出值的异步对象
from sqlalchemy.ext.asyncio import  AsyncSession # 会话类型，说明get_db()交出去的对象

#pool_pre_ping=True 检查连接现在还能不能用，pool_pre_ping=True 检查连接现在还能不能用
#负责管理程序与mysql的连接，引擎中有连接池
engine = create_async_engine(settings.database_url,echo=settings.debug,pool_pre_ping=True,pool_recycle=3600)

# 默认class=AsyncSession
#expire_on_commit=False 指定执行 await session.commit() 后，会话保留 ORM 对象上已经加载的字段值，后续可以直接读取它们。
AsyncSessionLocal = async_sessionmaker(bind=engine,expire_on_commit=False)

########################################################
async def get_db() -> AsyncGenerator[AsyncSession,None]:
    async with AsyncSessionLocal() as session:#通过async_sessionmaker的call函数从异步会话工厂中创建一个会话
        yield session
########################################################


