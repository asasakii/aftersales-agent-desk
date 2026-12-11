from contextvars import ContextVar

#A和B用的同一个上下文对象，但存取进去的值是分开的
trace_id_context:ContextVar[str|None] = ContextVar("trace_id", default=None)

#读取追踪编号
def get_trace_id() -> str|None:
    return trace_id_context.get()