import json,sys,time,urllib.request,urllib.error
def call(p,body=None):
    try: return json.loads(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8132/api/"+p,json.dumps(body).encode() if body is not None else None),timeout=60).read())
    except urllib.error.HTTPError as e: return {"HTTP":e.code,**json.loads(e.read())}
for _ in range(60):
    try: call("live"); break
    except OSError: time.sleep(1)
t0=time.time(); log=lambda *a: print(f"[{time.time()-t0:4.0f}s]",*a,flush=True)
wait=lambda s: time.sleep(max(0,s-(time.time()-t0)))
wait(5); call("plan",{"answers":{"savings":100000,"monthly":5000,"buffer":"yes","years":"10+","loss":20}}); call("lesson",{"id":"what-is-stock","score":3})
wait(60); d=call("today"); log(d["day"],d["stage"],d["analysed"],d["task"]["title"],d["demo"]["next"]); q=call("live")["quotes"]
log({s:q[s]["price"] for s in q})
log("限價買 0050", call("order",{"symbol":"0050.TW","side":"buy","shares":100,"limit":89.0}))
log("太低的 2330", call("order",{"symbol":"2330.TW","side":"buy","shares":3,"limit":1900}))
last=None
def watch(until):
    global last
    while time.time()-t0<until:
        l=call("live"); t=call("today"); key=(l["stamp"],t["day"],t["stage"],l["session"]["label"],t["task"]["title"],l["work"] is None, len(l["errors"]))
        if key!=last: last=key; log(l["session"]["label"],"|",t["day"],t["stage"],"|",t["task"]["title"],"|",l["work"],"|",l["errors"],"| breadth",l["breadth"] and (l["breadth"]["day"],l["breadth"]["live"]))
        time.sleep(1.5)
watch(100)
log("記真錢買進，停損應在盤中觸發", call("buy",{"symbol":"2317.TW","price":[r for r in call("live")["quotes"].items() if r[0]=="2317.TW"][0][1]["price"]*1.09}))
log("盤中下單 2330", call("order",{"symbol":"2330.TW","side":"buy","shares":2,"limit":call("live")["quotes"]["2330.TW"]["price"]//5*5+5}))
watch(585)
p=call("practice"); log(json.dumps({k:p[k] for k in ("accounts","positions","demo_positions","orders","curve")},ensure_ascii=False,indent=1)); [log(json.dumps(t,ensure_ascii=False)) for t in p["trades"]]
t=call("today"); log(json.dumps(t["demo"],ensure_ascii=False), t["events"], t["task"])
