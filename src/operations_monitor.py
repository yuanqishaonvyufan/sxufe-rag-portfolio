"""Local maintenance process: dependency alerts and daily consistent backups while running."""
import argparse
import json
from pathlib import Path
from threading import Event
from time import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from .local_backup import create, verify
from .release_files import write_json


def tick(root, url, *, backup=True):
    root = Path(root)
    directory = root/'outputs/operations'
    directory.mkdir(parents=True,exist_ok=True)
    write_json(directory/'monitor_status.json',{'ok':True,'updated_at_epoch':time(),'codes':[]})
    codes=[]
    try:
        with build_opener(ProxyHandler({})).open(url+'/api/readiness',timeout=8) as response:
            state=json.loads(response.read())
        if not state['ready']:codes.append('dependencies_unavailable')
    except Exception:codes.append('readiness_unavailable')
    status=directory/'backup_status.json'
    try:previous=json.loads(status.read_text(encoding='utf-8'))
    except (OSError,ValueError):previous={}
    due=time()-previous.get('last_success_epoch',0)>=24*3600
    retry_allowed=time()-previous.get('last_attempt_epoch',0)>=15*60
    # A stopped worker or unavailable query service must not disable storage backups.
    if backup and due and retry_allowed:
        try:
            destination=root/'outputs/backups'/('backup_'+str(int(time()))+'_'+uuid4().hex[:8])
            result=create(root,destination)
            manifest=verify(destination)
            write_json(status,{'ok':True,'updated_at_epoch':time(),'last_success_epoch':time(),
                'last_attempt_epoch':time(),'codes':[],'release':result['release'],
                'manifest_sha256':__import__('hashlib').sha256((destination/'manifest.json').read_bytes()).hexdigest(),
                'files':len(manifest['files']),'seconds':result['seconds']})
        except Exception as error:
            write_json(status,{'ok':False,'updated_at_epoch':time(),'last_success_epoch':previous.get('last_success_epoch',0),
                'last_attempt_epoch':time(),'codes':['backup_failed',type(error).__name__]})
            codes.append('backup_failed')
    write_json(directory/'monitor_status.json',{'ok':not codes,'updated_at_epoch':time(),'codes':codes})
    return {'ok':not codes,'codes':codes,'model_calls':0}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--watch',action='store_true')
    parser.add_argument('--url',default='http://127.0.0.1:8018')
    parser.add_argument('--skip-backup',action='store_true')
    args=parser.parse_args()
    url=urlsplit(args.url)
    if url.scheme!='http' or url.hostname not in {'127.0.0.1','localhost','::1'} or url.username or url.password:
        parser.error('Monitor accepts only a local loopback HTTP endpoint')
    root=Path(__file__).resolve().parents[1]
    previous=None
    while True:
        result=tick(root,args.url.rstrip('/'),backup=not args.skip_backup)
        if result!=previous:print(json.dumps(result),flush=True);previous=result
        if not args.watch:return
        Event().wait(30)


if __name__=='__main__':main()
