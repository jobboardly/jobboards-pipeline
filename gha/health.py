#!/usr/bin/env python3
"""After upload: write health_issue.md when any board got 0 jobs on each of the last 3 run dates in run_log.csv.
Usage: python gha/health.py"""
import os,csv,collections
BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOARDS=["seattletechjobs.com","newyorktechjobs.com","latechjobs.com","houstonjobboard.com","sanfranciscojobboard.com","medicaljobboard.com",
 "remote.biz","softwareengineeringjobs.com","programmingjobboard.com","businessjobboard.com","find.work"]
rows=list(csv.DictReader(open(f"{BASE}/run_log.csv"))) if os.path.exists(f"{BASE}/run_log.csv") else []
dates=sorted({r["date"] for r in rows})[-3:]
per=collections.defaultdict(int)
for r in rows:
  if r["date"] in dates:
    try: per[(r["board"],r["date"])]+=int(r["count"] or 0)
    except ValueError: pass
bad=[b for b in BOARDS if len(dates)==3 and all(per[(b,d)]==0 for d in dates)]
if bad:
  open(f"{BASE}/health_issue.md","w").write(f"These boards got 0 new jobs on each of the last 3 runs ({', '.join(dates)}): {', '.join(bad)}.\n"
    "Check the board filters in build.py / boards.json, the sources for that niche, and the WhatJobs queries.\n")
print("zero-3-days:",bad or "none")
