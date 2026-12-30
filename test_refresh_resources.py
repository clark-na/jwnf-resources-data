import copy
import datetime as dt
import unittest
import refresh_resources as r

TODAY=dt.date(2026,12,30)
NOW="2026-12-30T16:00:00Z"
OLD="2026-12-29T16:00:00Z"
A=r.ALERTS+"/test"
P=r.PROJECTS+"/123456"
PDF=r.BASE+"/sites/nfs/files/order.pdf"

def alert_listing():
    return '''<div class="view__alerts__alert_page"><h2>Forest Alerts</h2>
      <div id="regional_alertsRegion Alerts"></div>
      <li class="wfs-alert-flag"><h3 class="alert_level--caution"><a href="'''+A+'''">Example closure</a></h3>
      <div><strong>Alert Start Date:</strong> December 10, 2026</div>
      <div><strong>Forest Order:</strong> #05-12-52-26-02</div></li></div>'''

def alert_detail(end="April 30, 2027",number="05-12-52-26-02"):
    return f'''<li class="wfs-alert-flag"><h1 class="alert_level--caution">Example closure</h1>
      <div class="usa-card__body">Closure for public safety.</div></li>
      <p><strong>Alert Start Date:</strong> December 10, 2026</p>
      <p><strong>Alert End Date:</strong> {end}</p>
      <p><strong>Order Number:</strong> {number}</p>
      <a href="{PDF}">Forest Order</a>'''

def project_listing():
    return f'''<h2>John Wayne National Forest Projects</h2><div id="projectList">
      <div class="wfs-project__teaser" data-name="Example Project" data-status="Unknown" data-purposeid="Fuels management|Recreation management">
        <h3><a href="{P}">Example Project</a></h3></div></div>'''

def project_detail(status="Unknown"):
    return f'''<div id="block-wfs-content"><h1>Example Project</h1><h2>Project Summary</h2>
       <div id="p-a1"><p><b>Current Status:</b><br>{status}</p>
       <p><b>Project Purpose:</b><br>Fuels management; Recreation management</p></div></div>'''

class Fixture:
    def __init__(self):
        self.pages={r.ALERTS:alert_listing(),A:alert_detail(),r.PROJECTS:project_listing(),P:project_detail()}
        self.pdf="FOREST ORDER NO. 05-12-52-26-02 effective December 10, 2026 through April 30, 2027."
        self.rendered=project_listing()
    def page(self,url):
        if url not in self.pages: raise r.Unavailable("Fixture unavailable")
        return r.DOM(self.pages[url]).root
    def pdf_text(self,url):
        if url!=PDF: raise r.Unavailable("Missing PDF")
        return self.pdf
    def rendered_projects(self): return r.DOM(self.rendered).root

def base_feed():
    sections={s:{"last_verified_at":OLD,"last_attempt_at":OLD,"status":"verified","items":[]} for s in ("alerts","projects","comments")}
    sections["alerts"]["items"]=[{"title":"Example closure","summary":"Previous reviewed summary","type":"caution","start_date":"December 10, 2026","end_date":"April 30, 2027","order_number":"#05-12-52-26-02","scope":"forest","url":A}]
    sections["projects"]["items"]=[{"title":"Example Project","status":"Unknown","purpose":"Fuels management · Recreation management","url":P}]
    sections["comments"]["status"]="incomplete"
    return {"schema_version":1,"sections":sections}

