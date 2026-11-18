#!/usr/bin/env python3
"""Daily free-ATS -> Jobboardly CSV builder. Usage: python3 build.py [YYYY-MM-DD]
Env: OUT_DIR=<dir> writes the CSVs there instead of pipeline/out/DATE (test runs); WJ_LIVE=0 skips the paid WhatJobs feed.
sources.json rows: {ats, token, name, url, niche}. ats codes:
  gh = Greenhouse      https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true
  lv = Lever           https://api.lever.co/v0/postings/{token}?mode=json
  ab = Ashby           https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true   (added Nov 18 2026)
  wk = Workable        https://apply.workable.com/api/v1/widget/accounts/{token}?details=true          (added Nov 18 2026)
  sr = SmartRecruiters https://api.smartrecruiters.com/v1/companies/{token}/postings (+ /postings/{id})  (added Nov 18 2026)
niche: "medical" feeds medicaljobboard.com (clinical titles only); other values (houston, seattle, nyc, la, sf, remote,
business, tech, "") are informational tags for which board the source was picked for; the board filters decide placement.
Per board: paid WhatJobs rows first (max PAID_CAP, unchanged), then free rows up to TOTAL_CAP total. CSV lists free rows
first and paid rows last (paid import last = newest); paid rows have Highlighted=true."""
import json,urllib.request,html,re,csv,os,sys,datetime as dt,concurrent.futures as cf
BASE=os.path.dirname(os.path.abspath(__file__))
TODAY=sys.argv[1] if len(sys.argv)>1 else dt.datetime.now(__import__("zoneinfo").ZoneInfo("America/Vancouver")).date().isoformat()
MAX_AGE_DAYS=14; PER_BOARD=(5,15); PAID_CAP=15; TOTAL_CAP=40  # paid cap = old per-board cap (unchanged); free fills up to 40 total (Nov 18 2026)
OUT=os.environ.get("OUT_DIR") or f"{os.path.dirname(os.path.abspath(__file__))}/out/{TODAY}"
boards=json.load(open(f"{BASE}/boards.json"))
src=json.load(open(f"{BASE}/sources.json"))
state_p=f"{BASE}/posted.json"; posted=json.load(open(state_p)) if os.path.exists(state_p) else {}
UA={"User-Agent":"Mozilla/5.0 (AdPlus job pipeline)"}

# ---- Salary / address extraction for Google Jobs structured data (Oct 19 2026) ----
# Only fill salary when the source clearly states it; never invent. Jobboardly schedules: yearly|monthly|weekly|daily|hourly.
CUR_OK={"USD","CAD"}
PAY_EXCL=re.compile(r"\bote\b|on[- ]target|target variable|variable|total (targeted )?cash|total comp|commission|bonus",re.I)
CANADA_RE=re.compile(r"\bcanada\b|\b(BC|ON|QC|AB|MB|SK|NS|NB|NL|PE)\b|british columbia|ontario|quebec|alberta|toronto|vancouver|montr[eé]al|ottawa|calgary|edmonton|winnipeg",re.I)
def sal_ok(lo,hi,sched):
  if not lo or not hi or hi<lo: return False
  lim={"hourly":(7,500),"yearly":(15000,2000000),"monthly":(1000,100000),"weekly":(200,20000),"daily":(50,5000)}[sched]
  return lim[0]<=lo<=hi<=lim[1] and hi<=lo*4
def infer_sched(lo,hi,hint=""):
  if re.search(r"hour|/\s?hr\b|per hr\b|hourly",hint,re.I): s="hourly"
  elif re.search(r"annual|per year|a year|/\s?y(ea)?r\b|yearly",hint,re.I): s="yearly"
  elif hi<=500: s="hourly"
  elif lo>=15000: s="yearly"
  else: return None
  return s if sal_ok(lo,hi,s) else None
def num(v):
  try: n=float(str(v).replace(",",""))
  except Exception: return 0
  return int(n) if n==int(n) else round(n,2)
def tidy(c):
  lo,hi,cur,sched=c
  return (int(lo),int(round(hi)),cur,sched) if sched in ("yearly","monthly") else c
def gh_pay(ranges,loc):
  rs=[r for r in ranges or [] if r.get("currency_type") in CUR_OK and r.get("min_cents") and r.get("max_cents") and not PAY_EXCL.search(r.get("title") or "")]
  if not rs: return None
  want="CAD" if CANADA_RE.search(loc or "") else "USD"
  rs=[r for r in rs if r["currency_type"]==want] or rs
  cur=rs[0]["currency_type"]; rs=[r for r in rs if r["currency_type"]==cur]
  lo=num(min(r["min_cents"] for r in rs)/100); hi=num(max(r["max_cents"] for r in rs)/100)
  sched=infer_sched(lo,hi," ".join((r.get("title") or "")+" "+re.sub(r"<[^>]+>"," ",r.get("blurb") or "")[:300] for r in rs))
  return (lo,hi,cur,sched) if sched else None
