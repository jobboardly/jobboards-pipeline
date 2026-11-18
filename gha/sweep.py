#!/usr/bin/env python3
"""Daily closed-job sweep. For every job we posted in the last 30 days (posted_log.csv, status "live"), check whether
the source still lists it; for closed ones, find the job in Jobboardly and expire (default) or delete it.
Usage: python gha/sweep.py [--check-only]
Env:  JOBBOARDLY_EMAIL / JOBBOARDLY_PASSWORD
      SWEEP_MODE=expire|delete   (default expire: Jobboardly's "Expire" button; auto-delete-expired is on for all boards)
      SWEEP_CAP=200              max removals per run; more -> sweep_issue.md is written for the workflow to open an issue
      SWEEP_WJ=0|1               check WhatJobs apply links (default 0, see note) 
Note on WhatJobs: paid rows already expire after 14 days. Their apply URLs are WhatJobs click-tracking links
(pub_api__cpl__...), so requesting them from a bot could be counted as a (invalid) click on our publisher account.
The link check is therefore OFF unless SWEEP_WJ=1; when on it only sends HEAD without following redirects.
"""
import os,sys,csv,json,re,datetime as dt,urllib.request,urllib.error,urllib.parse,concurrent.futures as cf
BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG=f"{BASE}/posted_log.csv"; RLOG=f"{BASE}/removals_log.csv"
TODAY=dt.datetime.now(__import__("zoneinfo").ZoneInfo("America/Vancouver")).date()
CAP=int(os.environ.get("SWEEP_CAP","200")); MODE=os.environ.get("SWEEP_MODE","expire")
UA={"User-Agent":"Mozilla/5.0 (AdPlus job pipeline)"}

def get(u):
  return json.load(urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=40))

