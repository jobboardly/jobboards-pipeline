#!/usr/bin/env python3
"""After a successful import: python3 mark_posted.py DATE board1 [board2 ...] (or 'all')
Writes posted.json (dedupe) and appends posted_log.csv (board, title, company, apply URL, source id, post date),
which gha/sweep.py reads to remove jobs that closed at the source. Needs out/DATE/rows.json (build.py, Nov 18 2026+)."""
import json,os,sys,csv
B=os.path.dirname(os.path.abspath(__file__));d=sys.argv[1];ids=json.load(open(f"{B}/out/{d}/ids.json"))
rows_p=f"{B}/out/{d}/rows.json"; rows=json.load(open(rows_p)) if os.path.exists(rows_p) else {}
p=f"{B}/posted.json";posted=json.load(open(p)) if os.path.exists(p) else {}
LOG=f"{B}/posted_log.csv"; HDR=["post_date","board","source_id","title","company","apply_url","job_published","post_length","paid","status","closed_date"]
logged=set()
if os.path.exists(LOG):
  logged={(r["board"],r["source_id"]) for r in csv.DictReader(open(LOG))}
new=not os.path.exists(LOG)
with open(LOG,"a",newline="") as f:
  w=csv.writer(f)
  if new: w.writerow(HDR)
  for b in (ids if sys.argv[2:]==["all"] else sys.argv[2:]):
    for i in ids[b]: posted[i]={"board":b,"date":d}
    for r in rows.get(b,[]):
      if (b,r["id"]) in logged: continue
      w.writerow([d,b,r["id"],r["title"],r["company"],r["apply_url"],r.get("published",""),r.get("post_length",""),"1" if r.get("paid") else "0","live",""])
json.dump(posted,open(p,"w"));print(len(posted))
