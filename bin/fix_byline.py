"""Fix the reporter name of a published post: dateline in the 1st paragraph, byline, ACF reporter.
usage: fix_byline.py POST_ID "NAME" "DATELINE:" "ACF option" """
import sys, re, urllib.parse
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from wp_publish import *

pid, name, dateline, acf = sys.argv[1:5]
p = wp(f"/posts/{pid}", params={"context": "edit"})
c = p["content"]["raw"]
c2 = re.sub(r"<strong>[^<]{0,80}?(প্রতিনিধি|রিপোর্টার|প্রতিবেদক)\s*[:：ঃ]\s*</strong>", f"<strong>{dateline}</strong>", c, count=1)
print("dateline changed:", c2 != c)
wp(f"/posts/{pid}", {"content": c2, "meta": {"news_reporter": acf, "_news_reporter": ACF_REPORTER_KEY}}, "POST")
q = urllib.parse.urlencode({"object_id": pid, "object_type": "post", "value": name})
http(config()["site_url"].rstrip("/") + "/wp-json/cmb2/v1/boxes/reporter_information/fields/reporter_name?" + q,
     data=b"", headers=auth(), method="POST")
print("done", pid, name)
