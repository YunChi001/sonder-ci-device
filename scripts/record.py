#!/usr/bin/env python3
import os, re, subprocess, time, sys, xml.etree.ElementTree as ET, pathlib, json

APP=os.environ["APP_NAME"]; PKG=os.environ["PKG"]; URL=os.environ["APK_URL"]
OUT=pathlib.Path("out")/APP; OUT.mkdir(parents=True, exist_ok=True)
status={"app":APP,"pkg":PKG,"steps":[]}
def run(cmd, timeout=120, check=False):
    print("+", " ".join(cmd), flush=True)
    r=subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    print((r.stdout or "")[-2000:], (r.stderr or "")[-2000:], flush=True)
    if check and r.returncode: raise RuntimeError(f"{cmd} -> {r.returncode}")
    return r
def sh(cmd, timeout=60): return run(["adb","shell",cmd], timeout=timeout)
def shot(name):
    run(["adb","connect","localhost:5555"],timeout=20)
    run(["adb","shell","screencap","-p",f"/sdcard/{name}.png"],timeout=30)
    run(["adb","pull",f"/sdcard/{name}.png",str(OUT/f"{name}.png")],timeout=30)
    dump(name)
def dump(name):
    sh("uiautomator dump /sdcard/ui.xml",timeout=30)
    run(["adb","pull","/sdcard/ui.xml",str(OUT/f"{name}.xml")],timeout=30)
