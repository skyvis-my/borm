CREATE TABLE users (id bigint PRIMARY KEY, email text NOT NULL, note text);
CREATE TABLE posts (id bigint PRIMARY KEY, author_id bigint NOT NULL REFERENCES users,
    editor_id bigint REFERENCES users ON DELETE SET NULL, title text NOT NULL);
CREATE TABLE tags (id integer PRIMARY KEY, label text NOT NULL);
CREATE TABLE post_tags (post_id bigint REFERENCES posts, tag_id integer REFERENCES tags,
    weight double precision NOT NULL DEFAULT 1, PRIMARY KEY (post_id, tag_id));
CREATE TABLE notes (slug varchar(64) PRIMARY KEY, owner bigint NOT NULL REFERENCES users,
    pinned_by text, tenant bigint NOT NULL);