LV_INT={"per-year-salary":"yearly","per-hour-wage":"hourly","per-month-salary":"monthly","per-week-salary":"weekly","per-day-wage":"daily"}
def lv_pay(sr):
  if not sr or sr.get("currency") not in CUR_OK: return None
  sched=LV_INT.get(sr.get("interval") or "")
  lo,hi=num(sr.get("min")),num(sr.get("max"))
  return (lo,hi,sr["currency"],sched) if sched and sal_ok(lo,hi,sched) else None
_AMT=r"(US\$|USD\s?\$?|CA\$|C\$|CAD\s?\$?|\$)\s?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)\s?([kK]\b)?"
TXT_RANGE=re.compile(_AMT+r"(?:\s*(?:USD|CAD))?\s*(?:-|–|—|to|and|\s)\s*"+_AMT+r"(\s*(?:USD|CAD))?")
PAY_KW=re.compile(r"salary|pay|compensation|wage|rate|range|earn|base|hiring|\bote\b|per hour|hourly|annual",re.I)
TXT_EXCL=re.compile(r"bonus|commission|sign[- ]?on|relocation|tuition|referral|stipend|reimburse|funding|raised|revenue|million|billion|\bote\b|on[- ]target|total comp|401|budget|allowance",re.I)
def plain(h): return re.sub(r"\s+"," ",html.unescape(re.sub(r"<[^>]+>"," ",html.unescape(h or ""))))
def txt_pay(desc,loc):
  t=plain(desc); found=[]
  for m in TXT_RANGE.finditer(t):
    pre=t[max(0,m.start()-90):m.start()]; post=t[m.end():m.end()+40]
    if not PAY_KW.search(pre+" "+post) or TXT_EXCL.search(pre[-50:]+" "+post[:25]): continue
    lo=num(m.group(2))*(1000 if m.group(3) else 1); hi=num(m.group(5))*(1000 if m.group(6) else 1)
    marks=(m.group(1)+m.group(4)+(m.group(7) or "")+post[:6]).upper()
    cur="CAD" if re.search(r"CA\$|C\$|CAD",marks) else "USD" if re.search(r"US",marks) else ("CAD" if CANADA_RE.search(loc or "") else "USD")
    sched=infer_sched(lo,hi,post+" "+pre[-40:])
    if sched: found.append((num(lo),num(hi),cur,sched))
  if not found: return None
  f0=found[0]; same=[f for f in found if f[2:]==f0[2:]]
  lo=min(f[0] for f in same); hi=max(f[1] for f in same)
  return (lo,hi,f0[2],f0[3]) if sal_ok(lo,hi,f0[3]) else f0
def set_pay(j,*cands):
  for c in cands:
    if c: j["smin"],j["smax"],j["cur"],j["sched"]=tidy(c); return j
  j["smin"]=j["smax"]=j["cur"]=j["sched"]=""; return j
POSTAL=re.compile(r"\b\d{5}(?:-\d{4})?\b|\b[A-Z]\d[A-Z] ?\d[A-Z]\d\b")
def gh_office(j):
  # only a single office whose name/location is a real street address with a US ZIP or Canadian postal code
  offs=[(o.get("location") or o.get("name") or "").split("|")[0].strip() for o in j.get("offices",[])]  # some boards append " | lat | lng"
  if len(offs)==1 and POSTAL.search(offs[0]) and re.search(r"^\D*\d+\s+\w",offs[0].split(":")[-1].strip()): return re.sub(r"\s+"," ",offs[0].split(":")[-1]).strip()
  return ""
def get(u,tries=3):
  import time
  for i in range(tries):
    try: return json.load(urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=40))
    except urllib.error.HTTPError as e:
      if e.code in (429,500,502,503,504) and i<tries-1: time.sleep(3*(i+1)); continue
      raise
    except Exception:
      if i<tries-1: time.sleep(2); continue
      raise
def parse_ts(s):
  try: return dt.datetime.fromisoformat(s.replace("Z","+00:00"))
  except Exception: return None
