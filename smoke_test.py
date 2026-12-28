import os,subprocess,sys,json,sqlite3,wave,math,array
from pathlib import Path
import tempfile,shutil
sandbox=tempfile.TemporaryDirectory(prefix='dance-smoke-')
root=Path(sandbox.name)
os.environ['TEMP']=os.environ['TMP']=str(root)
os.environ['LOCALAPPDATA']=str(root/'local')
os.environ['APPDATA']=str(root/'roam')
source=Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).resolve().parent/'舞会助手.exe'
app=Path(shutil.copy2(source,root))
event=root/'Event'
event.mkdir(exist_ok=True)
skill=root/'export'/'dance-track-review'
def run(*cmd):
 print('Running',Path(cmd[0]).name,cmd[1] if len(cmd)>1 else '')
 p=subprocess.run(cmd,creationflags=subprocess.CREATE_NO_WINDOW,capture_output=True,timeout=240)
 if p.returncode:
    print('Error',p.returncode,p.stdout.decode('utf8','replace')[-540:],p.stderr.decode('utf8','replace')[-540:])
    for log in (root/'log',root/'display.log'):
     if log.exists():print(log.read_text('utf-8-sig')[-660:])
    raise SystemExit(1)
 return p.stdout.decode('utf-8-sig')
if not skill.exists():run(app,'--export-skill',root/'export')
print('exported',list(f.name for f in (skill/'scripts').glob('*.py')))
script=skill/'scripts/review.py'
with wave.open(str(event/'01-test.wav'),'wb') as w:
 w.setparams((1,2,22050,0,'NONE',''))
 for j in range(64):
    w.writeframes(array.array('h',(int(16000*math.exp(-i/590)*math.sin((0.14 if j%4 else 0.21)*i)) for i in range(11025))).tobytes())
def process():
 log=root/'log'
 if log.exists():log.unlink()
 run(app,'--batch',event,'--offline','--log',log)
 r=json.loads(log.read_text('utf-8-sig').splitlines()[-1])
 print('batch',str(r)[-480:])
 return r
def review(*args):
 return json.loads(run(sys.executable,'-X','utf8',script,*args))
db=app.parent/'舞曲数据库.db'
assert not db.exists()
assert process()['database_hits']==0
player=event/'舞会投屏.exe'
run(player,'--check')
run(player,'--check','--review')
run(app,'--batch',event,'--display-only','--log',root/'display.log')
assert not db.exists()
print(review('list',event))
job=review('prepare',app,event,'1','--root',root)
control=Path(job['control'])
d=json.loads(control.read_text('utf8'))
d.update(instrumental=True,review=dict(lyrics='synthetic pulse test',vocals='no vocals',beats='test only'))
control.write_text(json.dumps(d),'utf8')
print(review('publish',app,event,control))
with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as c:
 print('db',c.execute('pragma integrity_check').fetchone(),c.execute('select count(*) from track_versions').fetchone())
assert process()['database_hits']==1
c.close()
run(player,'--check')
sandbox.cleanup()
print('PASS')
