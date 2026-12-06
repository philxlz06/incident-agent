import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://shop:shop@localhost:5434/shop")
pool = AsyncConnectionPool(DATABASE_URL, open=False)

@asynccontextmanager
async def lifespan(app):
    await pool.open()
    yield
    await pool.close()

app = FastAPI(lifespan=lifespan)

class OrderIn(BaseModel):
    product_id: int
    quantity: int = Field(gt=0)          # same rule as your CHECK in schema.sql

@app.get("/health")
async def health():
    async with pool.connection() as conn:
        await conn.execute("SELECT 1")
    return {"status": "ok"}

@app.get("/products")
async def list_products():
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id, name, price_cents, stock FROM products ORDER BY id")
        rows = await cur.fetchall()
    return [{"id": r[0], "name": r[1], "price_cents": r[2], "stock": r[3]} for r in rows]

@app.post("/orders", status_code=201)
async def create_order(order: OrderIn):
    async with pool.connection() as conn:
        async with conn.transaction():
            cur = await conn.execute(
                "UPDATE products SET stock = stock - %s "
                "WHERE id = %s AND stock>=%s RETURNING price_cents",       # only if there's enough stock
                (order.quantity, order.product_id, order.quantity),
            )
            row = await cur.fetchone()
            if row is None:
                raise HTTPException(status_code=409, detail="unknown product or not enough stock")
            cur = await conn.execute(
                "INSERT INTO orders (product_id, quantity) VALUES (%s, %s) RETURNING id",
                (order.product_id, order.quantity),
            )
            order_id = (await cur.fetchone())[0]
    return {"order_id": order_id, "total_cents": row[0] * order.quantity}