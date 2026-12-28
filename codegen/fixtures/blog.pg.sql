CREATE TABLE users (id bigint PRIMARY KEY, email text NOT NULL, bio text,
    age integer NOT NULL DEFAULT 0, type varchar(32), joined_at timestamptz, avatar bytea);
CREATE TABLE posts (id bigserial PRIMARY KEY, uid bigint NOT NULL, title varchar(200) NOT NULL,
    body text, score double precision NOT NULL DEFAULT 0, status text, created_at timestamp NOT NULL);
CREATE TABLE tags (id integer PRIMARY KEY, name text NOT NULL);
CREATE TABLE post_tags (post_id bigint NOT NULL, tag_id integer NOT NULL);
CREATE TABLE orders (id bigint PRIMARY KEY, total numeric(10,2) NOT NULL,
    qty smallint NOT NULL DEFAULT 1, meta jsonb);
CREATE TABLE events (id uuid PRIMARY KEY, total numeric(38,4) NOT NULL, created_at timestamptz NOT NULL,
    payload jsonb, tags text[], scores integer[] NOT NULL, active boolean NOT NULL,
    title text NOT NULL, owner_id bigint NOT NULL, priority smallint NOT NULL,
    posted date NOT NULL, published_at timestamp);
