import json,urllib.request,concurrent.futures as cf
gh="airbnb stripe dropbox lyft figma discord robinhood databricks datadog gitlab cloudflare twilio instacart pinterest reddit asana airtable brex chime affirm samsara anthropic scaleai elastic mongodb okta squarespace etsy peloton duolingo nuro oscar himshers tempus flatironhealth zocdoc carbonhealth devotedhealth cityblockhealth doordashusa coinbase gusto lattice webflow vercel postman toast hubspotjobs zoominfo grammarly faire sofi nerdwallet marqeta carta plaid rippling benchling verily headway springhealth includedhealth modernhealth twodots axon anduril spacex relativity hingehealth commure abridge alma cerebral talkspace nomihealth butterflynetwork ginkgobioworks 23andme formlabs wayfair hubspot mercury navan grubhub roblox snowflake unity zscaler newrelic sumologic intercom amplitude mixpanel segment calendly gemini kraken chainalysis addepar betterment wealthfront justworks ziprecruiter yext squarespace compass opendoor offerpad blend better pagerduty fastly netlify digitalocean linode vimeo nextdoor thumbtack poshmark stitchfix thredup glossier allbirds warbyparker casper".split()
lv="palantir spotify eventbrite netflix plaid attentive kraken outreach whoop wealthsimple shopify veeva cruise zoox".split()
ab="openai notion ramp linear deel retool replit ashby clickup vanta posthog zapier docker supabase sentry airwallex mistral cohere perplexity elevenlabs runway harvey".split()
def g(t):
  try:
    d=json.load(urllib.request.urlopen(f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs",timeout=20));return ("gh",t,len(d.get("jobs",[])))
  except Exception as e: return ("gh",t,-1)
def l(t):
  try:
    d=json.load(urllib.request.urlopen(f"https://api.lever.co/v0/postings/{t}?mode=json",timeout=20));return ("lv",t,len(d))
  except Exception: return ("lv",t,-1)
def a(t):
  try:
    d=json.load(urllib.request.urlopen(f"https://api.ashbyhq.com/posting-api/job-board/{t}?includeCompensation=true",timeout=20));return ("ab",t,len(d.get("jobs",[])))
  except Exception: return ("ab",t,-1)
with cf.ThreadPoolExecutor(30) as ex:
  r=list(ex.map(g,gh))+list(ex.map(l,lv))+list(ex.map(a,ab))
ok=[x for x in r if x[2]>0]
print("OK",ok);print("BAD",[x[:2] for x in r if x[2]<=0])
json.dump(ok,open("sources_ok.json","w"))
