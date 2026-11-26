import os, socket, subprocess, threading, queue, time
exe=r'C:\genesis\e105\misc\gateway.exe'; pid=3912; host=socket.gethostname()
target=f'%{pid}@{host}.{host}'
p=subprocess.Popen(f'"{exe}" {target}',shell=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=None,text=True,bufsize=1)
print('target',target,flush=True); p.stdin.write('COM info,out_file=C:/temp/genesis_probe,write_mode=replace,units=mm,args=-t root -d JOBS_LIST\n'); p.stdin.flush();
end=time.time()+20
while time.time()<end:
 line=p.stdout.readline()
 if line: print('reply',repr(line),flush=True); break
 if p.poll() is not None: print('exit',p.returncode,flush=True); break
if p.poll() is None:p.kill()
