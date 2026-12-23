"""Question-independent, content-addressed proposition hints; original text remains evidence."""
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import perf_counter
from uuid import uuid4
from .atomic_schema import INVENTORY_SCHEMA, INVENTORY_VERSION
from .citation_validator import validate_shape, AnswerFormatError
from .llm_client import Generation, GenerationError
from .qa import parse_answer

MAX_PROPOSITION_CHARACTERS=600


def validate_inventory(content,sources):
    parsed=parse_answer(content);validate_shape(parsed,INVENTORY_SCHEMA)
    rows=parsed['source_plans'];by_id={r['evidence_id']:r for r in rows}
    if len(rows)!=len(sources) or set(by_id)!={s['evidence_id'] for s in sources}:
        raise ValueError('Inventory identity mismatch')
    for row in rows:
        if len(row['propositions'])>8 or any(len(s)>MAX_PROPOSITION_CHARACTERS for s in row['propositions']):
            raise ValueError('Inventory size limit')
    return by_id


@dataclass(frozen=True)
class InventoryGeneration(Generation):
    provider_requests: int = 0
    cache_hits: int = 0


@contextmanager
def file_lock(path):
    with path.open('a+b') as stream:
        if os.name=='nt':
            import msvcrt
            if path.stat().st_size==0:stream.write(b'0');stream.flush()
            stream.seek(0)
            try:msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:raise GenerationError('inventory_busy',generation=InventoryGeneration('',0,0)) from None
        else:
            import fcntl
            try:fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise GenerationError('inventory_busy',generation=InventoryGeneration('',0,0)) from None
        try:yield
        finally:
            if os.name=='nt':
                stream.seek(0);msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)


