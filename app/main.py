from fastapi import FastAPI
app = FastAPI()

#拆开看，`app` 是你的 FastAPI 应用对象，`.get("/health")` 调用它的 get 方法，得到一个用于注册路由的装饰器。`@` 告诉 Python，把这个装饰器应用到下面的 health 函数上。
@app.get("/health")
def health():
    return {"status": "ok"}