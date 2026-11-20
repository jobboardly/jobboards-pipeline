#!/usr/bin/env python3
"""Upload out/DATE/<board>.csv to each Jobboardly board via the CSV Importer, then mark_posted + run_log.
Usage: python gha/upload.py DATE [board ...]      Env: JOBBOARDLY_EMAIL, JOBBOARDLY_PASSWORD, DRY_RUN=1 (log in + switch only)
Idempotent per day: out/DATE/uploads.json records finished boards, so a re-run never imports the same file twice."""
import os,sys,csv,json,re,subprocess,datetime as dt
from playwright.sync_api import sync_playwright
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from jb import APP,BOARDS,launch,login,switch_board,shot
BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATE=sys.argv[1]; ONLY=sys.argv[2:]
OUT=f"{BASE}/out/{DATE}"; STATE=f"{OUT}/uploads.json"
ORDER=["seattletechjobs.com","newyorktechjobs.com","latechjobs.com","houstonjobboard.com","sanfranciscojobboard.com","medicaljobboard.com",
 "remote.biz","softwareengineeringjobs.com","programmingjobboard.com","businessjobboard.com","find.work"]
DRY=os.environ.get("DRY_RUN")=="1"

def log_run(board,count,status):
  p=f"{BASE}/run_log.csv"; new=not os.path.exists(p)
  with open(p,"a",newline="") as f:
    w=csv.writer(f)
    if new: w.writerow(["date","board","count","status"])
    w.writerow([DATE,board,count,status])

def list_ids(page):
  hrefs=page.locator("a[href*='/csv_imports/']").evaluate_all("els=>els.map(e=>e.href)")
  return {int(x) for h in hrefs for x in re.findall(r"/csv_imports/(\d+)(?:$|[/?#])",h)}

def import_one(page,board,path,rows):
  switch_board(page,board)
  # Nov 20 2026: "newest id on the list" read the PREVIOUS day's import (Seattle "40 of 14"); remember the ids before submitting.
  page.goto(f"{APP}/csv_imports"); page.wait_for_load_state("networkidle"); before=list_ids(page)
  page.goto(f"{APP}/csv_imports/new")
  page.set_input_files("#csv_import_file",path)
  # Leave "Expire after (days)" blank so each row's Post length applies (14 paid / <=30 free); keep default checkboxes.
  page.get_by_role("button",name=re.compile(r"Start Import",re.I)).click()
  # Nov 19 2026: Jobboardly now redirects to the import LIST (/csv_imports) instead of /csv_imports/<id>.
  # From here on the import is submitted, so the caller records the board as done even if we can't read the result.
  page.wait_for_url(re.compile(r"/csv_imports(/\d+)?/?(\?.*)?$"),timeout=120000)
  page.wait_for_load_state("networkidle")
  m=re.search(r"/csv_imports/(\d+)",page.url)
  if not m:  # on the list: open the import that was not there before we submitted
    ids=[]
    for _ in range(8):
      ids=sorted(list_ids(page)-before,reverse=True)
      if ids: break
      page.wait_for_timeout(5000); page.reload(); page.wait_for_load_state("networkidle")
    if not ids:
      shot(page,f"import_list_{board}"); return None,None
    page.goto(f"{APP}/csv_imports/{ids[0]}"); page.wait_for_load_state("networkidle")
    m=re.search(r"/csv_imports/(\d+)",page.url)
  imp_id=m.group(1)
  state=imported=None
  for _ in range(40):  # up to ~10 min
    body=page.inner_text("body")
    m=re.search(r"State\s*\n?\s*([A-Za-z ]+)",body); state=(m.group(1).strip() if m else "")
    m=re.search(r"Jobs imported\s*\n?\s*(\d+)",body); imported=int(m.group(1)) if m else None
    if re.match(r"(Completed|Failed|Error)",state or "",re.I): break
    page.wait_for_timeout(15000); page.reload()
  if not re.match(r"Completed",state or "",re.I):
    shot(page,f"import_{board}"); raise RuntimeError(f"{board}: import {imp_id} state={state!r}")
  return imp_id,imported if imported is not None else rows

def main():
  done=json.load(open(STATE)) if os.path.exists(STATE) else {}
  todo=[]
  for b in ORDER:
    if ONLY and b not in ONLY: continue
    p=f"{OUT}/{b}.csv"
    rows=sum(1 for _ in csv.DictReader(open(p))) if os.path.exists(p) else 0
    if b in done: print(b,"already uploaded today",done[b]); continue
    if rows==0: log_run(b,0,"empty"); done[b]={"rows":0,"imported":0}; continue
    todo.append((b,p,rows))
  json.dump(done,open(STATE,"w"),indent=1)
  if not todo: print("nothing to upload"); return 0
  errors=[]
  with sync_playwright() as pw:
    br,page=launch(pw)
    login(page)
    for b,p,rows in todo:
      try:
        if DRY: switch_board(page,b); print("DRY_RUN switched to",b,rows,"rows"); continue
        try: imp_id,n=import_one(page,b,p,rows)
        except Exception as e:
          if "/csv_imports" in page.url and "/new" not in page.url:  # submitted; never re-import this board today
            done[b]={"rows":rows,"imported":None,"import_id":None,"note":"submitted, result unread: "+str(e)[:120],
                     "at":dt.datetime.utcnow().isoformat()+"Z"}
            json.dump(done,open(STATE,"w"),indent=1)
            subprocess.run([sys.executable,f"{BASE}/mark_posted.py",DATE,b],check=True)
          raise
        if n is None: n=rows; print(b,"submitted; import result page not found, assuming",rows)
        done[b]={"rows":rows,"imported":n,"import_id":imp_id,"at":dt.datetime.utcnow().isoformat()+"Z"}
        json.dump(done,open(STATE,"w"),indent=1)
        subprocess.run([sys.executable,f"{BASE}/mark_posted.py",DATE,b],check=True)
        log_run(b,n,"imported" if n==rows else f"imported {n}/{rows}")
        print(b,"imported",n,"of",rows,"import",imp_id,flush=True)
      except Exception as e:
        errors.append(f"{b}: {e}"); log_run(b,0,"error"); print("ERROR",b,e,flush=True)
        try: login(page)
        except Exception: pass
    br.close()
  if errors:
    open(f"{BASE}/gha_errors.txt","a").write("\n".join(["upload "+DATE]+errors)+"\n")
    return 1
  return 0

if __name__=="__main__": sys.exit(main())
