import sqlite3, sys, glob, os
paths = sys.argv[1:] or [p for p in glob.glob("**/*.db", recursive=True)
                         if "chrome_profile" not in p.lower()]
for p in paths:
    print(p)
    try:
        c = sqlite3.connect("file:" + os.path.abspath(p).replace("\\", "/") + "?mode=ro", uri=True)
        for (name,) in c.execute("select name from sqlite_master where type='table'"):
            n = c.execute(f'select count(*) from "{name}"').fetchone()[0]
            print("   ", name, n, "rows")
        c.close()
    except Exception as e:
        print("    skipped:", e)
