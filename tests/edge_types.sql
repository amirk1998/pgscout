CREATE SCHEMA edge;
CREATE TYPE edge.mood AS ENUM ('a','b'); CREATE TYPE edge.pt AS (x int, y int);
CREATE DOMAIN edge.dtext AS varchar(10);
CREATE TABLE edge."Weird Table" ("Col A" varchar(5), j json, x xml, p point, arr int[], e edge.mood, d edge.dtext, r int4range, c edge.pt, b bytea, ts timestamp, i inet, jb jsonb, u uuid, arrj json[]);
INSERT INTO edge."Weird Table" SELECT 'v'||g%3, '{}', '<a/>', point(1,1), ARRAY[g%2], 'a', 'q', int4range(1,2), ROW(1,2)::edge.pt, '\x01', now(), '1.1.1.1', '{}', gen_random_uuid(), ARRAY['{}'::json] FROM generate_series(1,10) g;
