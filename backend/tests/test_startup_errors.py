from sqlalchemy.exc import ProgrammingError

from app.db.database import database_error_hint


def test_missing_column_and_table_explain_migration_without_secrets():
    class DatabaseFailure(Exception):
        sqlstate = "42703"
    original = DatabaseFailure("secret database details")
    error = ProgrammingError("secret query", {"password": "secret"}, original)
    assert database_error_hint(error) == "Database schema is outdated. Run: alembic upgrade head"
    original.sqlstate = "42P01"
    assert "alembic upgrade head" in database_error_hint(error)
    original.sqlstate = "42501"
    assert database_error_hint(error) is None
    assert database_error_hint(RuntimeError("secret")) is None
