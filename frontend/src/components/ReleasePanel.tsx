import { useEffect, useState, useRef } from 'react';
import { api, citationLocation, type Citation } from '../api';

export interface ReleaseJob {
  id: string; release: string; stage: string; state: string; purpose?: string;
  base?: { release: string; corpus_sha256: string };
  question?: string; error_code?: string;
  added_document_ids?: string[];
  progress: { phase?: string; elapsed_ms?: number };
  result?: { operation_ms?: number; answer?: { failure?: string; status?: string;
    warnings?: string[];
    claims?: { text?: string; statement?: string }[]; citations?: Citation[]; latency_ms?: Record<string, number> } };
}
interface Status { active: { release: string; corpus_sha256: string }; rollback_versions: string[];
  worker: { online: boolean; state: string; heartbeat_at?: string } }
const stages: Record<string, string> = { build: '解析', index: '索引', probe: '试问答', publish: '启用', rollback: '回退' };
const states: Record<string, string> = { queued: '排队中', running: '进行中', succeeded: '完成', failed: '失败', interrupted: '已中断，结果待检查', cancelled: '已取消' };
const answerStates: Record<string, string> = { answered: '已回答', partial: '已提供可核验部分，完整性仍需核对', insufficient: '资料不足', conflict: '存在冲突' };

function Candidate({ build, jobs, active, refresh }: { build: ReleaseJob; jobs: ReleaseJob[]; active: Status['active']; refresh: () => void }) {
  const [cloud, setCloud] = useState(false), [reviewed, setReviewed] = useState(false);
  const [question, setQuestion] = useState(''), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false);
  const pending = useRef<Record<string, string>>({});
  const related = jobs.filter(job => job.release === build.release && job.stage !== 'build');
  const index = related.find(job => job.stage === 'index');
  const probe = related.find(job => job.stage === 'probe' && job.state === 'succeeded' && !job.result?.answer?.failure &&
    job.result?.answer?.citations?.some(citation => build.added_document_ids?.includes(citation.document_id || '')));
  const running = related.some(job => ['queued', 'running'].includes(job.state));
  const stale = build.base?.release !== active.release || build.base?.corpus_sha256 !== active.corpus_sha256;
  const enabled = build.release === active.release;
  async function action(name: string, body: object = {}) {
    setBusy(true); setNotice('');
    const keyed = ['probe', 'publish', 'fork'].includes(name);
    const slot = name + ':' + (name === 'probe' ? question : '');
    if (keyed) pending.current[slot] ||= crypto.randomUUID();
    try { await api(`/ingestion/jobs/${build.id}/${name}`, { method: 'POST', body: JSON.stringify(keyed ? { ...body, request_id: pending.current[slot] } : body) });
      delete pending.current[slot]; await refresh(); setNotice('操作已提交，请查看任务结果。'); }
    catch (error) { setNotice(error instanceof Error ? error.message : '操作失败，请刷新记录。'); }
    finally { setBusy(false); }
  }
  return <article className="upload-job release-candidate" aria-busy={busy || running}><h3>{build.release} · 基于 {build.base?.release} {enabled && '· 正在使用'}</h3>
    {stale && !enabled && <><p>主库已变化。先合并当前资料，再建立索引，避免覆盖其他批次。</p><button disabled={busy} onClick={() => action('rebase')}>合并到当前版本重新解析</button></>}
    {!enabled && !stale && <>
      <label><input type="checkbox" checked={cloud} onChange={event => setCloud(event.target.checked)} />允许向已配置的云端模型发送文本并产生索引、试问答费用</label>
      <button disabled={busy || !cloud || !!index} onClick={() => action('index', { allow_cloud: cloud })}>建立索引</button>
      {index && ['failed', 'interrupted'].includes(index.state) && <><p>旧索引尝试保留。检查记录后，可新建候选版本再操作；不会重放旧请求。</p>
        <button disabled={busy} onClick={() => action('fork')}>新建候选版本重新准备</button></>}
      {index?.state === 'succeeded' && <><label className="release-question">用新资料提问<input value={question} maxLength={1200} onChange={event => setQuestion(event.target.value)} /></label>
        <button disabled={busy || running || !cloud || !question.trim()} onClick={() => action('probe', { question, allow_cloud: cloud })}>试问答</button></>}
      {probe && <><label><input type="checkbox" checked={reviewed} onChange={event => setReviewed(event.target.checked)} />我已核对原件、解析结果、回答与引用，确认启用</label>
        <button className="primary-button" disabled={busy || running || !reviewed} onClick={() => action('publish', { reviewed, probe_id: probe.id })}>启用此版本</button></>}
    </>}
    {notice && <p role="status">{notice}</p>}
    {related.map(job => <details key={job.id} open={job.id === probe?.id}><summary>{stages[job.stage]}：{states[job.state] || job.state}
      {(job.result?.operation_ms || job.progress.elapsed_ms) ? ` · ${((job.result?.operation_ms || job.progress.elapsed_ms || 0) / 1000).toFixed(1)} 秒` : ''}</summary>
      {job.error_code && <p role="alert">操作失败：{job.error_code}。结果未知的云端请求不会自动重试，请检查记录。</p>}
      {job.question && <p>问题：{job.question}</p>}
      {job.result?.answer && <p>回答状态：{answerStates[job.result.answer.status || ''] || '待核对'}</p>}
      {job.result?.answer?.warnings?.map((warning, i) => <p role="status" key={i}>{warning}</p>)}
      {job.result?.answer?.claims?.map((claim, i) => <p key={i}>{claim.text || claim.statement}</p>)}
      {job.result?.answer?.citations?.map((citation, i) => <blockquote key={i}>{citation.source_file} · {citationLocation(citation)}<br />{citation.quote}</blockquote>)}
      {job.result?.answer?.failure && <p role="alert">本次未能完成可靠回答，不能作为发布验收。</p>}
    </details>)}
  </article>;
}

