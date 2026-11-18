#!/usr/bin/env python3
"""Weekly source check: call each ATS list endpoint in sources.json, drop tokens that are dead (HTTP 404, or zero jobs)
on 2 consecutive weekly checks, and append counts to sources_log.csv. Network errors/429s never count against a token.
Usage: python gha/validate_sources.py"""
import os,json,csv,datetime as dt,urllib.request,urllib.error,concurrent.futures as cf,collections,time
BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC=f"{BASE}/sources.json"; ST=f"{BASE}/sources_state.json"; LOG=f"{BASE}/sources_log.csv"
UA={"User-Agent":"Mozilla/5.0 (AdPlus job pipeline)"}
URL={"gh":"https://boards-api.greenhouse.io/v1/boards/{t}/jobs","lv":"https://api.lever.co/v0/postings/{t}?mode=json",
 "ab":"https://api.ashbyhq.com/posting-api/job-board/{t}","wk":"https://apply.workable.com/api/v1/widget/accounts/{t}",
 "sr":"https://api.smartrecruiters.com/v1/companies/{t}/postings?limit=1"}
def count(s):
  u=URL[s["ats"]].format(t=s["token"])
  for i in range(3):
    try:
      d=json.load(urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=30))
      if s["ats"]=="lv": return len(d)
      if s["ats"]=="sr": return d.get("totalFound",0)
      return len(d.get("jobs",[]))
    except urllib.error.HTTPError as e:
      if e.code==404: return 0
      if e.code in (429,500,502,503) and i<2: time.sleep(5*(i+1)); continue
      return None
    except Exception:
      if i<2: time.sleep(3); continue
      return None
def main():
  src=json.load(open(SRC)); st=json.load(open(ST)) if os.path.exists(ST) else {}
  with cf.ThreadPoolExecutor(12) as ex: counts=list(ex.map(count,src))
  keep=[];dropped=[];unknown=0
  for s,n in zip(src,counts):
    k=f"{s['ats']}:{s['token']}"
    if n is None: unknown+=1; keep.append(s); continue
    if n==0:
      st[k]=st.get(k,0)+1
      if st[k]>=2: dropped.append(s); st.pop(k,None); continue
    else: st.pop(k,None)
    keep.append(s)
  json.dump(keep,open(SRC,"w"),indent=1); json.dump(st,open(ST,"w"),indent=1)
  today=dt.date.today().isoformat(); new=not os.path.exists(LOG)
  live=collections.Counter(); jobs=collections.Counter(); total=collections.Counter()
  for s,n in zip(src,counts):
    total[s["ats"]]+=1
    if n: live[s["ats"]]+=1; jobs[s["ats"]]+=n
  with open(LOG,"a",newline="") as f:
    w=csv.writer(f)
    if new: w.writerow(["date","ats","sources","live","jobs","dropped","unknown_errors"])
    for a in sorted(total): w.writerow([today,a,total[a],live[a],jobs[a],sum(1 for s in dropped if s["ats"]==a),""])
    w.writerow([today,"ALL",len(src),sum(live.values()),sum(jobs.values()),len(dropped),unknown])
  print(f"{len(src)} sources, {sum(live.values())} live, dropped {len(dropped)}: {[d['ats']+':'+d['token'] for d in dropped]}, errors {unknown}")
  print("by niche after:",collections.Counter(s.get("niche") or "-" for s in keep))
  if len(keep)<300:
    open(f"{BASE}/gha_errors.txt","a").write(f"validate {today}: only {len(keep)} sources left\n"); return 1
  return 0
if __name__=="__main__": raise SystemExit(main())
