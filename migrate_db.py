import os
import sqlite3
import psycopg

SOURCE = "instance/college_notes.db"

if not os.environ.get("DATABASE_URL"):
    raise RuntimeError("DATABASE_URL is not configured")

sqlite_db = sqlite3.connect(SOURCE)
sqlite_db.row_factory = sqlite3.Row

users = sqlite_db.execute(
    "SELECT id, username, email, password FROM users"
).fetchall()

notes = sqlite_db.execute(
    "SELECT id, title, subject, filename, user_id FROM notes"
).fetchall()

with psycopg.connect(os.environ["DATABASE_URL"]) as pg:
    with pg.transaction():
        user_count = pg.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0]

        note_count = pg.execute(
            "SELECT COUNT(*) FROM notes"
        ).fetchone()[0]

        if user_count != 0 or note_count != 0:
            raise RuntimeError(
                "Target database is not empty. Migration stopped."
            )

        pg.cursor().executemany(
            """
            INSERT INTO users (id, username, email, password)
            VALUES (%s, %s, %s, %s)
            """,
            [
                (u["id"], u["username"], u["email"], u["password"])
                for u in users
            ]
        )

        pg.cursor().executemany(
            """
            INSERT INTO notes (id, title, subject, filename, user_id)
            VALUES (%s, %s, %s, %s, %s)
            """,
            [
                (n["id"], n["title"], n["subject"], n["filename"], n["user_id"])
                for n in notes
            ]
        )

        for table in ("users", "notes"):
            pg.execute(
                f"""
                SELECT setval(
                    pg_get_serial_sequence('{table}', 'id'),
                    COALESCE((SELECT MAX(id) FROM {table}), 1),
                    EXISTS(SELECT 1 FROM {table})
                )
                """
            )

        print("Users migrated:", len(users))
        print("Notes migrated:", len(notes))

sqlite_db.close()
print("Migration completed successfully.")
