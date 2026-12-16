import os
import sqlite3

db = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "data.db")
c = sqlite3.connect(db)
tabs = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
print("db        :", db)
print("tables    :", ", ".join(tabs))
print("videometa :", list(c.execute("SELECT COUNT(*) FROM videometa"))[0][0], "rows")
for t in ("caption_cues", "transcript_segments", "folders"):
    if t in tabs:
        print(f"{t:18}:", list(c.execute(f"SELECT COUNT(*) FROM {t}"))[0][0], "rows")
print("schema    :", list(c.execute("SELECT value FROM schema_meta WHERE key='version'"))[0][0])
rows = list(c.execute("SELECT video_id, title, folder_id, favorite FROM videometa LIMIT 8"))
print("sample    :")
for r in rows:
    print("   ", r)
