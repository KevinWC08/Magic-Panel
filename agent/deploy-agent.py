#!/usr/bin/env python3
import json, os, socket, subprocess, threading, time, secrets, shutil, urllib.request, zipfile
from pathlib import Path
S=Path("/run/trojan-panel-deploy.sock"); D=Path("/var/lib/trojan-panel"); C=D/"deployment.json"; J=D/"deployment-jobs.json"; H=Path("/root/trojan-go"); F=H/"config.json"; busy=False; lock=threading.Lock()
def cmd(a,t=300): return subprocess.run(a,text=True,capture_output=True,timeout=t)
def readj():
 try:return json.loads(J.read_text())
 except:return []
def writej(x):
 J.write_text(json.dumps(x[:30],ensure_ascii=False,indent=2)+"\n"); os.chmod(J,0o644)
def event(job,n,ok,m):
 x=readj()
 for q in x:
  if q["id"]==job["id"]: q["steps"].append({"name":n,"ok":ok,"message":m,"time":int(time.time())});q["updated_at"]=int(time.time())
 writej(x)
def deploy():
 global busy
 job={"id":secrets.token_hex(8),"kind":"一键配置服务器","status":"running","created_at":int(time.time()),"updated_at":int(time.time()),"steps":[]}; x=readj();x.insert(0,job);writej(x)
 try:
  c=json.loads(C.read_text());d=c["domain"];e=c["certbot_email"];event(job,"开始配置",True,d)
  if not shutil.which("certbot"):
   r=cmd(["apt-get","update"]);
   if r.returncode:raise RuntimeError(r.stderr[-300:])
   r=cmd(["apt-get","install","-y","certbot"]);
   if r.returncode:raise RuntimeError(r.stderr[-300:])
  event(job,"Certbot",True,"已就绪")
  b=H/"trojan-go"
  if not b.exists():
   arch={"x86_64":"amd64","aarch64":"arm64"}.get(os.uname().machine,"amd64");api=json.loads(urllib.request.urlopen("https://api.github.com/repos/p4gefau1t/trojan-go/releases/latest",timeout=30).read());a=next(z for z in api["assets"] if z["name"]==f"trojan-go-linux-{arch}.zip");z=Path("/tmp/tg.zip");urllib.request.urlretrieve(a["browser_download_url"],z);H.mkdir(parents=True,exist_ok=True);zipfile.ZipFile(z).extractall(H);b.chmod(0o755)
  event(job,"Trojan-Go",True,"已就绪")
  cert=Path(f"/etc/letsencrypt/live/{d}/fullchain.pem");key=Path(f"/etc/letsencrypt/live/{d}/privkey.pem")
  if not(cert.exists() and key.exists()):
   r=cmd(["certbot","certonly","--standalone","--non-interactive","--agree-tos","--email",e,"-d",d],240)
   if r.returncode:raise RuntimeError((r.stderr or r.stdout)[-600:])
  event(job,"安全证书",True,"已就绪")
  if F.exists():
   (H/"backups").mkdir(exist_ok=True);shutil.copy2(F,H/"backups"/f"config-{int(time.time())}.json");cfg=json.loads(F.read_text())
  else: cfg={"run_type":"server","local_addr":"0.0.0.0","local_port":443,"remote_addr":"127.0.0.1","remote_port":8000,"password":[secrets.token_urlsafe(24)],"api":{"api_addr":"127.0.0.1","api_port":10000}}
  cfg.setdefault("ssl",{}).update({"cert":str(cert),"key":str(key),"sni":d,"fallback_addr":"127.0.0.1","fallback_port":8000});cfg.setdefault("api",{}).update({"api_addr":"127.0.0.1","api_port":10000});F.write_text(json.dumps(cfg,indent=2)+"\n")
  event(job,"Trojan-Go 配置",True,"已应用，旧配置已备份")
  if not Path("/etc/systemd/system/trojan-go.service").exists():Path("/etc/systemd/system/trojan-go.service").write_text("[Unit]\nAfter=network-online.target\n[Service]\nExecStart=/root/trojan-go/trojan-go -config /root/trojan-go/config.json\nRestart=on-failure\n[Install]\nWantedBy=multi-user.target\n")
  r=cmd(["systemctl","daemon-reload"]);r=cmd(["systemctl","enable","--now","trojan-go"],60)
  if r.returncode:raise RuntimeError((r.stderr or r.stdout)[-500:])
  event(job,"完成",True,"服务器已配置完成");st="success"
 except Exception as ex:event(job,"失败",False,str(ex));st="failed"
 x=readj()
 for q in x:
  if q["id"]==job["id"]:q["status"]=st;q["updated_at"]=int(time.time())
 writej(x)
 with lock:busy=False
def handle(p):
 global busy
 a=p.get("action")
 if a=="status":
  try:c=json.loads(C.read_text())
  except:c={}
  try:t=json.load(open("/var/lib/trojan-panel/trojan-go-tls.json"))
  except:t={}
  return {"ok":True,"running":busy,"trojan_go":cmd(["systemctl","is-active","trojan-go"],15).stdout.strip(),"config":c,"tls":t,"jobs":readj()[:5]}
 if a=="jobs":return {"ok":True,"jobs":readj()}
 if a=="deploy":
  with lock:
   if busy:return {"ok":False,"error":"已有配置任务正在进行"}
   busy=True
  threading.Thread(target=deploy,daemon=True).start();return {"ok":True}
 return {"ok":False,"error":"不支持的操作"}
S.parent.mkdir(parents=True,exist_ok=True);S.unlink(missing_ok=True);srv=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);srv.bind(str(S));os.chmod(S,0o666);srv.listen()
while True:
 c,_=srv.accept()
 with c:
  try:c.sendall(json.dumps(handle(json.loads(c.recv(16384).decode())),ensure_ascii=False).encode())
  except Exception as e:c.sendall(json.dumps({"ok":False,"error":str(e)}).encode())
