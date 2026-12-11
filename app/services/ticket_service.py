from uuid import uuid4
import logging
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.request_context import get_trace_id
from app.models.ticket import Ticket
from app.models.ticket_log import TicketLog
from app.schemas.ticket import CreateTicketRequest

from sqlalchemy import select

logger = logging.getLogger(__name__)

class TicketService:
    def __init__(self,db:AsyncSession):
        self.db = db
    
    #先筛出待处理工单，再按时间从新到旧排列，跳过前 limit 条
    async def list_tickets(
        self, *, status: str | None, limit: int, offset: int
    ) -> list[Ticket]:
        statement = select(Ticket)
        if status is not None:
            statement = statement.where(Ticket.status == status)

        statement = (
            statement.order_by(Ticket.created_at.desc(), Ticket.id.desc())
            .offset(offset)
            .limit(limit)
        )
        rows = await self.db.scalars(statement)
        return list(rows.all())

    async def create_ticket(self,request: CreateTicketRequest) -> Ticket:
        trace_id = get_trace_id()
        ticket_no = f"TK{uuid4().hex[:16].upper()}"
        ticket = Ticket(
            ticket_no=ticket_no,
            user_id=request.user_id,
            order_no=request.order_no,
            session_id=request.session_id,
            issue_type=request.issue_type,
            title=request.title,
            description=request.description,
            priority=request.priority,
            status="open",
            source=request.source,
            trace_id=trace_id,
        )
        self.db.add(ticket)

        """将待写入的工单发给MySQL，MySQL分配id"""
        await self.db.flush()

        ticket_log = TicketLog(
            ticket_no=ticket.ticket_no,
            action="active",
            from_status=None,
            to_status=ticket.status,
            operator_id=None,
            remark="创建工单",
            trace_id=trace_id,
        )
        self.db.add(ticket_log)

        """
        写入待提交的日志并一起提交事务
        事务就是把几条数据库操作当成一件事来处理        
        """
        await self.db.commit()
        """从数据库重新读取工单字段，例如数据库生成的created_at"""
        await self.db.refresh(ticket)

        logger.info(
            "Create ticket | trace_id=%s | ticket_no=%s | order_no=%s",
            trace_id,
            ticket.ticket_no,
            ticket.order_no,
        )
        return ticket
    
    """
    工单复用查询，就是在新建工单前，先查同一笔订单的同类问题有没有工单正在处理。
    order_no 和 issue_type 是调用方查询的两个字符串
    """
    async def get_open_ticket_by_order_and_issue(self,order_no:str,issue_type:str,) -> Ticket | None:
        stmt = select(Ticket).where(Ticket.order_no == order_no, Ticket.issue_type == issue_type, Ticket.status.in_(["open","in_progress"]))
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()
        
    async def get_or_create_open_ticket(self, request: CreateTicketRequest) -> Ticket:
        ticket, _ = await self.get_or_create_open_ticket_with_status(request)
        return ticket

    async def get_or_create_open_ticket_with_status(
        self, request: CreateTicketRequest
    ) -> tuple[Ticket, str]:
        if request.order_no is not None:
            ticket = await self.get_open_ticket_by_order_and_issue(
                request.order_no, request.issue_type
            )
            if ticket is not None:
                return ticket, "reused"

        ticket = await self.create_ticket(request)
        return ticket, "created"
        
    """按工单号查询的方法"""
    async def get_by_ticket_no(self,ticket_no:str) -> Ticket | None:
        stmt = select(Ticket).where(Ticket.ticket_no == ticket_no)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()
        
    async def update_status(
            self,
            ticket_no:str,
            status:str,
            operator_id:str|None = None,
            remark:str|None = None,
    ) -> Ticket | None:
        ticket = await self.get_by_ticket_no(ticket_no)
        if ticket is None:
            return None
        old_status = ticket.status
        ticket.status = status
        trace_id = get_trace_id()
        ticket_log = TicketLog(
            ticket_no=ticket.ticket_no,
            action="status_change",
            from_status=old_status,
            to_status=status,
            operator_id=operator_id,
            remark=remark,
            trace_id=trace_id,
        )
        self.db.add(ticket_log)
        await self.db.commit()
        await self.db.refresh(ticket)
        return ticket
        
    async def list_logs(self,ticket_no:str) -> list[TicketLog]:
        stmt = select(TicketLog).where(TicketLog.ticket_no==ticket_no).order_by(TicketLog.id.asc()) # ascending
        result = await self.db.execute(stmt)
        return list(result.scalars().all())
        
                