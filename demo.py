from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
from test_last_connection import zip_fixture

with TemporaryDirectory() as folder:
    a,b=(Path(folder)/name for name in ("a.zip","b.zip"))
    zip_fixture(a)
    zip_fixture(b,departing="24:13:00")
    subprocess.run([sys.executable, str(Path(__file__).with_name("last_connection.py")),
        "--before",str(a),"--after",str(b),"--before-date","2026-12-07","--after-date",
        "2026-12-08","--origin","a","--destination","b","--not-before","23:45",
        "--arrive-by","25:00","--format","text"],check=True)
