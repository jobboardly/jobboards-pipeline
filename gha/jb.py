"""Shared Playwright helpers for Jobboardly (app.jobboardly.com). Selectors from read-only UI inspections on Nov 18 2026:
- login: /session/new, #email, #password, button "Sign in" (email+password, no 2FA seen)
- board switch: avatar #alpine-menu-button-1 -> menu #alpine-menu-items-1 -> <button> per board (current board has no button);
  POSTs and redirects to / with a "Board changed" toast; the "View board" link then points at the board's domain.
  A fresh sign-in may land on any board, so always switch explicitly.
- CSV import: /csv_imports/new, file input #csv_import_file, button "Start Import"; result page /csv_imports/<id>
  with "Total rows", "Jobs imported", "State" (Completed).
- Jobs admin: /jobs?filter=published&q=<title> (GET), rows tr#row_job_<id>, a "Manage" link per row -> /jobs/<slug>;
  the Manage page shows the Application URL and buttons "Hide", "Expire", "Delete job" (Delete opens an in-page dialog).
"""
import os,re,time
APP="https://app.jobboardly.com"
BOARDS={  # file/board key -> display name in the avatar menu (pipeline/board_ids.md)
 "softwareengineeringjobs.com":"Software Engineering Jobs","sanfranciscojobboard.com":"San Francisco Job Board",
 "latechjobs.com":"LA Tech Jobs","newyorktechjobs.com":"New York Tech Jobs","seattletechjobs.com":"Seattle Tech Jobs",
 "find.work":"Find Work","remote.biz":"Remote Jobs - Remote.Biz","medicaljobboard.com":"Medical Job Board",
 "businessjobboard.com":"Business Job Board","programmingjobboard.com":"Programming Job Board","houstonjobboard.com":"Houston Job Board"}
BOARD_IDS={"softwareengineeringjobs.com":1460,"sanfranciscojobboard.com":1458,"latechjobs.com":1457,"newyorktechjobs.com":1456,
 "seattletechjobs.com":1455,"find.work":1392,"remote.biz":1388,"medicaljobboard.com":1387,"businessjobboard.com":1386,
 "programmingjobboard.com":1385,"houstonjobboard.com":1468}
SHOTS=os.environ.get("SHOT_DIR","gha_shots")

def shot(page,name):
  try:
    os.makedirs(SHOTS,exist_ok=True); page.screenshot(path=f"{SHOTS}/{int(time.time())}_{name}.png",full_page=True)
  except Exception: pass

def launch(p):
  b=p.chromium.launch(headless=os.environ.get("HEADFUL")!="1")
  ctx=b.new_context(viewport={"width":1400,"height":1000},user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36")
  ctx.set_default_timeout(30000)
  page=ctx.new_page()
  page.on("dialog",lambda d:d.accept())  # in case an action uses a native confirm()
  return b,page

def login(page):
  email=os.environ["JOBBOARDLY_EMAIL"]; pw=os.environ["JOBBOARDLY_PASSWORD"]
  page.goto(f"{APP}/session/new")
  if "/session/new" not in page.url and page.locator("#alpine-menu-button-1").count(): return  # already signed in
  page.fill("#email",email); page.fill("#password",pw)
  page.get_by_role("button",name=re.compile(r"^\s*Sign in\s*$",re.I)).click()
  page.wait_for_load_state("networkidle")
  if "/session" in page.url or not page.locator("#alpine-menu-button-1").count():
    shot(page,"login_failed"); raise RuntimeError("Jobboardly login failed (still on %s)"%page.url)

def current_board_href(page):
  l=page.get_by_role("link",name=re.compile(r"View board",re.I))
  return (l.first.get_attribute("href") or "") if l.count() else ""

def _on_board(page,board):
  return board.lower() in current_board_href(page).lower()

def switch_board(page,board):
  page.goto(f"{APP}/"); page.wait_for_load_state("networkidle")
  if _on_board(page,board): return
  name=BOARDS[board]; prefix=re.escape(name[:12])
  for attempt in range(4):
    page.wait_for_timeout(1500)  # let "Signed in"/"Board changed" toasts settle; they can cover the avatar
    page.locator("#alpine-menu-button-1").click(force=attempt>0)
    menu=page.locator("#alpine-menu-items-1")
    btn=menu.get_by_role("button",name=re.compile("^\\s*"+prefix,re.I))
    if btn.count()==0:
      page.keyboard.press("Escape")
      if _on_board(page,board): return
      continue
    try: btn.first.click(timeout=10000,force=attempt>0)
    except Exception:  # Nov 20 2026: menu still animating ("not stable"/"not visible"); close, reload, retry
      page.keyboard.press("Escape"); page.goto(f"{APP}/"); page.wait_for_load_state("networkidle")
      if _on_board(page,board): return
      continue
    page.wait_for_load_state("networkidle")
    if _on_board(page,board): return
  shot(page,f"switch_failed_{board}")
  raise RuntimeError(f"could not switch to board {board} (View board -> {current_board_href(page)})")
