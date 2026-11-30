"""Quick database check using the app's own settings (.env). No secrets here."""
from sqlalchemy import text

from app.database.database import driver, engine

print("driver:", driver)
try:
    with engine.connect() as connection:
        row = connection.execute(text("SELECT @@SERVERNAME, DB_NAME()")).one()
        print("Database connected successfully!", tuple(row))
except Exception as error:
    print("Database connection failed:", type(error).__name__, getattr(error, "orig", error))