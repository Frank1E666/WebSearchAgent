"""Run with Python 3.10+ and uv. Only wheel installation needs a connection."""
import json
import os
from pathlib import Path
import subprocess
import sys

here = Path(__file__).parent
root = Path(sys.argv[1]).resolve()
output = Path(sys.argv[2])
rows = []
for label,sdk,client in [('base','1.30.5','0.27.2'),('bump','1.30.5','0.28.1'),('fix','1.55.3','0.28.1')]:
    directory=root/label
    python=directory/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    if not python.is_file():
        subprocess.run(['uv','venv','--python','3.10',str(directory)],check=True)
        subprocess.run(['uv','pip','install','--python',str(python),'--no-build',
                        '--default-index','https://pypi.org/simple','-r',str(here/'locks'/f'{label}.txt')],check=True)
    subprocess.run(['uv','pip','check','--python',str(python)],check=True)
    env={k:v for k,v in os.environ.items() if k.upper() in {'PATH','TEMP','TMP','SYSTEMROOT','WINDIR','LANG'}}
    row=json.loads(subprocess.check_output([str(python),'-I','-B',str(here/'probe.py')],env=env))
    assert (row['openai'],row['httpx']) == (sdk,client)
    assert (row['sync']=='ok', row['async']=='ok',row['custom']=='ok',row['direct']=='ok') == (
        label!='bump',label!='bump',True,label=='base')
    rows.append(dict(row,dependency_check='pass'))
with output.open('x',encoding='utf-8') as fp:
    json.dump(rows,fp,indent=2)
    fp.write('\n')
