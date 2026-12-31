"""SECURE360 MT.3 Windows field adapter queue. Standard library only; run as device Windows user.
No hardware driver is supplied. Adapter input must contain a real, locally matched event.
"""
import argparse,ctypes,datetime as dt,getpass,json,os,re,ssl,sys,tempfile,uuid
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,HTTPRedirectHandler,HTTPSHandler,ProxyHandler
from urllib.error import HTTPError,URLError

class Blob(ctypes.Structure):
    _fields_=[("cbData",wintypes.DWORD),("pbData",ctypes.POINTER(ctypes.c_ubyte))]
def crypt(data,encrypt):
    if os.name!="nt":raise RuntimeError("Windows CurrentUser DPAPI is required.")
    buf=(ctypes.c_ubyte*len(data)).from_buffer_copy(data)
    inp=Blob(len(data),ctypes.cast(buf,ctypes.POINTER(ctypes.c_ubyte)));out=Blob()
    crypt32=ctypes.WinDLL("crypt32",use_last_error=True);kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    fn=crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    fn.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    fn.restype=wintypes.BOOL
    kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
    if not fn(ctypes.byref(inp),None,None,None,None,1,ctypes.byref(out)):raise OSError("DPAPI operation failed.")
    try:return ctypes.string_at(out.pbData,out.cbData)
    finally:kernel.LocalFree(ctypes.cast(out.pbData,ctypes.c_void_p))
def pack(obj):return json.dumps(obj,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
def put(path,obj):
    encrypted=crypt(pack(obj),True)
    fd,name=tempfile.mkstemp(dir=path.parent,prefix=".tmp-")
    try:
        with os.fdopen(fd,"wb") as f:f.write(encrypted);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)
def read(path):return json.loads(crypt(path.read_bytes(),False))
def base_url(value,local=False):
    u=urlsplit(value)
    if u.username or u.password or u.query or u.fragment or u.path not in ("","/") or not u.hostname:raise ValueError("Use server origin only.")
    if u.scheme!="https" and not (local and u.scheme=="http" and u.hostname in ("127.0.0.1","localhost")):raise ValueError("HTTPS is required except explicit loopback development.")
    return value.rstrip("/")
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None
def exchange(config,path,data=None):
    root=base_url(config["url"],config["local"])
    opener=build_opener(ProxyHandler({}),HTTPSHandler(context=ssl.create_default_context()),NoRedirect())
    request=Request(root+path,data=None if data is None else pack(data),headers={"Authorization":"Bearer "+config["token"],"Content-Type":"application/json","Accept":"application/json"},method="GET" if data is None else "POST")
    with opener.open(request,timeout=15) as response:
        raw=response.read(131073)
        if len(raw)>131072:raise ValueError("Response too large.")
        return json.loads(raw)