class Tests(unittest.TestCase):
    def run_refresh(self,api=None,feed=None):
        return r.refresh(feed or base_feed(),api or Fixture(),TODAY,lambda:NOW)

    def test_success(self):
        out,failed=self.run_refresh()
        self.assertEqual(failed,[])
        self.assertEqual(out["sections"]["alerts"]["last_verified_at"],NOW)
        self.assertEqual(out["sections"]["alerts"]["items"][0]["order_number"],"#05-12-52-26-02")
        self.assertEqual(out["sections"]["projects"]["items"],base_feed()["sections"]["projects"]["items"])
        self.assertEqual(out["sections"]["comments"],base_feed()["sections"]["comments"])

    def assert_retained(self,out,section):
        old=base_feed()["sections"][section]
        s=out["sections"][section]
        self.assertEqual(s["items"],old["items"])
        self.assertEqual(s["last_verified_at"],OLD)
        self.assertEqual(s["last_attempt_at"],NOW)
        self.assertNotEqual(s["status"],"verified")

    def test_empty_alert_list_is_not_verified(self):
        f=Fixture(); f.pages[r.ALERTS]="<h1>Empty</h1>"
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,["alerts"])
        self.assert_retained(out,"alerts")
        self.assertEqual(out["sections"]["projects"]["status"],"verified")

    def test_empty_project_list_is_not_verified(self):
        f=Fixture(); f.pages[r.PROJECTS]='<h2>John Wayne National Forest Projects</h2><div id="projectList"></div>'; f.rendered=f.pages[r.PROJECTS]
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,["projects"]); self.assert_retained(out,"projects")

    def test_js_rendered_project_list(self):
        f=Fixture(); f.pages[r.PROJECTS]='<h2>John Wayne National Forest Projects</h2><div id="projectList"></div>'
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,[])

    def test_missing_detail_retains_alerts(self):
        f=Fixture(); del f.pages[A]
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,["alerts"]); self.assert_retained(out,"alerts")
        self.assertEqual(out["sections"]["alerts"]["status"],"unavailable")

    def test_project_status_conflict(self):
        f=Fixture(); f.pages[P]=project_detail("Completed")
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,["projects"]); self.assert_retained(out,"projects")

    def test_unknown_pdf_conflict(self):
        f=Fixture(); f.pdf=f.pdf.replace("05-12-52-26-02","05-12-52-26-06")
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,["alerts"]); self.assert_retained(out,"alerts")

    def test_known_pdf_conflict(self):
        f=Fixture(); f.pdf=f.pdf.replace("05-12-52-26-02","05-12-52-26-06")
        feed=base_feed(); old=feed["sections"]["alerts"]["items"][0]
        old["order_number"]="#05-12-52-26-06"; old["summary"]="PDF 05-12-52-26-06; webpage 05-12-52-26-02."
        out,failed=self.run_refresh(f,feed)
        self.assertEqual(failed,[]); self.assertEqual(out["sections"]["alerts"]["items"][0]["summary"],old["summary"])

    def test_pdf_date_conflict(self):
        f=Fixture(); f.pdf=f.pdf.replace("April 30, 2027","April 29, 2027")
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,["alerts"]); self.assert_retained(out,"alerts")

    def test_pagination_unknown(self):
        f=Fixture(); f.pages[r.ALERTS]=alert_listing().replace('</li></div>','</li><nav class="pager"><a href="?cursor=unknown">Continue</a></nav></div>')
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,["alerts"]); self.assert_retained(out,"alerts")

    def test_expired_only_list_is_not_published_empty(self):
        f=Fixture(); f.pages[A]=alert_detail("December 11, 2026")
        out,failed=self.run_refresh(f)
        self.assertEqual(failed,["alerts"]); self.assert_retained(out,"alerts")

    def test_expired_alert_excluded(self):
        f=Fixture(); f.pages[A]=alert_detail("December 11, 2026")
        t=r.alert_teasers(r.DOM(alert_listing()).root)[0]
        self.assertIsNone(r.alert_detail(f,t,None,TODAY))

    def test_active_alert_vanishes(self):
        feed=base_feed(); extra=copy.deepcopy(feed["sections"]["alerts"]["items"][0]); extra["url"]=r.ALERTS+"/missing"; feed["sections"]["alerts"]["items"].append(extra)
        out,failed=self.run_refresh(feed=feed)
        self.assertEqual(failed,["alerts"]); self.assertEqual(out["sections"]["alerts"]["items"],feed["sections"]["alerts"]["items"])

    def test_rejects_unofficial_urls(self):
        self.assertFalse(r.alert_url("https://www.fs.usda.gov.evil.test/r05/johnwayne/alerts/test"))
        self.assertFalse(r.project_url("http://www.fs.usda.gov/r05/johnwayne/projects/123"))
        self.assertFalse(r.project_url("https://www.fs.usda.gov/r05/johnwayne/projects/123?x=1"))
        self.assertFalse(r.alert_url("https://user@www.fs.usda.gov/r05/johnwayne/alerts/test"))

    def test_bad_existing_schema_stops(self):
        feed=base_feed(); feed["schema_version"]=42
        with self.assertRaises(r.Incomplete): self.run_refresh(feed=feed)

if __name__=="__main__": unittest.main()
