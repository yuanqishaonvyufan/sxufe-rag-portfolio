"""Read-only local readiness and bounded operational metrics; never probe a paid model."""
import json
import os
import shutil
from collections import Counter, deque
from math import ceil
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import perf_counter, time
from urllib.request import ProxyHandler, build_opener

from fastapi import HTTPException
from fastapi.responses import JSONResponse

class AdmissionSlots:
    def __init__(self, limit):
        self.limit, self.active = limit, 0
        self.slots, self.lock = BoundedSemaphore(limit), Lock()

    def acquire(self, blocking=False):
        if not self.slots.acquire(blocking=blocking): return False
        with self.lock: self.active += 1
        return True

    def release(self):
        with self.lock: self.active -= 1
        self.slots.release()

    def summary(self):
        with self.lock: return {'active':self.active,'limit':self.limit}


def percentile(values, fraction=.95):
    return sorted(values)[max(0,ceil(len(values)*fraction)-1)] if values else None


class HttpMetrics:
    def __init__(self):
        self.rows, self.lock = deque(maxlen=2000), Lock()

    def add(self, method, path, status, elapsed):
        # Store route categories only: no user IDs, questions, document names or credentials.
        route = 'messages' if path.endswith('/messages') else 'operations' if path.startswith('/api/operations') else 'readiness' if path=='/api/readiness' else 'other'
        with self.lock: self.rows.append((time(),method,route,status,elapsed))

    def summary(self):
        with self.lock: rows = [row for row in self.rows if row[0] >= time()-600]
        generation = [row for row in rows if row[2]=='messages']
        return {'window_seconds':600,'requests':len(rows),'http_codes':dict(Counter(str(row[3]) for row in rows)),
            'generation_requests':len(generation),'generation_p95_ms':percentile([row[4] for row in generation if row[3]<400]),
            'generation_errors':sum(row[3]>=500 for row in generation),'overload_or_quota_rejections':sum(row[3]==429 for row in generation)}


def model_metrics(path):
    if not Path(path).exists(): return {'requests':0,'usage_known_requests':0}
    with Path(path).open('rb') as stream:
        stream.seek(max(0,Path(path).stat().st_size-1024*1024))
        lines=stream.read().decode('utf-8',errors='replace').splitlines()[-2000:]
    rows = []
    for line in lines:
        try: row=json.loads(line)
        except (ValueError,TypeError): continue
        if row.get('stage')=='request_completed': rows.append(row)
    tokens = {key:sum(row.get('usage',{}).get(key) or 0 for row in rows) for key in ('input_tokens','output_tokens','embedding_tokens','rerank_tokens')}
    return {'requests':len(rows),'failed':sum(row['failed'] for row in rows),
        'p95_ms':percentile([row['elapsed_ms'] for row in rows if not row['failed']]),
        'usage_known_requests':sum(all(type(row.get('usage',{}).get(key)) is int for key in ('input_tokens','output_tokens')) for row in rows),
        'tokens':tokens,'scope':'last 2000 event lines; process HTTP window reported separately'}


def http_dependency(url):
    try:
        with build_opener(ProxyHandler({})).open(url,timeout=2) as response: return response.status==200
    except Exception: return False


def readiness(root, store, service):
    checks = {}
    try:
        if hasattr(store,'health'): store.health()
        else: store.list()
        checks['conversation_storage'] = True
    except Exception: checks['conversation_storage'] = False
    checks['milvus'] = http_dependency(os.environ.get('SXUFE_MILVUS_HEALTH_URL','http://127.0.0.1:9091/healthz'))
    if service is not None:
        try: checks['ingestion_worker'] = service.store.worker_status()['online']
        except Exception: checks['ingestion_worker'] = False
    return {'ready':all(checks.values()),'checks':checks,'paid_model_probes':0,
            'notice':'依赖可达性检查，不代表云端模型或所有问题质量已通过。'}


def monitor_state(root):
    directory=Path(os.environ.get('SXUFE_OPERATIONS_DIR',Path(root)/'outputs/operations'))
    result={}
    for name in ('monitor','backup'):
        try:
            row=json.loads((directory/(name+'_status.json')).read_text(encoding='utf-8'))
            age=max(0,time()-row['updated_at_epoch'])
            result[name]={'ok':bool(row['ok']) and age < (120 if name=='monitor' else 30*3600),
                          'age_seconds':round(age,1),'codes':row.get('codes',[])}
        except (ValueError,OSError,KeyError,TypeError): result[name]={'ok':False,'codes':['not_recorded']}
    return result


def install_operations(app, root, store, service, output, *, enabled=True, budget=None, concurrency=8):
    metrics=HttpMetrics();app.state.http_metrics=metrics
    @app.middleware('http')
    async def observe(request,call_next):
        began=perf_counter();status=500
        try:
            response=await call_next(request);status=response.status_code;return response
        finally: metrics.add(request.method,request.url.path,status,round((perf_counter()-began)*1000,2))

    def require_local():
        if not enabled: raise HTTPException(403,'此入口只在本机管理模式开放。')

    @app.get('/api/readiness')
    def ready():
        require_local();result=readiness(root,store,service)
        return JSONResponse(result,status_code=200 if result['ready'] else 503)

    @app.get('/api/operations')
    def operations():
        require_local()
        dependencies=readiness(root,store,service)
        disk=shutil.disk_usage(output if Path(output).exists() else root)
        state=monitor_state(root)
        alerts=[key+'_unavailable' for key,value in dependencies['checks'].items() if not value]
        alerts += [name+'_unhealthy' for name,value in state.items() if not value['ok']]
        if disk.free < 2*1024**3: alerts.append('disk_space_low')
        quota=None
        if budget:
            try:quota=budget.summary()
            except Exception:alerts.append('budget_storage_unavailable')
        return {'readiness':dependencies,'http':metrics.summary(),'models':model_metrics(Path(output)/'api_events.jsonl'),
            'saturation':app.state.generation_slots.summary() if getattr(app.state,'generation_slots',None) else {'active':0,'limit':concurrency},
            'concurrency_limit':concurrency,'disk_free_gib':round(disk.free/1024**3,2),'maintenance':state,
            'budget':quota,'alerts':alerts,'secrets_included':False}
