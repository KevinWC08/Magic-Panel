#!/usr/bin/env python3
import json, os, socket, subprocess, threading, time, secrets, shutil, urllib.request, zipfile
from pathlib import Path
S=Path("/run/trojan-panel-deploy.sock"); D=Path("/var/lib/trojan-panel"); C=D/"deployment.json"; J=D/"deployment-jobs.json"; B=Path("/usr/local/bin/trojan-go"); F=Path("/etc/trojan-go/config.json"); SERVICE="magic-panel-trojan"; busy=False; lock=threading.Lock()
def cmd(a,t=300): return subprocess.run(a,text=True,capture_output=True,timeout=t)
def tls_state():
 try:
  ssl=json.loads(F.read_text()).get("ssl",{});cert=Path(ssl.get("cert", ""));key=Path(ssl.get("key", ""));return {"cert":str(cert),"key":str(key),"sni":ssl.get("sni", ""),"cert_exists":cert.is_file(),"key_exists":key.is_file()}
 except:return {}
def cert_hook():
 hook=Path("/etc/letsencrypt/renewal-hooks/deploy/50-magic-panel-trojan-restart");hook.parent.mkdir(parents=True,exist_ok=True);hook.write_text("#!/bin/sh\nsystemctl restart magic-panel-trojan\n");hook.chmod(0o755)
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
  b=B
  if not b.exists():
   arch={"x86_64":"amd64","aarch64":"arm64"}.get(os.uname().machine,"amd64");api=json.loads(urllib.request.urlopen("https://api.github.com/repos/p4gefau1t/trojan-go/releases/latest",timeout=30).read());a=next(z for z in api["assets"] if z["name"]==f"trojan-go-linux-{arch}.zip");z=Path("/tmp/tg.zip");urllib.request.urlretrieve(a["browser_download_url"],z);tmp=Path("/tmp/trojan-go-extract");shutil.rmtree(tmp,ignore_errors=True);tmp.mkdir();zipfile.ZipFile(z).extractall(tmp);src=tmp/"trojan-go";B.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,B);b.chmod(0o755)
  event(job,"Trojan-Go",True,"已就绪")
  cert=Path(f"/etc/letsencrypt/live/{d}/fullchain.pem");key=Path(f"/etc/letsencrypt/live/{d}/privkey.pem")
  if not(cert.exists() and key.exists()):
   r=cmd(["certbot","certonly","--standalone","--non-interactive","--agree-tos","--email",e,"-d",d],240)
   if r.returncode:raise RuntimeError((r.stderr or r.stdout)[-600:])
  event(job,"安全证书",True,"已就绪")
  cert_hook()
  if F.exists():
   backup=D/"trojan-go-backups";backup.mkdir(exist_ok=True);shutil.copy2(F,backup/f"config-{int(time.time())}.json");cfg=json.loads(F.read_text())
  else: cfg={"run_type":"server","local_addr":"0.0.0.0","local_port":443,"remote_addr":"127.0.0.1","remote_port":8000,"password":[secrets.token_urlsafe(24)],"api":{"api_addr":"127.0.0.1","api_port":10000}}
  cfg.setdefault("ssl",{}).update({"cert":str(cert),"key":str(key),"sni":d,"fallback_addr":"127.0.0.1","fallback_port":8000});cfg.setdefault("api",{}).update({"enabled":True,"api_addr":"127.0.0.1","api_port":10000});F.parent.mkdir(parents=True,exist_ok=True);F.write_text(json.dumps(cfg,indent=2)+"\n");F.chmod(0o600)
  event(job,"Trojan-Go 配置",True,"已应用，旧配置已备份")
  Path("/etc/systemd/system/magic-panel-trojan.service").write_text("[Unit]\nDescription=Magic Panel Trojan-Go\nAfter=network-online.target\nWants=network-online.target\n[Service]\nType=simple\nUser=root\nWorkingDirectory=/var/lib/trojan-go\nExecStart=/usr/local/bin/trojan-go -config /etc/trojan-go/config.json\nRestart=on-failure\nRestartSec=2\nLimitNOFILE=131072\n[Install]\nWantedBy=multi-user.target\n")
  r=cmd(["systemctl","daemon-reload"]);r=cmd(["systemctl","enable","--now",SERVICE],60)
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
  return {"ok":True,"running":busy,"trojan_go":cmd(["systemctl","is-active",SERVICE],15).stdout.strip(),"config":c,"tls":tls_state(),"jobs":readj()[:5]}
 if a=="jobs":return {"ok":True,"jobs":readj()}
 if a=="logs":
  limit=max(20,min(300,int(p.get("limit",160))));r=cmd(["journalctl","-u",SERVICE,"-n",str(limit),"--no-pager","-o","short-iso"],20);return {"ok":r.returncode==0,"error":r.stderr[-500:] if r.returncode else "","lines":r.stdout.splitlines()}
 if a=="restart":
  r=cmd(["systemctl","restart",SERVICE],60)
  if r.returncode:return {"ok":False,"error":(r.stderr or r.stdout)[-500:] or "Trojan-Go 重启失败"}
  return {"ok":True,"message":"Trojan-Go 已重启"}
 if a=="reboot":
  threading.Timer(0.8,lambda:cmd(["systemctl","reboot"],15)).start();return {"ok":True,"message":"服务器即将重启"}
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