def fetch_gh(tok,meta):
  out=[]
  try: d=get(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs?content=true&pay_transparency=true")
  except Exception as e: return out
  for j in d.get("jobs",[]):
    pub=parse_ts(j.get("first_published") or j.get("updated_at") or "")
    out.append(dict(id=f"gh:{tok}:{j['id']}",title=j["title"].strip(),company=j.get("company_name") or meta["name"],
      company_url=meta.get("url",""),location=re.sub(r"\s*\|\s*-?\d+\.\d+\s*\|\s*-?\d+\.\d+\s*$","",(j.get("location") or {}).get("name","")),  # strip " | lat | lng"
      desc=html.unescape(j.get("content","")),url=j["absolute_url"],published=pub,
      dept=" ".join(x["name"] for x in j.get("departments",[])),workplace="",office=gh_office(j),deadline=parse_ts(j.get("application_deadline") or "")))
    loc=out[-1]["location"]; set_pay(out[-1],gh_pay(j.get("pay_input_ranges"),loc),txt_pay(out[-1]["desc"],loc))
  return out
def fetch_lv(tok,meta):
  out=[]
  try: d=get(f"https://api.lever.co/v0/postings/{tok}?mode=json")
  except Exception: return out
  for j in d:
    c=j.get("categories",{}); sr=j.get("salaryRange") or {}
    desc=j.get("description","")+"".join(f"<h3>{l['text']}</h3><ul>{l['content']}</ul>" for l in j.get("lists",[]))+j.get("additional","")
    out.append(dict(id=f"lv:{tok}:{j['id']}",title=j["text"].strip(),company=meta["name"],company_url=meta.get("url",""),
      location=c.get("location","") or "",desc=desc,url=j["hostedUrl"],
      published=dt.datetime.fromtimestamp(j["createdAt"]/1000,dt.timezone.utc),
      dept=(c.get("team") or "")+" "+(c.get("department") or ""),
      workplace=j.get("workplaceType","") or "",commit=c.get("commitment","")))
    set_pay(out[-1],lv_pay(sr),txt_pay((j.get("salaryDescriptionPlain") or "")+" "+desc,out[-1]["location"]))
  return out
# ---- Ashby / Workable / SmartRecruiters (Nov 18 2026) ----
AB_HASC=re.compile(r",\s*[A-Z]{2}\b|united states|\busa?\b|canada|remote",re.I)
AB_INT={"1 YEAR":"yearly","1 HOUR":"hourly","1 MONTH":"monthly","1 WEEK":"weekly","1 DAY":"daily"}
def ab_pay(comp):
  # Ashby structured compensation: only the base "Salary" component, USD/CAD, known interval
  for c in (comp or {}).get("summaryComponents") or []:
    if c.get("compensationType")!="Salary" or c.get("currencyCode") not in CUR_OK: continue
    sched=AB_INT.get(c.get("interval") or ""); lo,hi=num(c.get("minValue")),num(c.get("maxValue"))
    if sched and sal_ok(lo,hi,sched): return (lo,hi,c["currencyCode"],sched)
  return None
def fetch_ab(tok,meta):
  out=[]
  try: d=get(f"https://api.ashbyhq.com/posting-api/job-board/{tok}?includeCompensation=true")
  except Exception: return out
  for j in d.get("jobs",[]):
    if j.get("isListed") is False: continue
    wt=(j.get("workplaceType") or "").lower()
    wp="remote" if wt=="remote" else "hybrid" if wt=="hybrid" else ""
    loc=(j.get("location") or "").strip()
    pa=(j.get("address") or {}).get("postalAddress") or {}
    if loc and not AB_HASC.search(loc) and pa.get("addressCountry"): loc=f"{loc}, {pa['addressCountry']}"
    if wp=="remote" and "remote" not in loc.lower(): loc=("Remote, "+loc) if loc else "Remote"
    et=j.get("employmentType") or ""
    out.append(dict(id=f"ab:{tok}:{j['id']}",title=j["title"].strip(),company=meta["name"],company_url=meta.get("url",""),
      location=loc,desc=j.get("descriptionHtml") or "",url=j.get("jobUrl") or j.get("applyUrl"),published=parse_ts(j.get("publishedAt") or ""),
      dept=(j.get("department") or "")+" "+(j.get("team") or ""),workplace=wp,
      commit="part-time" if et=="PartTime" else "contract" if et in ("Contract","Temporary") else "intern" if et=="Intern" else ""))
    set_pay(out[-1],ab_pay(j.get("compensation")),txt_pay(out[-1]["desc"],loc))
  return out
def fetch_wk(tok,meta):
  out=[]
  try: d=get(f"https://apply.workable.com/api/v1/widget/accounts/{tok}?details=true")
  except Exception: return out
  for j in d.get("jobs",[]):
    loc=", ".join(x for x in [j.get("city"),j.get("state"),j.get("country")] if x)
    wp="remote" if str(j.get("telecommuting")).lower()=="true" else ""
    if wp and "remote" not in loc.lower(): loc=("Remote, "+loc) if loc else "Remote"
    pub=parse_ts((j.get("published_on") or j.get("created_at") or "")+"T12:00:00+00:00")
    out.append(dict(id=f"wk:{tok}:{j.get('shortcode')}",title=j["title"].strip(),company=d.get("name") or meta["name"],company_url=meta.get("url",""),
      location=loc,desc=j.get("description") or "",url=j.get("url") or j.get("shortlink"),published=pub,
      dept=j.get("department") or "",workplace=wp,commit=j.get("employment_type") or ""))
    set_pay(out[-1],txt_pay(out[-1]["desc"],loc))  # Workable widget has no salary field: only a clearly stated range in the text
  return out
SR_PER=("hourly","yearly","monthly","weekly","daily")
def sr_pay(c):
  if not c or c.get("currency") not in CUR_OK: return None
  per=(c.get("period") or c.get("interval") or "").lower(); sched=next((p for p in SR_PER if per.startswith(p[:4])),None)
  lo,hi=num(c.get("min")),num(c.get("max"))
  return (lo,hi,c["currency"],sched) if sched and sal_ok(lo,hi,sched) else None
def fetch_sr(tok,meta,max_detail=40):
  out=[]; lst=[]; off=0; now_=dt.datetime.now(dt.timezone.utc)
  try:
    while off<1000:
      d=get(f"https://api.smartrecruiters.com/v1/companies/{tok}/postings?limit=100&offset={off}")
      lst+=d.get("content",[]); off+=100
      if off>=d.get("totalFound",0): break
  except Exception:
    if not lst: return out
  # only US/Canada postings inside the age window get the (one call per job) detail fetch
  lst=[j for j in lst if ((j.get("location") or {}).get("country") or "").lower() in ("us","ca")]
  lst=[j for j in lst if (p:=parse_ts(j.get("releasedDate") or "")) and (now_-p).days<=MAX_AGE_DAYS]
  lst.sort(key=lambda j:j.get("releasedDate") or "",reverse=True)
  for j in lst[:max_detail]:
    try: dj=get(f"https://api.smartrecruiters.com/v1/companies/{tok}/postings/{j['id']}")
    except Exception: continue
    l=dj.get("location") or {}
    loc=re.sub(r"(,\s*)+,",",",l.get("fullLocation") or "") or ", ".join(x for x in [l.get("city"),l.get("region"),"United States" if l.get("country")=="us" else "Canada"] if x)
    wp="remote" if l.get("remote") else "hybrid" if l.get("hybrid") else ""
    if wp=="remote" and "remote" not in loc.lower(): loc="Remote, "+loc
    secs=(dj.get("jobAd") or {}).get("sections") or {}
    desc="".join(f"<h3>{html.escape(v.get('title') or '')}</h3>{v.get('text') or ''}" for k in ("companyDescription","jobDescription","qualifications","additionalInformation") if (v:=secs.get(k)) and v.get("text"))
    office=""
    if not wp and re.match(r"^\d+\s+\w",l.get("address") or "") and l.get("postalCode") and l.get("city") and l.get("region"):
      office=f"{l['address']}, {l['city']}, {l['region']} {l['postalCode']}"
    out.append(dict(id=f"sr:{tok}:{dj.get('id') or j['id']}",title=(dj.get("name") or j["name"]).strip(),company=(dj.get("company") or {}).get("name") or meta["name"],
      company_url=meta.get("url",""),location=loc,desc=desc,url=dj.get("postingUrl") or f"https://jobs.smartrecruiters.com/{tok}/{j['id']}",
      published=parse_ts(dj.get("releasedDate") or j.get("releasedDate") or ""),dept=((dj.get("function") or {}).get("label") or ""),
      workplace=wp,office=office,commit=((dj.get("typeOfEmployment") or {}).get("label") or "")))
    set_pay(out[-1],sr_pay(dj.get("compensation")),txt_pay(desc,loc))
  return out
FETCH={"gh":fetch_gh,"lv":fetch_lv,"ab":fetch_ab,"wk":fetch_wk,"sr":fetch_sr}
jobs=[]; src_counts={}
def _safe(s):
  try: return FETCH[s["ats"]](s["token"],s)
  except Exception as e: print("source fail",s["ats"],s["token"],e); return []
with cf.ThreadPoolExecutor(int(os.environ.get("FETCH_THREADS","24"))) as ex:
  futs={ex.submit(_safe,s):s for s in src if s.get("ats") in FETCH}
  for f in futs:
    r=f.result(); jobs+=r; src_counts[futs[f]["ats"]+":"+futs[f]["token"]]=len(r)
print("fetched",len(jobs),"jobs from",sum(1 for v in src_counts.values() if v),"of",len(src_counts),"sources")
now=dt.datetime.now(dt.timezone.utc)
jobs=[j for j in jobs if j["published"] and (now-j["published"]).days<=MAX_AGE_DAYS and j["id"] not in posted and not (j.get("deadline") and j["deadline"]<=now)]
W=lambda pat:re.compile(pat,re.I)
TECH=W(r"\b(software|developer|programmer|devops|sre|site reliability|data scien|machine learning|\bml\b|\bai\b|backend|back-end|frontend|front-end|full[- ]?stack|ios|android|mobile|cloud|platform|infrastructure|security engineer|qa |quality assurance|test automation|designer|ux|ui |product manager|data engineer|robotics|firmware|embedded)")
NOT_TECH=W(r"\b(superintendent|builder|construction|real estate|creator|community|influencer|product developer|environmental|weld|production engineer|network engineer, office|sales engineer|solutions engineer|field engineer|mechanical|electrical|civil|manufacturing|technician|recruit|account executive)")
SWE=W(r"(software engineer|software developer|backend|back-end|frontend|front-end|full[- ]?stack|devops|site reliability|\bsre\b|machine learning engineer|ml engineer|ai engineer|platform engineer|infrastructure engineer|cloud engineer|data engineer|security engineer|engineering manager|mobile engineer|ios engineer|android engineer|qa engineer|test engineer)")
PROG=W(r"(developer|programmer|python|java\b|javascript|typescript|golang|\bgo\b engineer|rust|c\+\+|c#|\.net|ruby|php|scala|kotlin|swift|react|node|web developer|application engineer|software engineer)")
MED=W(r"\b(nurse|\brn\b|lpn|\bnp\b|nurse practitioner|physician|doctor|\bmd\b|psychiatrist|psycholog|therapist|counselor|clinician|clinical|medical assistant|medical|pharmac|dentist|dental|radiolog|patient|care coordinator|health coach|phlebotom|dietitian|social worker|lcsw|lpc|lmft|pa-c|physician assistant|provider)")
BIZ=W(r"\b(sales|account executive|account manager|business development|finance|financial|accountant|accounting|controller|fp&a|analyst|consultant|marketing|operations|program manager|project manager|business|strategy|hr\b|human resources|people partner|recruiter|legal|counsel|procurement|customer success|administrative|office manager|executive assistant|payroll|tax|treasury|partnerships)")
CLIN=W(r"\b(nurse|\brn\b|lpn|nurse practitioner|physician|doctor|psychiatrist|psycholog|therapist|counselor|clinician|medical assistant|pharmacist|dentist|dental|radiolog|sonographer|phlebotom|dietitian|social worker|lcsw|lpc|lmft|physician assistant|health coach|care coordinator|medical director|clinical)")
PROG2=W(r"(\bdeveloper\b|\bprogrammer\b|software engineer|\bfull[- ]?stack\b|\bbackend\b|\bfrontend\b|\bios\b|\bandroid\b|\bpython\b|\bjava\b|\bjavascript\b|\btypescript\b|\bgolang\b|\brust\b|c\+\+|\bruby\b|\bphp\b|\breact\b|\bnode\b|\.net\b|\bkotlin\b|\bswift\b|\bscala\b)")
FREE_NOT_TECH=W(r"\b(sales|account manager|business development|interior designer|experiential designer|architectural designer|landscape designer|fashion designer|participant|machinist|cnc|machine operator)\b")  # free ATS rows only (Nov 18 2026); paid filters unchanged
SENIOR_SKIP=W(r"\b(intern|internship)\b")
def is_remote(j): return bool(re.search(r"remote",j["location"]+" "+j["workplace"],re.I))
def in_city(j,b): return bool(re.search(b["city_re"],j["location"],re.I))
STATES="AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
STATE_NAMES="alabama alaska arizona arkansas california colorado connecticut delaware florida georgia hawaii idaho illinois indiana iowa kansas kentucky louisiana maine maryland massachusetts michigan minnesota mississippi missouri montana nebraska nevada new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming".replace(" ","|").replace("new|hampshire","new hampshire")
US_RE=re.compile(r"(united states|\busa?\b|\bu\.s\.|\bcanada\b|\bremote\b(?!,? *(india|poland|uk|united kingdom|germany|spain|brazil|mexico|israel|ireland|netherlands|france|japan|australia|singapore|emea|apac|latam|europe))|\b("+"|".join(STATES)+r")\b|\b("+STATE_NAMES+r")\b|san francisco|new york|seattle|los angeles|houston|chicago|boston|austin|denver|nyc|bay area|silicon valley|vancouver|toronto|montreal|clinic)",re.I)
FOREIGN=re.compile(r"\b(india|bengaluru|bangalore|hyderabad|poland|warsaw|united kingdom|\buk\b|london|dublin|ireland|germany|munich|berlin|budapest|hungary|bucharest|romania|portugal|lisbon|spain|madrid|barcelona|france|paris|netherlands|amsterdam|israel|tel aviv|japan|tokyo|singapore|australia|sydney|brazil|são paulo|sao paulo|mexico city|thailand|korea|seoul|china|taiwan|hong kong|philippines|manila|emea|apac|latam|argentina|buenos aires|colombia|bogota|chile|santiago|peru|uruguay|costa rica|guatemala|south africa|nigeria|kenya|egypt|turkey|istanbul|ukraine|serbia|czech|prague|italy|milan|sweden|stockholm|denmark|norway|finland|switzerland|zurich|austria|belgium|vietnam|indonesia|malaysia|new zealand|pakistan|uae|dubai|saudi)\b",re.I)
def us_or_remote(j):
  l=j["location"]
  if not l or l.strip().lower() in ("na","n/a"): return False
  if not US_RE.search(l): return False
  if FOREIGN.search(l) and not re.search(r"united states|\busa?\b|canada|, (ny|ca|wa|tx)\b",l,re.I): return False
  return True
CITIES=r"nashville|chicago|boston|austin|dallas|denver|atlanta|miami|phoenix|philadelphia|san diego|detroit|minneapolis|portland|charlotte|las vegas|orlando|tampa|pittsburgh|cleveland|columbus|indianapolis|kansas city|st\.? louis|salt lake|raleigh|baltimore|milwaukee|sacramento|san antonio|fort worth|jacksonville|memphis|louisville|richmond|cincinnati|new orleans|oklahoma city|omaha|tucson|albuquerque|boise|spokane|anchorage|honolulu|scranton|annapolis|reston|tempe|mesa|seattle|bellevue|los angeles|new york|houston|san francisco|oakland|san jose|aurora|toronto|vancouver|london"
def other_place(t,b):
  # a city named in the title that isn't in this board's area -> reject
  for m in re.finditer(CITIES,t,re.I):
    if not re.search(b["city_re"],m.group(0),re.I): return True
  for m in re.finditer(r"\b("+STATE_NAMES+r")\b",t,re.I):
    if not re.search(b["city_re"],m.group(0),re.I) and m.group(0).lower() not in ("washington","new york","texas","california"): return True
  return False
def match(name,b,j):
  t=j["title"]; k=b["kind"]
  if SENIOR_SKIP.search(t): return False
  if k=="remote": return is_remote(j) and not re.search(r"hybrid|on-?site|in[- ]office",t+" "+j["location"]+" "+j["workplace"],re.I)  # remote.biz: fully remote, any country (Mazdak Oct 15 2026)
  if not us_or_remote(j): return False
  if k in ("city_tech","city_any"):
    if is_remote(j) or other_place(t,b): return False
    if j.get("paid") and not re.search(b["city_re"],j.get("raw_loc") or "",re.I): return False
  if k=="city_tech": return in_city(j,b) and TECH.search(t) and not NOT_TECH.search(t) and (j.get("paid") or not FREE_NOT_TECH.search(t))
  if k=="city_any": return in_city(j,b)
  if k=="medical": return j.get("medical_src") and CLIN.search(t) and not TECH.search(t)
  if k=="remote": return is_remote(j)
  if k=="swe": return SWE.search(t) and not re.search(r"electrical|mechanical|hardware|structural",t,re.I)
  if k=="prog": return PROG2.search(t) and not re.search(r"manager|support|escalation|advocate|success|cnc|numerical control|machin|z/os|plc|mastercam|industrial|av systems|controls|scada|hmi|business developer|new business|sales|weld|cmm|robot|low voltage|installer|fabricat|rpg",t,re.I)
  if k=="business": return BIZ.search(t) and not CLIN.search(t) and not TECH.search(t) and not re.search(r"engineer",t,re.I)
  if k=="general": return not MED.search(t)

# ---- WhatJobs paid feed (publisher 7373, USD; static listing OK, refresh >=6h) ----
import urllib.parse, hashlib
WJ_Q={"seattletechjobs.com":[("software engineer","Seattle, WA"),("developer","Bellevue, WA"),("devops","Seattle, WA")],
"newyorktechjobs.com":[("software engineer","New York, NY"),("developer","New York, NY"),("data engineer","New York, NY")],
"latechjobs.com":[("software engineer","Los Angeles, CA"),("developer","Los Angeles, CA"),("data engineer","Los Angeles, CA"),("devops","Los Angeles, CA")],
"sanfranciscojobboard.com":[("","San Francisco, CA"),("manager","San Francisco, CA")],
"houstonjobboard.com":[("","Houston, TX"),("manager","Houston, TX")],
"medicaljobboard.com":[("registered nurse","United States"),("physician","United States"),("nurse practitioner","United States")],
"remote.biz":[("remote",""),("work from home",""),("remote software engineer",""),("remote customer service","")],
"softwareengineeringjobs.com":[("software engineer","United States")],
"programmingjobboard.com":[("developer","United States"),("programmer","United States"),("python developer","United States"),("java developer","United States")],
"businessjobboard.com":[("account manager","United States"),("financial analyst","United States"),("sales manager","United States")],
"find.work":[("","United States")]}
# Added Nov 18 2026 (Mazdak): extra paid queries for new landing pages; existing queries above unchanged, same board filters apply.
WJ_Q["medicaljobboard.com"].append(("dentist","remote"))
WJ_Q["businessjobboard.com"].append(("pharmaceutical sales","United States"))
WJ_Q["seattletechjobs.com"].append(("startup","Seattle, WA"))
def wj_office(l,pc,wp):
  # WhatJobs gives a postcode: add it to the office location for onsite/hybrid US/Canada jobs (source-given only)
  pc=(pc or "").strip()
  if wp or not l or not POSTAL.fullmatch(pc) or POSTAL.search(l): return ""
  m=re.match(r"^(.*?),\s*(United States|Canada)$",l)
  if m: return f"{m.group(1)} {pc}, {m.group(2)}"
  return f"{l} {pc}"
def fetch_wj():
  out=[]
  for bn,qs in WJ_Q.items():
    for kw,loc in qs:
      try:
        u="https://api.whatjobs.com/api/v1/jobs.json?"+urllib.parse.urlencode({"publisher":7373,"user_ip":"8.8.8.8","keyword":kw,"location":loc,"limit":50})
        d=None
        for _try in range(3):
          try: d=json.loads(urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":"Mozilla/5.0"}),timeout=30).read())["data"]; break
          except Exception as e2:
            if _try==2: raise
            __import__("time").sleep(3)
      except Exception as e: print("wj fail",bn,kw,e); continue
      for x in d:
        l=x.get("location") or ""; raw=l
        if l and "," in loc and not re.search(r",\s*[A-Z]{2}\b",l): l=l+", "+loc.split(",")[-1].strip()
        if l and loc and "," not in loc and not US_RE.search(l): l=l+", United States"
        wp="remote" if re.search(r"\bremote\b|work from home|\bwfh\b",x["title"]+" "+l,re.I) else ""
        if bn=="remote.biz" and wp: l=("Remote, "+l) if l else "Remote"
        sal=[v for v in re.findall(r"[\d.]+",x.get("salary") or "") if float(v)>0]  # WhatJobs sends "0.000000 - 0.000000" when no salary
        ts=dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=int(x.get("age_days") or 0))
        out.append({"id":"wj:wj:"+hashlib.md5(x["url"].split("?")[0].encode()).hexdigest()[:12],"company":x.get("company") or "","company_url":"","title":x["title"],"location":l,"raw_loc":raw,"workplace":wp,"desc":x.get("snippet") or "","url":x["url"],"published":ts,"office":wj_office(l,x.get("postcode"),wp),"commit":x.get("job_type") or "","paid":True,"wj_board":bn,"medical_src":bn=="medicaljobboard.com"})
        lo,hi=(num(sal[0]),num(sal[1])) if len(sal)>1 else (0,0)
        sched=infer_sched(lo,hi) if lo and hi else None  # feed salary has no unit: infer hourly vs yearly from magnitude
        set_pay(out[-1],(lo,hi,"USD",sched) if sched else None,txt_pay(out[-1]["desc"],l))
  return out
try: jobs+=(fetch_wj() if os.environ.get("WJ_LIVE","1")=="1" else [])
except Exception as e: print("wj err",e)
medsrc={(s["ats"],s["token"]) for s in src if s.get("niche")=="medical"}
for j in jobs:
  if not j.get("paid"): j["medical_src"]=tuple(j["id"].split(":")[:2]) in medsrc
# order: specific boards first; each job used once; spread across companies
order=["seattletechjobs.com","newyorktechjobs.com","latechjobs.com","houstonjobboard.com","sanfranciscojobboard.com","medicaljobboard.com","remote.biz","softwareengineeringjobs.com","programmingjobboard.com","businessjobboard.com","find.work"]
jobs.sort(key=lambda j:(not j.get("paid"),-j["published"].timestamp()))
used=set(); picks={}
# content dedupe (Oct 25 2026): Google flagged near-identical job pages ("Duplicate, Google chose different canonical").
# Same title+company on the same board within 45 days = duplicate, even if the feed gave it a new id.
def ckey(t,c): return re.sub(r"[^a-z0-9]+"," ",(t or "").lower()).strip()+"|"+re.sub(r"[^a-z0-9]+"," ",(c or "").lower()).strip()
seen_keys={}
import glob as _g
for sp in sorted(_g.glob(f"{BASE}/out/*/summary.json")):
  dd=sp.split("/")[-2]
  if dd>=TODAY: continue
  try: dd_d=dt.date.fromisoformat(dd)
  except: continue
  if (dt.date.fromisoformat(TODAY)-dd_d).days>45: continue
  for bn,rows in json.load(open(sp)).items():
    for r in rows: seen_keys.setdefault(bn,set()).add(ckey(r[0],r[1]))
for name in order:
  b=boards[name]; per_co={}; sel=[]
  for j in jobs:
    if j["id"] in used or not match(name,b,j): continue
    if j.get("paid") and j.get("wj_board")!=name and name!="find.work": continue
    if per_co.get(j["company"],0)>=2: continue
    npaid=sum(1 for x in sel if x.get("paid"))
    if j.get("paid") and npaid>=PAID_CAP: continue
    k=ckey(j["title"],j["company"])
    if k in seen_keys.setdefault(name,set()): continue
    seen_keys[name].add(k)
    sel.append(j); per_co[j["company"]]=per_co.get(j["company"],0)+1; used.add(j["id"])
    if len(sel)>=TOTAL_CAP: break
  picks[name]=sel
def jtype(j):
  c=(j.get("commit") or "").lower()
  return "parttime" if "part" in c else "contract" if "contract" in c else "internship" if "intern" in c else "fulltime"
def loclimit(j):
  if not is_remote(j): return ""
  l=j["location"].lower(); c=[]
  if re.search(r"united states|\busa?\b|\bus\b",l): c.append("United States")
  if "canada" in l: c.append("Canada")
  return ", ".join(c) or "United States"
def post_len(j):
  # Expiry (Nov 18 2026): Jobboardly counts Post length from Date posted. WhatJobs paid links go stale -> 14 days.
  # ATS rows 30 days, shorter when the ATS gives a closing date (Greenhouse application_deadline).
  if j.get("paid"): return 14
  n=30
  if j.get("deadline"): n=min(n,max(1,(j["deadline"].date()-j["published"].date()).days))
  return n
def wtype(j):
  if is_remote(j): return "remote"
  if "hybrid" in (j["workplace"]+j["location"]).lower(): return "hybrid"
  return "onsite"
os.makedirs(OUT,exist_ok=True)
hdr=["Job title","Job type","Company name","Company URL","Company logo","Job location","Office location","Location limits","Description","Apply URL","Apply email","Salary min","Salary maximum","Salary currency","Salary schedule","Highlighted","Sticky","Post length","Post state","Date posted","Category name"]
summary={}
for name,sel in picks.items():
  sel=[j for j in sel if not j.get("paid")]+[j for j in sel if j.get("paid")]  # free first, paid last (imports last = newest)
  picks[name]=sel
  with open(f"{OUT}/{name}.csv","w",newline="") as f:
    w=csv.writer(f); w.writerow(hdr)
    for j in sel:
      w.writerow([j["title"],jtype(j),j["company"],j["company_url"],"",wtype(j),(j.get("office") if wtype(j)!="remote" else "") or j["location"],loclimit(j),j["desc"],j["url"],"",
        j["smin"] if j.get("sched") else "",j["smax"] if j.get("sched") else "",j["cur"] if j.get("sched") else "",j.get("sched") or "","true" if j.get("paid") else "false","false",str(post_len(j)),"published",j["published"].date().isoformat(),""])
  summary[name]=[(j["title"],j["company"],j["location"]) for j in sel]
json.dump({n:[j["id"] for j in sel] for n,sel in picks.items()},open(f"{OUT}/ids.json","w"))
json.dump(summary,open(f"{OUT}/summary.json","w"),indent=1)
# rows.json: what mark_posted.py writes to posted_log.csv (used by gha/sweep.py to remove jobs closed at the source)
json.dump({n:[{"id":j["id"],"title":j["title"],"company":j["company"],"apply_url":j["url"],"published":j["published"].date().isoformat(),"post_length":post_len(j),"paid":bool(j.get("paid"))} for j in sel] for n,sel in picks.items()},open(f"{OUT}/rows.json","w"),indent=1)
json.dump({n:{"paid":sum(1 for j in sel if j.get("paid")),"free":sum(1 for j in sel if not j.get("paid"))} for n,sel in picks.items()},open(f"{OUT}/counts.json","w"),indent=1)
for name in order: print(name,len(picks[name]),"paid",sum(1 for j in picks[name] if j.get("paid")),"free",sum(1 for j in picks[name] if not j.get("paid")))
