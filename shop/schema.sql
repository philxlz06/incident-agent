CREATE TABLE products (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    stock INTEGER NOT NULL CHECK (stock >= 0)
);

CREATE TABLE orders (
    id SERIAL PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),     -- which table/column does an order point to?
    quantity INTEGER NOT NULL CHECK (quantity>0),          -- what quantity should never be allowed?
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO products (name, price_cents, stock) VALUES
    ('Mechanical keyboard', 8999, 50),
    ('USB-C cable', 1299, 200),
    ('Laptop stand', 3499, 75);