import sqlite3, shutil, time
db = r"output\reviews.db"
bak = db + ".bak_" + time.strftime("%Y%m%d_%H%M%S")
shutil.copy2(db, bak)
print("backup:", bak)
c = sqlite3.connect(db)
print("page_log columns:", [r[1] for r in c.execute("pragma table_info(page_log)")])
before = {t: c.execute(f'select count(*) from "{t}"').fetchone()[0] for t in ("reviews","products","progress","runlog","page_log")}
c.execute("delete from page_log")
c.commit()
after = {t: c.execute(f'select count(*) from "{t}"').fetchone()[0] for t in before}
print("before:", before)
print("after: ", after)
c.close()
