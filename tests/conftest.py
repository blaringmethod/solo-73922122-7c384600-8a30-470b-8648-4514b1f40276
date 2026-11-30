import os
import tempfile

_tmpdir = tempfile.mkdtemp(prefix="epd-test-")
os.environ["EPD_DB_PATH"] = os.path.join(_tmpdir, "test_epaper.db")
os.environ.setdefault("PYTHONPATH", os.getcwd())