class SourceInventoryClient:
    def __init__(self,client,directory,*,allow_generation=True):
        self.client,self.directory=client,Path(directory)
        self.allow_generation=allow_generation
        if allow_generation:self.directory.mkdir(parents=True,exist_ok=True)
        self._lock=Lock()

    def fingerprint(self,source,system):
        stable={k:v for k,v in source.items() if k!='evidence_id'}
        return sha256(json.dumps({'source':stable,'system':system,'model':self.client.model,
            'schema_version':INVENTORY_VERSION},ensure_ascii=False,sort_keys=True).encode()).hexdigest()

    def cached(self,source,system):
        key=self.fingerprint(source,system);path=self.directory/(key+'.json')
        if not path.exists():return None
        try:
            row=json.loads(path.read_text(encoding='utf-8'))
            if row['fingerprint']!=key or len(row['propositions'])>8 or any(
                not isinstance(s,str) or not s.strip() or len(s)>MAX_PROPOSITION_CHARACTERS for s in row['propositions']):raise ValueError()
            return row['propositions']
        except (ValueError,KeyError,TypeError):
            raise GenerationError('inventory_cache_invalid',generation=InventoryGeneration('',0,0)) from None

    def generate(self,messages):
        started=perf_counter();sources=json.loads(messages[1]['content'])['evidence'];system=messages[0]['content']
        responses=[];requests=0
        try:
            values={s['evidence_id']:self.cached(s,system) for s in sources}
            missing=[s for s in sources if values[s['evidence_id']] is None]
            hits=len(sources)-len(missing)
            if missing:
                if not self.allow_generation:
                    raise GenerationError('inventory_not_warmed',generation=InventoryGeneration('',0,0))
                if not self._lock.acquire(blocking=False):
                    raise GenerationError('inventory_busy',generation=InventoryGeneration('',0,0))
                try:
                    with file_lock(self.directory/'producer.lock'):
                        # Recheck after acquiring the cross-process lock.
                        for source in missing:
                            value=self.cached(source,system)
                            if value is not None:values[source['evidence_id']]=value
                        missing=[s for s in missing if values[s['evidence_id']] is None]
                        for offset in range(0,len(missing),4):
                            batch=missing[offset:offset+4]
                            keys=[self.fingerprint(s,system) for s in batch]
                            if any((self.directory/(key+'.started.json')).exists() for key in keys):
                                raise GenerationError('inventory_pending',generation=InventoryGeneration('',0,0))
                            run_id=uuid4().hex;run=self.directory/'runs'/run_id;run.mkdir(parents=True)
                            packet=[messages[0],{'role':'user','content':json.dumps({'evidence':batch},ensure_ascii=False)}]
                            (run/'request.json').write_text(json.dumps({'messages':packet,'automatic_retry':False},ensure_ascii=False),encoding='utf-8')
                            for key in keys:
                                with (self.directory/(key+'.started.json')).open('x',encoding='utf-8') as stream:
                                    json.dump({'run_id':run_id,'state':'in_flight','automatic_retry':False},stream)
                            requests+=1
                            response=self.client.generate(packet);responses.append(response)
                            (run/'response.json').write_text(json.dumps({'content':response.content,'input_tokens':response.input_tokens,
                                'output_tokens':response.output_tokens},ensure_ascii=False),encoding='utf-8')
                            by_id=validate_inventory(response.content,batch)
                            for source,key in zip(batch,keys):
                                propositions=by_id[source['evidence_id']]['propositions']
                                record={'fingerprint':key,'model':self.client.model,'schema_version':INVENTORY_VERSION,
                                    'propositions':propositions,'producer_run':run_id,'verified_evidence':False}
                                temporary=self.directory/(key+'.next.json')
                                temporary.write_text(json.dumps(record,ensure_ascii=False),encoding='utf-8')
                                temporary.replace(self.directory/(key+'.json'));values[source['evidence_id']]=propositions
                finally:self._lock.release()
            content=json.dumps({'source_plans':[{'evidence_id':s['evidence_id'],'propositions':values[s['evidence_id']]} for s in sources]},ensure_ascii=False)
            return InventoryGeneration(content,sum(r.input_tokens or 0 for r in responses),sum(r.output_tokens or 0 for r in responses),
                (perf_counter()-started)*1000,provider_requests=requests,cache_hits=hits)
        except GenerationError as error:
            if error.generation:responses.append(error.generation)
            known=all(r.input_tokens is not None and r.output_tokens is not None for r in responses)
            if error.generation is None:known=False
            metadata=InventoryGeneration('',sum(r.input_tokens or 0 for r in responses) if known else None,
                sum(r.output_tokens or 0 for r in responses) if known else None,(perf_counter()-started)*1000,provider_requests=requests)
            raise GenerationError(error.kind,generation=metadata) from None
        except (ValueError,KeyError,TypeError,OSError):
            metadata=InventoryGeneration('',sum(r.input_tokens or 0 for r in responses),sum(r.output_tokens or 0 for r in responses),
                (perf_counter()-started)*1000,provider_requests=requests)
            raise GenerationError('inventory_invalid',generation=metadata) from None

    def recover_completed_run(self,run_id):
        """Explicit operator action, exclusively from a saved complete response; no model request."""
        import re
        if not re.fullmatch('[0-9a-f]{32}',run_id):raise ValueError('Invalid run identity')
        run=self.directory/'runs'/run_id
        request=json.loads((run/'request.json').read_text(encoding='utf-8'))
        response=json.loads((run/'response.json').read_text(encoding='utf-8'))
        sources=json.loads(request['messages'][1]['content'])['evidence'];system=request['messages'][0]['content']
        by_id=validate_inventory(response['content'],sources)
        for source in sources:
            key=self.fingerprint(source,system)
            marker=json.loads((self.directory/(key+'.started.json')).read_text(encoding='utf-8'))
            if marker['run_id']!=run_id:raise ValueError('Attempt identity mismatch')
            path=self.directory/(key+'.json');propositions=by_id[source['evidence_id']]['propositions']
            if path.exists():
                if self.cached(source,system)!=propositions:raise ValueError('Existing cache differs')
                continue
            record={'fingerprint':key,'model':self.client.model,'schema_version':INVENTORY_VERSION,
                'propositions':propositions,'producer_run':run_id,'verified_evidence':False,'recovered_from_saved_complete_response':True}
            with path.open('x',encoding='utf-8') as stream:json.dump(record,stream,ensure_ascii=False)
        audit={'run_id':run_id,'source_count':len(sources),'additional_model_requests':0,
               'response_sha256':sha256(response['content'].encode()).hexdigest(),'maximum_proposition_characters':MAX_PROPOSITION_CHARACTERS}
        with (run/'recovery.json').open('x',encoding='utf-8') as stream:json.dump(audit,stream)
        return audit