export function ReleasePanel({ jobs, refresh }: { jobs: ReleaseJob[]; refresh: () => void }) {
  const [status, setStatus] = useState<Status | null>(null), [notice, setNotice] = useState('');
  const lastActive = useRef('');
  const pendingRollback = useRef<Record<string, string>>({});
  useEffect(() => {
    let alive = true;
    const update = () => api<Status>('/ingestion/status').then(value => {
      if (alive) {
        if (lastActive.current && lastActive.current !== value.active.release) window.dispatchEvent(new Event('corpus-changed'));
        lastActive.current = value.active.release;
        setStatus(value);
      }
    }).catch(() => { if (alive) setNotice('运行状态暂不可用。'); });
    void update(); const timer = window.setInterval(update, 3000);
    return () => { alive = false; window.clearInterval(timer); };
  }, []);
  async function rollback(release: string) {
    if (!status) return;
    const slot = release + ':' + status.active.release;
    pendingRollback.current[slot] ||= crypto.randomUUID();
    try { await api('/ingestion/rollback', { method: 'POST', body: JSON.stringify({ release, expected: status.active, request_id: pendingRollback.current[slot] }) });
      delete pendingRollback.current[slot]; setNotice('回退已提交，请等待状态更新。'); refresh(); }
    catch (error) { setNotice(error instanceof Error ? error.message : '回退失败。'); }
  }
  if (!status) return <p role="status">{notice || '正在读取发布状态…'}</p>;
  return <section className="release-panel" aria-label="版本发布"><h2>版本发布</h2><p>正在使用 {status.active.release} · 解析与索引 worker：{status.worker.online ? '在线' : '离线或心跳过期'}</p>
    {notice && <p role="status">{notice}</p>}
    {jobs.filter(job => job.stage === 'publish' || job.stage === 'rollback').slice(0, 8).map(job => <p key={job.id} role="status">
      {job.release} {stages[job.stage]}：{states[job.state]}{job.error_code ? `（${job.error_code}，请检查基线和任务记录）` : ''}</p>)}
    {jobs.filter(job => job.stage === 'build' && job.state === 'succeeded' && job.purpose === 'user_upload').map(job =>
      <Candidate key={job.id} build={job} jobs={jobs} active={status.active} refresh={refresh} />)}
    {status.rollback_versions.length > 0 && <details><summary>回退到已发布版本</summary><p>后续提问使用回退后的资料；已有会话与原件保留。</p>
      {status.rollback_versions.map(release => <button key={release} onClick={() => rollback(release)}>回退到 {release}</button>)}</details>}
  </section>;
}
