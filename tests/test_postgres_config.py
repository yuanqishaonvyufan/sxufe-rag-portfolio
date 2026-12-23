from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from src.postgres_store import configured_dsn,conversation_store,StorageError


class PostgresConfigurationTests(TestCase):
    def test_empty_explicit_postgres_secret_never_creates_a_sqlite_fallback(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/'private-dsn.txt';path.write_text('  ',encoding='utf-8')
            fallback=Path(directory)/'fallback.sqlite3'
            with patch.dict('os.environ',{'SXUFE_POSTGRES_DSN_FILE':str(path)}):
                with self.assertRaises(StorageError):conversation_store(fallback)
            self.assertFalse(fallback.exists())

    def test_missing_secret_is_sanitized_before_any_database_connection(self):
        with patch.dict('os.environ',{'SXUFE_POSTGRES_DSN_FILE':'missing-private-config-file'}):
            with self.assertRaises(StorageError) as error:configured_dsn()
            self.assertNotIn('missing-private',str(error.exception))

    def test_valid_secret_is_preserved_and_not_exposed(self):
        with TemporaryDirectory() as directory:
            path=Path(directory)/'private-dsn.txt';path.write_text(' postgres-example ',encoding='utf-8')
            with patch.dict('os.environ',{'SXUFE_POSTGRES_DSN_FILE':str(path)}):
                self.assertEqual(configured_dsn(),'postgres-example')