def validate(event):
    required={"event_id","attendance_id","employee_id","method","direction","captured_at"}
    allowed=required|{"latitude","longitude","accuracy_m","subject_reference"}
    if type(event) is not dict or not required.issubset(event) or set(event)-allowed:raise ValueError("Invalid event keys. No raw card IDs, fingerprint data or images.")
    if str(uuid.UUID(event["event_id"]))!=event["event_id"]:raise ValueError("Canonical event UUID required.")
    if any(type(event[k]) is not int or not 0<event[k]<=9223372036854775807 for k in ("attendance_id","employee_id")):raise ValueError("Invalid roster identifiers.")
    if event["method"] not in ("gps","nfc","biometric") or event["direction"] not in ("in","out"):raise ValueError("Invalid method or direction.")
    stamp=dt.datetime.fromisoformat(event["captured_at"].replace("Z","+00:00"))
    if stamp.utcoffset() is None:raise ValueError("Actual capture timestamp must contain offset.")
    coords={"latitude","longitude","accuracy_m"};present=coords&set(event)
    if (present and present!=coords) or (event["method"]=="gps" and present!=coords):raise ValueError("GPS requires all coordinate fields.")
    if any(not isinstance(event[k],str) or not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?",event[k]) or len(event[k])>30 for k in present):raise ValueError("Invalid decimal coordinate strings.")
    if event["method"]!="gps":
        if not isinstance(event.get("subject_reference"),str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}",event["subject_reference"]):raise ValueError("Use only approved opaque subject reference.")
    elif "subject_reference" in event:raise ValueError("GPS does not use subject references.")
    if len(pack(event))>8192:raise ValueError("Event too large.")
    return event
def input_json():
    def unique(pairs):
        obj={}
        for k,v in pairs:
            if k in obj:raise ValueError("Duplicate JSON key.")
            obj[k]=v
        return obj
    raw=sys.stdin.buffer.read(8193)
    if len(raw)>8192:raise ValueError("Event too large.")
    return validate(json.loads(raw.decode("utf-8"),object_pairs_hook=unique))
def main():
    ps=argparse.ArgumentParser(description=__doc__)
    ps.add_argument("--profile",default="default")
    cmds=ps.add_subparsers(dest="cmd",required=True)
    p=cmds.add_parser("init");p.add_argument("--allow-local-http",action="store_true")
    p=cmds.add_parser("roster");p.add_argument("--date",required=True)
    cmds.add_parser("enqueue-adapter");cmds.add_parser("sync");cmds.add_parser("status")
    a=ps.parse_args()
    if os.name!="nt":raise RuntimeError("This encrypted queue requires Windows.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}",a.profile):raise ValueError("Invalid profile name.")
    root=Path(os.environ["LOCALAPPDATA"])/"SECURE360"/"FieldCapture"/a.profile
    root.mkdir(parents=True,exist_ok=True)
    queue=root/"queue";receipts=root/"receipts";queue.mkdir(exist_ok=True);receipts.mkdir(exist_ok=True);conf=root/"device.dpapi"
    if a.cmd=="init":
        if conf.exists():raise ValueError("Profile already configured. Use a different profile for another device.")
        if not sys.stdin.isatty():raise ValueError("Interactive console required for credential.")
        url=base_url(input("SECURE360 origin: ").strip(),a.allow_local_http)
        token=getpass.getpass("Device credential (hidden): ").strip()
        if not re.fullmatch(r"[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}",token):raise ValueError("Invalid credential format.")
        put(conf,{"url":url,"token":token,"local":a.allow_local_http});print("Encrypted profile configured.");return
    if a.cmd=="status":
        print("Pending:",len(list(queue.glob("*.dpapi"))),"Receipts:",len(list(receipts.glob("*.dpapi"))));return
    config=read(conf)
    if a.cmd=="roster":
        day=dt.date.fromisoformat(a.date)
        print(json.dumps(exchange(config,"/api/field-sync/v1/roster/?date="+day.isoformat()),indent=2));return
    if a.cmd=="enqueue-adapter":
        event=input_json();name=event["event_id"]+".dpapi";path=queue/name
        if (receipts/name).exists():raise ValueError("Event already has a receipt; do not requeue.")
        if path.exists():
            if pack(read(path))!=pack(event):raise ValueError("Event identifier conflicts with existing queue item.")
        else:put(path,event)
        print("Encrypted event queued. No attendance or payroll has been approved.");return
    for path in sorted(queue.glob("*.dpapi")):
        try:
            event=validate(read(path));result=exchange(config,"/api/field-sync/v1/events/",event)
            if result.get("event_id")!=event["event_id"] or result.get("state") not in ("candidate","exception") or result.get("status") not in ("accepted","duplicate"):raise ValueError("Unconfirmed receipt.")
            put(receipts/path.name,result);path.unlink();print("Receipt",int(result["capture_id"]),result["state"])
        except HTTPError as e:print("Pending retained; HTTP",e.code)
        except (URLError,OSError,ValueError,KeyError,TypeError):print("Pending retained; transport, encryption or receipt error.")
    print("Pending remaining:",len(list(queue.glob("*.dpapi"))))
if __name__=="__main__":
    try:main()
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,URLError) as e:
        # Never print raw events, tokens, URLs, or server error bodies.
        print("Field client stopped:",type(e).__name__,file=sys.stderr);sys.exit(2)
