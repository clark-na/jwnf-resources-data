#!/usr/bin/env python3
"""Deterministic, fail-closed publisher of public USFS listing data (no AI)."""
from __future__ import annotations
import argparse
import copy
import datetime as dt
import html.parser
import json
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = "https://www.fs.usda.gov"
FOREST = BASE + "/r05/johnwayne"
ALERTS, PROJECTS = FOREST + "/alerts", FOREST + "/projects"
LIMIT = 500
UA = "JWNF-TAI public volunteer resources feed (jwnf-tai.org)"
TYPES = {"information", "caution", "critical", "fire-restriction"}
DAYS = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}"
ORDER = r"\d{2}-\d{2}-\d{2}-\d{2}-\d{2}"
VOID = {"area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"}

class Incomplete(Exception): pass
class Unavailable(Incomplete): pass

def clean(s):
    return " ".join(str(s).replace("\u00a0"," ").split())

def public_text(s, limit=800):
    s = clean(s).replace("<","‹").replace(">","›")
    if len(s) > limit:
        s = s[:limit-1].rsplit(" ", 1)[0] + "…"
    return s

class Node:
    def __init__(self, tag="", attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []
    def has(self, cls): return cls in self.attrs.get("class","").split()
    def all(self, pred):
        found = []
        for n in self.children:
            if isinstance(n, Node):
                if pred(n): found.append(n)
                found.extend(n.all(pred))
        return found
    def one(self, pred, label):
        a = self.all(pred)
        if len(a) != 1: raise Incomplete(f"Expected one {label}, found {len(a)}")
        return a[0]
    def text(self):
        return clean(" ".join(c.text() if isinstance(c, Node) else c for c in self.children))

class DOM(html.parser.HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.stack = [self.root]
        self.feed(source)
        self.close()
    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in VOID: self.stack.append(node)
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID: self.handle_endtag(tag)
    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break
    def handle_data(self, data):
        if self.stack[-1].tag not in {"script","style"}:
            self.stack[-1].children.append(data)

def url_is(url, pattern, allow_query=False):
    try: u = urllib.parse.urlsplit(url)
    except ValueError: return False
    return (u.scheme == "https" and u.netloc == "www.fs.usda.gov" and not u.fragment
            and (allow_query or not u.query) and re.fullmatch(pattern,u.path) is not None)

def alert_url(url):
    return url_is(url, r"/(?:r05/(?:johnwayne/)?alerts|sanbernardino/alerts)/[a-zA-Z0-9_-]+")

def project_url(url):
    return url_is(url, r"/(?:r05/johnwayne|sanbernardino)/projects/\d+")

def require(ok, message):
    if not ok: raise Incomplete(message)

def date(value):
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try: return dt.datetime.strptime(value, fmt).date()
        except ValueError: pass
    raise Incomplete(f"Unrecognized calendar date: {value}")

def stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z")

def timestamp(value):
    try: v = dt.datetime.fromisoformat(value.replace("Z","+00:00"))
    except (ValueError, AttributeError): raise Incomplete("Invalid verification timestamp")
    require(v.tzinfo is not None, "Timestamp lacks timezone")
    return v

def label(node, name, required=True):
    vals = []
    for parent in node.all(lambda n:n.tag in {"p","div","li","dd"}):
        for n in parent.children:
            if isinstance(n,Node) and n.tag in {"strong","b"} and n.text().casefold()==name.casefold()+":":
                val = parent.text()[len(n.text()):].strip()
                vals.append(val)
    vals = list(dict.fromkeys(vals))
    if len(vals)==1: return vals[0]
    if not vals and not required: return ""
    raise Incomplete(f"Missing/ambiguous {name}")

def order_number(s):
    if not s: return ""
    m = re.fullmatch(r"#?\s*("+ORDER+r")",clean(s))
    require(m is not None, "Unrecognized order number")
    return m.group(1)

def heading(root, text):
    return any(n.text()==text for n in root.all(lambda n:n.tag in {"h1","h2","h3"}))

class Official:
    """Only official HTTPS USFS URLs; bounded responses, serial requests, no block evasion."""
    def __init__(self): self.cache = {}; self.last = 0; self.browser = None; self.manager = None
    def read(self, url, pdf=False):
        if (url,pdf) in self.cache: return self.cache[url,pdf]
        require(url_is(url, r"/[^?#]*", True), "Non-USFS document URL")
        # Reject even redirects to other hosts or non-HTTPS.
        class SafeRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if not url_is(newurl,r"/[^?#]*",True):
                    raise Incomplete("Off-domain redirect")
                return super().redirect_request(req,fp,code,msg,headers,newurl)
        delay = 0.65 - (time.monotonic()-self.last)
        if delay > 0: time.sleep(delay)
        self.last=time.monotonic()
        try:
            req=urllib.request.Request(url,headers={"User-Agent":UA,"Accept":"application/pdf" if pdf else "text/html"})
            with urllib.request.build_opener(SafeRedirect).open(req,timeout=35) as r:
                require(url_is(r.geturl(),r"/[^?#]*",True), "Unexpected destination")
                limit=30_000_000 if pdf else 5_000_000
                data=r.read(limit+1)
                require(len(data)<=limit,"Response too large")
                if pdf:
                    require(data.startswith(b"%PDF-"),"Invalid PDF response")
                    content=data
                else:
                    require("html" in r.headers.get_content_type(),"Expected HTML")
                    content=data.decode(r.headers.get_content_charset() or "utf-8",errors="strict")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise Unavailable(f"USFS fetch failed: {url} ({e})") from e
        self.cache[url,pdf]=content
        return content
    def page(self,url): return DOM(self.read(url)).root
    def rendered_projects(self):
        # Use normal browser rendering only for a successful HTML listing whose
        # projectList container is present but populated by client JavaScript.
        # A denied HTTP request is never retried through a browser.
        try:
            from playwright.sync_api import sync_playwright
            self.manager=sync_playwright().start()
            self.browser=self.manager.chromium.launch()
            page=self.browser.new_page(user_agent=UA)
            response=page.goto(PROJECTS,wait_until="domcontentloaded",timeout=45000)
            require(response is not None and response.ok and url_is(page.url,r"/r05/johnwayne/projects"),"Rendered projects request failed")
            page.locator("#projectList .wfs-project__teaser").first.wait_for(timeout=25000)
            return DOM(page.content()).root
        except Incomplete: raise
        except Exception as e: raise Incomplete("Project listing did not render: "+str(e)[:180]) from e
        finally:
            if self.browser: self.browser.close()
            if self.manager: self.manager.stop()
    def pdf_text(self,url):
        data=self.read(url,pdf=True)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"order.pdf"
            path.write_bytes(data)
            res=subprocess.run(["pdftotext","-f","1","-l","2","-layout",str(path),"-"],capture_output=True,timeout=30,check=False)
            require(res.returncode==0,"Could not read official order PDF")
            return clean(res.stdout.decode("utf-8",errors="replace"))

def paginate(first, page_fn, root_pred, collect):
    """Follow explicitly marked next pages, fail on unrecognized pager shape."""
    queue=[first]; seen=set(); collected=[]
    while queue:
        url=queue.pop(0)
        require(url not in seen and len(seen)<30,"Repeated/excessive pagination")
        seen.add(url)
        doc=page_fn(url)
        root=doc.one(root_pred,"official listing")
        collected.extend(collect(root))
        require(len(collected)<=LIMIT,"Excessive records")
        for pager in root.all(lambda n:n.has("pager") or n.has("usa-pagination")):
            links=pager.all(lambda n:n.tag=="a" and n.attrs.get("href"))
            forward=[n for n in links if "next" in n.attrs.get("rel","").lower().split() or "next" in n.text().lower() or "next" in n.attrs.get("aria-label","").lower()]
            for link in forward:
                nxt=urllib.parse.urljoin(url,link.attrs["href"])
                require(url_is(nxt,re.escape(urllib.parse.urlsplit(first).path),True),"Unexpected pagination link")
                if nxt not in seen and nxt not in queue: queue.append(nxt)
            # Numbered page links are also explicit; normalize fragment-free hrefs.
            for link in links:
                href=link.attrs["href"]; nxt=urllib.parse.urljoin(url,href)
                if url_is(nxt,re.escape(urllib.parse.urlsplit(first).path),True) and "page=" in urllib.parse.urlsplit(nxt).query:
                    if nxt not in seen and nxt not in queue: queue.append(nxt)
                elif link in forward:
                    raise Incomplete("Unsupported next page")
            require(not links or any("page=" in n.attrs["href"] for n in links) or bool(forward),"Unrecognized listing pager")
    return collected

def alert_teasers(root):
    require(heading(root,"Forest Alerts"),"Forest Alerts heading missing")
    region=root.all(lambda n:n.attrs.get("id","").startswith("regional_alerts"))
    require(len(region)==1,"Regional alerts listing missing")
    cards=root.all(lambda n:n.has("wfs-alert-flag"))
    result=[]
    for card in cards:
        # The alerts key has cards but no links: skip only those known key cards.
        h=card.all(lambda n:n.tag=="h3" and any(c.startswith("alert_level--") for c in n.attrs.get("class","").split()))
        require(len(h)==1,"Alert card heading missing")
        a=h[0].all(lambda n:n.tag=="a")
        if not a:
            require(h[0].text().lower().replace(" ","-") in TYPES,"Alert card has no detail URL")
            continue
        require(len(a)==1 and a[0].attrs.get("href"),"Invalid alert link")
        url=urllib.parse.urljoin(ALERTS,a[0].attrs["href"])
        require(alert_url(url),"Unexpected alert URL")
        typ=[c.removeprefix("alert_level--") for c in h[0].attrs["class"].split() if c.startswith("alert_level--")]
        require(len(typ)==1 and typ[0] in TYPES,"Unrecognized alert level")
        result.append({"title":a[0].text(),"url":url,"type":typ[0],"scope":"region" if "/r05/alerts/" in url else "forest",
                       "start_date":label(card,"Alert Start Date"),"order_number":order_number(label(card,"Forest Order",False))})
    # Fail on empty even when listing is reachable; no false deletion.
    require(any(r["scope"]=="forest" for r in result),"No forest alert records located")
    # Region pagination is a separate Drupal view, so do not silently ignore it.
    require(not region[0].all(lambda n:n.has("pager") or n.has("usa-pagination")),"Regional alerts pagination needs review")
    return result

def alert_detail(api,teaser,prior,today):
    url=teaser["url"]; doc=api.page(url)
    card=doc.one(lambda n:n.has("wfs-alert-flag"),"alert detail card")
    h=card.one(lambda n:n.tag=="h1","alert title")
    require(h.text()==teaser["title"] and h.has("alert_level--"+teaser["type"]),"List/detail title or type conflict")
    start=label(doc,"Alert Start Date")
    end=label(doc,"Alert End Date",False)
    require(date(start)==date(teaser["start_date"]),"List/detail start date conflict")
    if end:
        if end.casefold() in {"n/a","none","not applicable"}: end=""
        else: require(date(end)>=date(start),"Alert end before start")
    source_order=order_number(label(doc,"Order Number",False))
    require(source_order==teaser["order_number"],"List/detail forest order conflict")
    if end and date(end)<today:
        return None
    summary=card.one(lambda n:n.has("usa-card__body"),"alert description").text()
    require(bool(summary),"Missing alert description")
    number=source_order
    note=""
    # Download only bounded official PDF documents explicitly identified as forest
    # orders; public maps/exhibits remain accessible through the source page.
    pdfs=[]
    for link in doc.all(lambda n:n.tag=="a" and n.attrs.get("href")):
        if "forest order" not in link.text().lower(): continue
        linkurl=urllib.parse.urljoin(url,link.attrs["href"])
        if not urllib.parse.urlsplit(linkurl).path.lower().endswith(".pdf"): continue
        require(url_is(linkurl,r"/[^?#]*\.pdf"),"Unexpected order PDF URL")
        if linkurl not in pdfs: pdfs.append(linkurl)
    if number:
        require(bool(pdfs),"Order number is present but no linked forest order PDF was found")
    for pdf in pdfs:
        content=api.pdf_text(pdf)
        matches=re.findall(r"FOREST\s+ORDER\s*(?:NO\.?|NUMBER|#)?\s*("+ORDER+r")",content,re.I)
        ids=list(dict.fromkeys(matches))
        require(len(ids)==1,"Order PDF number not uniquely confirmed")
        parsed=ids[0]
        if number and parsed!=number:
            # Only accept the previously reviewed discrepancy, not a new one.
            require(prior and prior.get("order_number","").lstrip("#")==parsed and source_order in prior.get("summary",""),"New discrepancy between webpage and order PDF")
            note=f" Linked order PDF identifies {parsed}; webpage lists {source_order}. Consult the official order."
        number=parsed
        # Validate explicit effective ranges when they are identifiable.
        period=re.search(r"(?:effective|in effect)(?:\s+(?:from|on))?\s+("+DAYS+r")\s+(?:through|until|to)\s+("+DAYS+r")",content,re.I)
        if period:
            require(date(period[1].title())==date(start),"Order PDF start date conflicts with alert")
            require(end and date(period[2].title())==date(end),"Order PDF end date conflicts with alert")
    # Keep the existing reviewed explanatory text only if all source fields match
    # and its PDF discrepancy has just been rechecked. Otherwise use source text.
    if note and prior: summary=prior["summary"]
    else:
        summary=public_text(summary,520)
        if number: summary+=" Consult the official order for the exact restrictions and exemptions."
    return {"title":public_text(teaser["title"],250),"summary":public_text(summary,800),"type":teaser["type"],
            "start_date":start,"end_date":end or "N/A","order_number":("#"+number) if number else "",
            "scope":teaser["scope"],"url":url}

def dedupe(records):
    by={}
    for r in records:
        key=r["url"]
        require(key not in by or by[key]==r,"Conflicting duplicate URL")
        by[key]=r
    return list(by.values())

def review_alerts(api,previous,today):
    teasers=dedupe(paginate(ALERTS,api.page,lambda n:n.has("view__alerts__alert_page"),alert_teasers))
    old={r["url"]:r for r in previous}
    items=[]
    for t in teasers:
        r=alert_detail(api,t,old.get(t["url"]),today)
        if r: items.append(r)
    require(bool(items),"Empty active alerts; manual review required")
    # A suddenly absent, unexpired alert is not an authoritative cancellation.
    discovered={t["url"] for t in teasers}
    for r in previous:
        if r["url"] not in discovered and (r["end_date"]=="N/A" or date(r["end_date"])>=today):
            raise Incomplete("Previously active alert no longer listed: "+r["title"])
    return items

def project_teasers(root):
    result=[]
    cards=root.all(lambda n:n.has("wfs-project__teaser"))
    all_links=root.all(lambda n:n.tag=="a" and n.attrs.get("href"))
    require(len(cards)>0,"No project records located")
    require(len(all_links)==len(cards),"Unrecognized links in project listing")
    for card in cards:
        a=card.one(lambda n:n.tag=="a","project URL")
        url=urllib.parse.urljoin(PROJECTS,a.attrs.get("href",""))
        require(project_url(url),"Unexpected project URL")
        t=clean(card.attrs.get("data-name","")); s=clean(card.attrs.get("data-status",""))
        p=" · ".join(clean(x) for x in card.attrs.get("data-purposeid","").split("|") if clean(x))
        require(t and t==a.text() and s and p,"Incomplete project title/status/purpose")
        result.append({"title":t,"status":s,"purpose":p,"url":url})
    return result

def project_detail(api,item):
    doc=api.page(item["url"])
    main=doc.one(lambda n:n.attrs.get("id")=="block-wfs-content","project detail content")
    require(main.one(lambda n:n.tag=="h1","project title").text()==item["title"],"Project title conflict")
    require(heading(main,"Project Summary"),"Project summary missing")
    overview=main.one(lambda n:n.attrs.get("id")=="p-a1","project overview")
    require(label(overview,"Current Status")==item["status"],"Project status conflict")
    p=label(overview,"Project Purpose")
    canon=lambda s:sorted(clean(x).casefold() for x in re.split(r"[;|·]",s) if clean(x))
    require(canon(p)==canon(item["purpose"]),"Project purpose conflict")
    # Project documents and comments may be independently inaccessible. The project
    # listing's explicit name/status/purpose are still verified; comments aren't.
    return {k:public_text(v,500) if k!="url" else v for k,v in item.items()}

def review_projects(api,previous,today):
    raw=api.page(PROJECTS)
    root=raw.one(lambda n:n.attrs.get("id")=="projectList","project listing")
    if not root.all(lambda n:n.has("wfs-project__teaser")):
        require(heading(raw,"John Wayne National Forest Projects"),"Project listing structure changed")
        raw=api.rendered_projects()
        root=raw.one(lambda n:n.attrs.get("id")=="projectList","rendered project listing")
    require(not raw.all(lambda n:n.has("pager") or n.has("usa-pagination")),"Project pagination needs review")
    records=dedupe(project_teasers(root))
    require(len(records)<=LIMIT,"Excessive projects")
    return [project_detail(api,r) for r in records]

def validate(feed):
    require(feed.get("schema_version")==1 and set(feed.get("sections",{}))=={"alerts","projects","comments"},"Unexpected feed schema")
    for name, sec in feed["sections"].items():
        require(set(sec)=={"last_verified_at","last_attempt_at","status","items"},"Unexpected section schema")
        verified=timestamp(sec["last_verified_at"]); attempted=timestamp(sec["last_attempt_at"])
        require(verified<=attempted,"Verification later than attempt")
        require(sec["status"] in {"verified","incomplete","unavailable"},"Invalid section status")
        require(isinstance(sec["items"],list) and len(sec["items"])<=LIMIT,"Invalid item collection")
        urls=set()
        for r in sec["items"]:
            require(isinstance(r,dict),"Invalid record")
            expected={"alerts":{"title","summary","type","start_date","end_date","order_number","scope","url"},"projects":{"title","status","purpose","url"},"comments":{"title","deadline","closes_at","scope","type","url"}}[name]
            require(set(r)==expected,"Unrecognized item schema")
            require(all(isinstance(v,str) and len(v)<=2000 and "<" not in v and ">" not in v for v in r.values()),"Invalid text")
            require(bool(r["title"]),"Empty title")
            require(r["url"] not in urls,"Duplicate URL"); urls.add(r["url"])
            if name=="alerts":
                require(alert_url(r["url"]) and r["type"] in TYPES and r["scope"] in {"forest","region"},"Invalid alert")
                start=date(r["start_date"])
                if r["end_date"]!="N/A": require(date(r["end_date"])>=start,"Invalid alert dates")
                order_number(r["order_number"])
                require(bool(r["summary"]),"Empty summary")
            elif name=="projects":
                require(project_url(r["url"]) and r["status"] and r["purpose"],"Invalid project")
            else:
                u=urllib.parse.urlsplit(r["url"])
                require(u.scheme=="https" and u.netloc in {"www.fs.usda.gov","nfs.fs2c.usda.gov","cara.fs2c.usda.gov","nexus.fs2c.usda.gov","www.regulations.gov","regulations.gov","www.federalregister.gov","federalregister.gov"},"Invalid comment URL")
                timestamp(r["closes_at"])
    return feed

def refresh(feed,api,today=None,now=stamp):
    result=copy.deepcopy(validate(feed))
    today=today or dt.datetime.now(ZoneInfo("America/Los_Angeles")).date()
    failures=[]
    for name,review in (("alerts",review_alerts),("projects",review_projects)):
        sec=result["sections"][name]
        try:
            items=review(api,sec["items"],today)
            t=now()
            candidate={"status":"verified","last_verified_at":t,"last_attempt_at":t,"items":items}
            probe=copy.deepcopy(result); probe["sections"][name]=candidate; validate(probe)
            result["sections"][name]=candidate
            print(f"{name}: verified ({len(items)} records)")
        except Incomplete as e:
            sec["status"]="unavailable" if isinstance(e,Unavailable) else "incomplete"
            sec["last_attempt_at"]=now()
            failures.append(name)
            print(f"{name}: {sec['status']}; retained previous records and verification date ({e})")
    print("comments: not attempted; existing data and warning preserved")
    return validate(result),failures

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--input",type=Path,default=Path("resources.json"))
    ap.add_argument("--output",type=Path,default=Path("candidate.json"))
    args=ap.parse_args()
    result,failures=refresh(json.loads(args.input.read_text()),Official())
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    # Distinguish a validated partial result from a fatal exception.
    return 2 if failures else 0

if __name__=="__main__": raise SystemExit(main())
