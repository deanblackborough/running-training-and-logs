-- The login: one shared password for the whole app, and the key its cookies are signed with.
--
-- There is at most one row (the CHECK makes a second impossible), because there are no users.
-- `password_hash` is scrypt, never the password (see web/auth.py). `signing_key` is random and is
-- replaced whenever the password is set, which logs every browser out. The row lives in the
-- database on purpose, so that backups and restores carry the login with the data. No row means
-- no password has been set yet, and the app then shows only a page that says how to set one.

CREATE TABLE auth (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash  TEXT NOT NULL,
    signing_key    BLOB NOT NULL CHECK (length(signing_key) >= 32),
    changed_at     TEXT NOT NULL
);