def live_ids(ats,tok):
  """Return the set of job ids the source lists now, or None when we can't tell (never treat errors as closed)."""
  try:
    if ats=="gh": return {str(j["id"]) for j in get(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs")["jobs"]}
    if ats=="lv": return {j["id"] for j in get(f"https://api.lever.co/v0/postings/{tok}?mode=json")}
    if ats=="ab": return {j["id"] for j in get(f"https://api.ashbyhq.com/posting-api/job-board/{tok}")["jobs"] if j.get("isListed") is not False}
    if ats=="wk": return {j.get("shortcode") for j in get(f"https://apply.workable.com/api/v1/widget/accounts/{tok}")["jobs"]}
    if ats=="sr":
      ids=set(); off=0
      while True:
        d=get(f"https://api.smartrecruiters.com/v1/companies/{tok}/postings?limit=100&offset={off}")
        ids|={str(j["id"]) for j in d.get("content",[])}; off+=100
        if off>=d.get("totalFound",0): return ids
        if off>=3000: return None  # too big to be sure
  except Exception as e:
    print("source check failed",ats,tok,e); return None
  return None

CLOSED_TXT=re.compile(r"no longer (available|accepting)|job (has )?expired|position (has been )?filled|job not found",re.I)
def wj_closed(url):
  try:
    req=urllib.request.Request(url,method="HEAD",headers=UA)
    class NoRedir(urllib.request.HTTPRedirectHandler):
      def redirect_request(self,*a,**k): return None
    urllib.request.build_opener(NoRedir).open(req,timeout=20); return False
  except urllib.error.HTTPError as e:
    return e.code in (404,410)
  except Exception: return False

def find_closed(rows):
  by_src={}
  for r in rows:
    ats,tok,jid=(r["source_id"].split(":",2)+["",""])[:3]
    by_src.setdefault((ats,tok),[]).append((r,jid))
  closed=[]
  srcs=[k for k in by_src if k[0]!="wj"]
  with cf.ThreadPoolExecutor(16) as ex:
    res=dict(zip(srcs,ex.map(lambda k:live_ids(*k),srcs)))
  for k,ids in res.items():
    if ids is None: continue
    for r,jid in by_src[k]:
      if jid not in ids: closed.append(r)
  if os.environ.get("SWEEP_WJ")=="1":
    for r,_ in by_src.get(("wj","wj"),[]):
      if wj_closed(r["apply_url"]): closed.append(r)
  return closed

def norm(u): return re.sub(r"^https?://(www\.)?","",(u or "").strip().lower()).split("#")[0].rstrip("/")

def remove_in_jobboardly(closed):
  from playwright.sync_api import sync_playwright
  sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
  from jb import APP,launch,login,switch_board,shot
  results={}
  with sync_playwright() as pw:
    br,page=launch(pw); login(page)
    for board in sorted({r["board"] for r in closed}):
      switch_board(page,board)
      for r in [x for x in closed if x["board"]==board]:
        key=(r["board"],r["source_id"])
        try:
          jid=r["source_id"].split(":",2)[-1]
          q=urllib.parse.urlencode({"filter":"published","limit":100,"q":r["title"][:80]})
          page.goto(f"{APP}/jobs?{q}"); page.wait_for_load_state("networkidle")
          links=[]
          for tr in page.locator("tr[id^=row_job_]").all():
            if r["company"].strip().lower()[:20] not in tr.inner_text().lower(): continue
            a=tr.get_by_role("link",name=re.compile("Manage",re.I))
            if a.count(): links.append(a.first.get_attribute("href"))
          hit=None
          for h in links:
            page.goto(h if h.startswith("http") else APP+h)
            hrefs=[norm(x) for x in page.locator("a[href]").evaluate_all("els=>els.map(e=>e.href)")]
            if norm(r["apply_url"]) in hrefs or (len(jid)>5 and any(jid.lower() in x for x in hrefs)): hit=h; break
          if not hit: results[key]="not_found"; continue
          if MODE=="delete":
            page.get_by_role("button",name=re.compile(r"^\s*Delete job\s*$",re.I)).click()
            dlg=page.get_by_role("dialog")
            (dlg if dlg.count() else page).get_by_role("button",name=re.compile(r"^\s*Delete\s*$",re.I)).last.click()
          else:
            page.get_by_role("button",name=re.compile(r"^\s*Expire\s*$",re.I)).click()
            page.wait_for_timeout(1000)
            dlg=page.get_by_role("dialog")  # in case Expire also asks for confirmation
            if dlg.count() and dlg.get_by_role("button",name=re.compile(r"Expire|Confirm|Yes",re.I)).count():
              dlg.get_by_role("button",name=re.compile(r"Expire|Confirm|Yes",re.I)).first.click()
          page.wait_for_load_state("networkidle")
          results[key]="deleted" if MODE=="delete" else "expired"
        except Exception as e:
          shot(page,"sweep_err"); results[key]="error:"+str(e)[:80]; print("sweep error",key,e)
    br.close()
  return results

def main():
  check_only="--check-only" in sys.argv
  if not os.path.exists(LOG): print("no posted_log.csv yet"); return 0
  allrows=list(csv.DictReader(open(LOG))); hdr=list(allrows[0].keys()) if allrows else []
  cut=(TODAY-dt.timedelta(days=30)).isoformat()
  def still_up(r):
    # skip rows Jobboardly has already expired on its own (published + post length < today)
    try: return dt.date.fromisoformat(r["job_published"])+dt.timedelta(days=int(r["post_length"] or 30))>=TODAY
    except Exception: return True
  rows=[r for r in allrows if r["status"]=="live" and r["post_date"]>=cut and still_up(r)]
  closed=find_closed(rows)
  print(f"checked {len(rows)} live jobs, {len(closed)} closed at source")
  over=len(closed)>CAP
  if over:
    open(f"{BASE}/sweep_issue.md","w").write(f"Closed-job sweep {TODAY}: {len(closed)} jobs closed at the source, cap is {CAP}. "
      f"Removed the oldest {CAP}; the rest stay live until the next run. Check whether a source changed its ids or the cap should rise.\n")
    closed=sorted(closed,key=lambda r:r["post_date"])[:CAP]
  if check_only or not closed:
    for r in closed: print("CLOSED",r["board"],r["source_id"],r["title"][:60])
    return 0
  res=remove_in_jobboardly(closed)
  new=not os.path.exists(RLOG)
  with open(RLOG,"a",newline="") as f:
    w=csv.writer(f)
    if new: w.writerow(["date","board","source_id","title","company","apply_url","result"])
    for r in closed: w.writerow([TODAY,r["board"],r["source_id"],r["title"],r["company"],r["apply_url"],res.get((r["board"],r["source_id"]),"skipped")])
  for r in allrows:
    v=res.get((r["board"],r["source_id"]))
    if v in ("expired","deleted","not_found"): r["status"]="closed_"+v; r["closed_date"]=TODAY.isoformat()
  with open(LOG,"w",newline="") as f:
    w=csv.DictWriter(f,fieldnames=hdr); w.writeheader(); w.writerows(allrows)
  errs=[k for k,v in res.items() if v.startswith("error")]
  print("removal results:",{v:sum(1 for x in res.values() if x==v) for v in set(res.values())})
  if errs and len(errs)>max(5,len(res)//4):
    open(f"{BASE}/gha_errors.txt","a").write(f"sweep {TODAY}: {len(errs)} of {len(res)} removals failed\n"); return 1
  return 0

if __name__=="__main__": sys.exit(main())
