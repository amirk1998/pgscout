CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE SCHEMA shop; CREATE SCHEMA empty_schema; CREATE SCHEMA audit;
CREATE TYPE shop.order_status AS ENUM ('new','paid','shipped');
CREATE DOMAIN shop.positive_int AS int CHECK (VALUE > 0);
CREATE TABLE shop.customers (
  customer_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email varchar(120) NOT NULL UNIQUE,
  name text, balance numeric(10,2) DEFAULT 0 CHECK (balance >= 0),
  created_at timestamptz(3) DEFAULT now(), meta jsonb, loc point,
  name_upper text GENERATED ALWAYS AS (upper(name)) STORED
);
CREATE TABLE shop.products (product_id serial PRIMARY KEY, sku char(8) UNIQUE, price numeric NOT NULL, qty shop.positive_int);
CREATE TABLE shop.orders (
  order_id bigserial, customer_id bigint NOT NULL REFERENCES shop.customers(customer_id) ON DELETE CASCADE,
  status shop.order_status DEFAULT 'new', placed_at date NOT NULL, tags text[],
  PRIMARY KEY (order_id, placed_at)
) PARTITION BY RANGE (placed_at);
CREATE TABLE shop.orders_2025 PARTITION OF shop.orders FOR VALUES FROM ('2025-01-01') TO ('2026-01-01');
CREATE TABLE shop.orders_2026 PARTITION OF shop.orders FOR VALUES FROM ('2026-01-01') TO ('2027-01-01')
  PARTITION BY HASH (order_id);
CREATE TABLE shop.orders_2026_h0 PARTITION OF shop.orders_2026 FOR VALUES WITH (MODULUS 2, REMAINDER 0);
CREATE TABLE shop.orders_2026_h1 PARTITION OF shop.orders_2026 FOR VALUES WITH (MODULUS 2, REMAINDER 1);
CREATE TABLE shop.order_items (order_id bigint, placed_at date, product_id int REFERENCES shop.products, qty int,
  FOREIGN KEY (order_id, placed_at) REFERENCES shop.orders(order_id, placed_at));
CREATE TABLE shop.no_pk_log (msg text, at timestamptz DEFAULT now());
CREATE UNLOGGED TABLE audit.scratch (id int);
CREATE INDEX idx_cust_name ON shop.customers (name);
CREATE INDEX idx_cust_name_dup ON shop.customers (name);
CREATE INDEX idx_cust_lower ON shop.customers (lower(email)) WHERE balance > 0;
CREATE INDEX idx_cust_meta ON shop.customers USING gin (meta);
CREATE INDEX idx_cust_incl ON shop.customers (created_at) INCLUDE (name);
CREATE INDEX idx_orders_cust ON shop.orders (customer_id);
CREATE VIEW shop.v_customers AS SELECT customer_id, email FROM shop.customers;
CREATE MATERIALIZED VIEW shop.mv_totals AS SELECT customer_id, count(*) c FROM shop.orders GROUP BY 1 WITH NO DATA;
CREATE FUNCTION shop.touch() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN NEW.name := trim(NEW.name); RETURN NEW; END $$;
CREATE TRIGGER trg_touch BEFORE INSERT OR UPDATE ON shop.customers FOR EACH ROW EXECUTE FUNCTION shop.touch();
CREATE FUNCTION shop.add(a int, b int) RETURNS int LANGUAGE sql IMMUTABLE AS 'SELECT a+b';
CREATE PROCEDURE shop.noop() LANGUAGE sql AS 'SELECT 1';
CREATE AGGREGATE shop.mysum(int) (sfunc = int4pl, stype = int, initcond = 0);
CREATE SEQUENCE shop.lonely_seq MAXVALUE 100;
SELECT setval('shop.lonely_seq', 40);
ALTER TABLE shop.customers ENABLE ROW LEVEL SECURITY;
CREATE POLICY p1 ON shop.customers USING (true);

INSERT INTO shop.customers(email,name,meta) SELECT 'u'||g||'@x.com', CASE WHEN g%5=0 THEN NULL ELSE 'name '||g END, '{"a":1}' FROM generate_series(1,5000) g;
INSERT INTO shop.products(sku,price,qty) SELECT lpad(g::text,8,'0'), g, g FROM generate_series(1,100) g;
INSERT INTO shop.orders(customer_id,placed_at,status,tags) SELECT (g%5000)+1, date '2025-01-01' + (g%700), 'new', ARRAY['a'] FROM generate_series(1,20000) g;
ANALYZE;
