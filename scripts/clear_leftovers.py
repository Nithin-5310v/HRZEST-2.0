"""One-off: clear my diagnostic leftovers from att_master.siem_events."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))
os.environ["DB_NAME"] = "att_test"

import psycopg2  # noqa: E402

conn = psycopg2.connect(host=os.environ["DB_HOST"], user=os.environ["DB_USER"],
                        password=os.environ.get("DB_PASS", ""), dbname="att_test")
cur = conn.cursor()
cur.execute("DELETE FROM att_master.siem_events")
cur.execute("DELETE FROM public.detection_state WHERE rule LIKE 'siem%'")
conn.commit()
print("cleared siem leftovers")