def nodes(name):
    p=OUT/f"{name}.xml"
    if not p.exists(): return []
    try: root=ET.parse(p).getroot()
    except Exception as e: print("parse",e); return []
    out=[]
    for n in root.iter("node"):
        m=re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.get("bounds",""))
        if not m: continue
        x1,y1,x2,y2=map(int,m.groups())
        out.append(dict(text=n.get("text",""),desc=n.get("content-desc",""),cls=n.get("class",""),
                        click=n.get("clickable")=="true",x=(x1+x2)//2,y=(y1+y2)//2,x1=x1,y1=y1,x2=x2,y2=y2))
    return out
def tap(x,y,label=""):
    print(f"TAP {label} {x},{y}",flush=True); status["steps"].append(f"tap {label} {x},{y}")
    sh(f"input tap {x} {y}",timeout=30); time.sleep(2.5)
def swipe(x1,y1,x2,y2,dur=450,label=""):
    print(f"SWIPE {label}",flush=True); status["steps"].append(f"swipe {label}")
    sh(f"input swipe {x1} {y1} {x2} {y2} {dur}",timeout=30); time.sleep(1.8)
def size():
    r=sh("wm size"); m=re.search(r"(\d+)x(\d+)",r.stdout)
    return (int(m.group(1)),int(m.group(2))) if m else (1080,2400)

try:
    run(["curl","-L","--fail","-o","app.apk",URL],timeout=900,check=True)
    status["apk_bytes"]=os.path.getsize("app.apk")
    r=run(["adb","install","-r","-g","app.apk"],timeout=600)
    status["install_rc"]=r.returncode; status["install_out"]=(r.stdout+r.stderr)[-500:]
    if r.returncode: raise RuntimeError("install failed")
    W,H=size(); status["screen"]=[W,H]
    # grant common perms, ignore failures
    for p in ["android.permission.POST_NOTIFICATIONS","android.permission.RECORD_AUDIO","android.permission.CAMERA"]:
        sh(f"pm grant {PKG} {p}")
    # start recording
    sh("setprop debug.hwui.renderer skiagl"); sh("setprop debug.egl.hw 0")
    r=sh(f"cmd package resolve-activity --brief {PKG}")
    if "/" not in r.stdout:
        rr=sh("pm list packages -3")
        pkgs=[l.replace("package:","").strip() for l in rr.stdout.splitlines() if l.startswith("package:")]
        print("third-party packages",pkgs)
        cand=[x for x in pkgs if x not in ("com.google.android.gms",)]
        if cand:
            globals()["PKG"]=cand[-1]; status["pkg_detected"]=PKG; print("detected pkg",PKG)
            sh("setprop debug.hwui.renderer skiagl"); sh("setprop debug.egl.hw 0")
    r=sh(f"cmd package resolve-activity --brief {PKG}")
    act=[l.strip() for l in r.stdout.splitlines() if "/" in l]
    if act: sh(f"am start -n {act[-1]}")
    else: sh(f"monkey -p {PKG} -c android.intent.category.LAUNCHER 1")
    time.sleep(9); shot("01-launch")
    rec=subprocess.Popen(["adb","shell","screenrecord","--bit-rate","8000000","--time-limit","240","/sdcard/rec.mp4"],
                         stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    time.sleep(1)
    # onboarding: tap by visible text only
    pats=[r"我已阅读并同意",r"同意并进入",r"同意并继续",r"同意",r"允许",r"开始使用",r"开始",r"继续",r"跳过",r"下一步",r"进入应用",r"进入",r"我知道了",r"完成",
          r"Agree",r"Allow",r"Get started",r"Start",r"Continue",r"Skip",r"Next",r"Done",r"OK"]
    avoid=re.compile(r"Click the button|不同意|登录|注册|API|Key|密钥|付费|购买|Login|Sign in|Sign up",re.I)
    tapped=set()
    for i in range(10):
        ns=nodes(f"0{i+1}-launch" if i==0 else f"02-onboard{i}")
        hit=None
        for pat in pats:
            for n in ns:
                t=(n["text"]+" "+n["desc"]).strip()
                if t and t not in tapped and re.search(pat,t,re.I) and not avoid.search(t) and n["y"]>H*0.25:
                    hit=(n,t); break
            if hit: break
        if not hit:
            tap(int(W*0.89),int(H*0.925),"bottom-right-arrow"); shot(f"02-onboard{i+1}"); continue
        if "All files" in hit[1] or "manage all files" in hit[1]:
            tap(hit[0]["x"],hit[0]["y"],f"onboard:{hit[1]}"); shot(f"02-onboard{i+1}")
            sh("input keyevent 4"); time.sleep(2); shot(f"02-back{i+1}"); continue
        if hit[1] not in ("Next","下一步","Continue","继续"): tapped.add(hit[1])
        tx=max(60,hit[0]["x1"]-120) if "我已阅读" in hit[1] else hit[0]["x"]
        tap(tx,hit[0]["y"],f"onboard:{hit[1]}")
        shot(f"02-onboard{i+1}")
    shot("03-home")
    # scroll main content
    for i in range(3): swipe(W//2,int(H*0.72),W//2,int(H*0.32),450,f"scroll-up{i}")
    shot("04-scrolled")
    for i in range(2): swipe(W//2,int(H*0.32),W//2,int(H*0.72),450,f"scroll-down{i}")
    # tap first list/chat item in upper-middle if clickable node exists
    ns=nodes("04-scrolled")
    cand=[n for n in ns if n["click"] and H*0.15<n["y"]<H*0.75 and (n["x2"]-n["x1"])>W*0.4]
    if cand:
        tap(cand[0]["x"],cand[0]["y"],f"item:{cand[0]['text'][:30]}"); shot("05-item")
        swipe(W//2,int(H*0.70),W//2,int(H*0.35),450,"chat-scroll")
        shot("06-chat-scroll")
    # input box: EditText node else bottom area
    ns=nodes("06-chat-scroll") or nodes("05-item") or nodes("03-home")
    ed=[n for n in ns if "EditText" in n["cls"]]
    if ed: tap(ed[0]["x"],ed[0]["y"],"edittext")
    else: tap(W//2,int(H*0.935),"bottom-input-fallback")
    time.sleep(2); shot("07-keyboard")
    sh("input text hello"); time.sleep(1.5); shot("08-typed")
    sh("input keyevent 4"); time.sleep(1.5)  # back closes keyboard
    # bottom navigation: clickable nodes near bottom, distinct x
    shot("09-before-nav"); ns=nodes("09-before-nav")
    nav=[]
    for n in sorted([n for n in ns if n["click"] and n["y"]>H*0.90],key=lambda n:n["x"]):
        if not nav or abs(n["x"]-nav[-1]["x"])>W*0.12: nav.append(n)
    if nav:
        for i,n in enumerate(nav[:5]):
            tap(n["x"],n["y"],f"nav{i}:{n['text'] or n['desc']}"); shot(f"10-nav{i}")
            swipe(W//2,int(H*0.70),W//2,int(H*0.40),400,f"nav{i}-scroll")
    else:
        for i,fx in enumerate([0.1,0.3,0.5,0.7,0.9]):
            tap(int(W*fx),int(H*0.96),f"nav-fallback{i}"); shot(f"10-nav{i}")
    shot("11-final")
    status["ok"]=True
except Exception as e:
    status["ok"]=False; status["error"]=repr(e); print("ERROR",e,flush=True)
finally:
    try:
        sh("killall -2 screenrecord",timeout=20); time.sleep(3)
        run(["adb","pull","/sdcard/rec.mp4",str(OUT/"rec.mp4")],timeout=120)
    except Exception as e: print("pull rec",e)
    try:
        r=run(["adb","logcat","-d","-t","300"],timeout=60)
        (OUT/"logcat.txt").write_text(r.stdout[-60000:])
    except Exception: pass
    (OUT/"status.json").write_text(json.dumps(status,ensure_ascii=False,indent=2))
    print(json.dumps(status,ensure_ascii=False))
sys.exit(0 if status.get("ok") else 1)
