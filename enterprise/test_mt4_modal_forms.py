"""Synthetic checks for presentation-only modal forms and unchanged scope."""
from html.parser import HTMLParser
from django.test import TestCase, Client
from django.urls import reverse
from enterprise import test_mt2

class ModalForms(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.current=None
        self.forms={}
        self.triggers={}
        self.feed(text)
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag=="dialog" and "s360-dialog" in a.get("class","").split():
            self.current=a["id"]
            self.forms[self.current]={"dialog":a,"form":None,"inputs":[],"buttons":[]}
        if tag=="button" and "data-s360-open" in a:
            self.triggers[a["data-s360-open"]]=a
        if self.current:
            item=self.forms[self.current]
            if tag=="form":item["form"]=a
            elif tag=="input":item["inputs"].append(a)
            elif tag=="button":item["buttons"].append(a)
    def handle_endtag(self, tag):
        if tag=="dialog":self.current=None

class ModalWorkspaceTests(TestCase):
    # Reuse the fixture contract without inheriting and duplicating MT.2 tests.
    ref = test_mt2.MT2Tests.ref

    def setUp(self):
        test_mt2.MT2Tests.setUp(self)
    def parse(self,response,actions):
        self.assertEqual(response.status_code,200)
        p=ModalForms(response.content.decode())
        required={"s360-"+a.replace("_","-") for a in actions}
        self.assertEqual(set(p.forms),required)
        self.assertEqual(set(p.triggers),required)
        for key,row in p.forms.items():
            self.assertEqual(p.triggers[key]["type"],"button")
            self.assertEqual(p.triggers[key]["aria-controls"],key)
            self.assertIn("open",row["dialog"]) # progressive-enhancement fallback
            self.assertEqual(row["dialog"]["aria-labelledby"],key+"-title")
            self.assertEqual(row["form"]["method"],"post")
            self.assertEqual(sum(e.get("name")=="csrfmiddlewaretoken" for e in row["inputs"]),1)
            self.assertEqual(sum(b.get("type")=="submit" for b in row["buttons"]),1)
            self.assertTrue(any(b.get("type")=="button" and "data-s360-close" in b for b in row["buttons"]))
            if key!="s360-register":
                self.assertEqual([e["value"] for e in row["inputs"] if e.get("name")=="action"],[key[5:].replace("-","_")])
        return p
    def test_tenant_company_forms_and_scope(self):
        path=reverse("mt1_tenant",args=[self.a.pk])
        p=self.parse(self.client.get(path),["profile","structure","role"])
        self.assertEqual(next(x["value"] for x in p.forms["s360-profile"]["inputs"] if x.get("name")=="name"),self.a.name)
        self.assertEqual(self.client.get(reverse("mt1_tenant",args=[self.b.pk])).status_code,403)
    def test_platform_forms_only_control_plane(self):
        self.client.force_login(self.platform)
        self.parse(self.client.get(reverse("mt1_home")),["register"])
        self.parse(self.client.get(reverse("mt1_tenant",args=[self.a.pk])),["subscription","appoint","invite","resend"])
        self.assertEqual(self.client.post(reverse("mt1_tenant",args=[self.a.pk]),{"action":"profile","name":"Forbidden"}).status_code,403)
    def test_reference_catalogue_role_visibility(self):
        path=reverse("mt2_catalogue")
        self.parse(self.client.get(path),[])
        self.client.force_login(self.platform)
        self.parse(self.client.get(path),["currency","country"])
    def test_localization_invalid_post_reopens_correct_dialog(self):
        path=reverse("mt2_tenant",args=[self.a.pk])
        self.parse(self.client.get(path),["profile","rule","rate","preview"])
        p=self.parse(self.client.post(path,{"action":"profile"}),["profile","rule","rate","preview"])
        self.assertEqual(p.forms["s360-profile"]["dialog"]["data-auto-open"],"true")
        self.assertNotEqual(p.forms["s360-rate"]["dialog"]["data-auto-open"],"true")
        self.client.force_login(self.platform)
        self.parse(self.client.get(path),[])
    def test_field_control_invalid_post_reopens_and_support_readonly(self):
        path=reverse("mt3_control",args=[self.a.pk])
        actions=["policy","device","revoke_device","subject","revoke_subject"]
        self.parse(self.client.get(path),actions)
        p=self.parse(self.client.post(path,{"action":"device"}),actions)
        self.assertEqual(p.forms["s360-device"]["dialog"]["data-auto-open"],"true")
        self.assertNotEqual(p.forms["s360-policy"]["dialog"]["data-auto-open"],"true")
        self.client.force_login(self.platform)
        self.parse(self.client.get(path),[])
    def test_tenant_mutation_csrf_still_enforced(self):
        c=Client(enforce_csrf_checks=True)
        c.force_login(self.tenant)
        self.assertEqual(c.post(reverse("mt1_tenant",args=[self.a.pk]),{"action":"profile","name":"FORBIDDEN"}).status_code,403)
