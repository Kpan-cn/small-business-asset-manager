import datetime
import os
import shutil
import tempfile
import unittest

import app


class AppTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="asset-ledger-test-")
        self.original = (app.DATA_DIR, app.DB_PATH, app.BAK_DIR)
        app.DATA_DIR = self.temp_dir
        app.DB_PATH = os.path.join(self.temp_dir, "assets.db")
        app.BAK_DIR = os.path.join(self.temp_dir, "backups")
        app.init_db()

    def tearDown(self):
        app.DATA_DIR, app.DB_PATH, app.BAK_DIR = self.original
        shutil.rmtree(self.temp_dir)

    def test_database_schema_and_integrity(self):
        with app.db() as connection:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(logs)")}
        self.assertIn("asset_id", columns)

    def test_payload_validation(self):
        valid = app.clean_payload({"name": "显示器", "price": "1999.50",
                                   "purchase_date": "2026-07-15", "status": "在用"})
        self.assertEqual(valid["price"], 1999.50)
        for payload in (
            {"name": "", "status": "在用"},
            {"name": "A", "status": "未知"},
            {"name": "A", "status": "在用", "price": "-1"},
            {"name": "A", "status": "在用", "purchase_date": "2026-99-99"},
        ):
            with self.assertRaises(ValueError):
                app.clean_payload(payload)

    def test_auto_code_ignores_malformed_custom_code(self):
        with app.db() as connection:
            data = app.clean_payload({"name": "测试", "status": "在用"})
            now = app.now()
            app.insert_asset(connection, "ZC%s-ZZZZ" % datetime.date.today().year, data, now)
            self.assertEqual(app.gen_code(connection),
                             "ZC%s-0001" % datetime.date.today().year)

    def test_csv_formula_is_escaped(self):
        self.assertEqual(app.csv_safe("=1+1"), "'=1+1")
        self.assertEqual(app.csv_safe(" normal"), " normal")

    def test_backup_is_valid_and_private(self):
        app.backup_db("test")
        files = os.listdir(app.BAK_DIR)
        self.assertEqual(len(files), 1)
        path = os.path.join(app.BAK_DIR, files[0])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
