import { useEffect, useState } from 'react';
import { api, locatorLabel, type SourceLocator } from '../api';
import { ReleasePanel, type ReleaseJob } from './ReleasePanel';

interface Job extends ReleaseJob {
  stage: string;
  id: string;
  release: string;
  state: string;
  progress: { phase?: string; completed?: number; total?: number };
  error_code?: string;
  result?: ReleaseJob['result'] & { documents?: number; chunks?: number; parsing_warnings?: Record<string, string[]> };
}
interface Preview {
  release: string;
  notice: string;
  documents: { name: string; source_format: string; warnings: string[]; text: string; locations: SourceLocator[] }[];
}
const states: Record<string, string> = { queued: '等待解析', running: '正在解析', succeeded: '解析完成，待入库验收',
  failed: '解析失败', interrupted: '解析曾中断，待恢复', cancelled: '已取消' };
const errors: Record<string, string> = { empty: '没有提取到可用文字，可能需要 OCR。', encrypted: '文件已加密。',
  damaged: '文件损坏，无法读取。', limit_exceeded: '文件或内容范围超过处理上限，请拆分。',
  timeout: '本地解析超时，待维护者检查。', parser_failed: '本地解析器未能处理此文件。',
  FileExistsError: '存在结果尚未确认的解析尝试，待维护者检查。' };

export function UploadPanel() {
  const [config, setConfig] = useState<{ enabled: boolean; formats: string[]; max_bytes: number } | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [fileStates, setFileStates] = useState<string[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [statusError, setStatusError] = useState('');
  useEffect(() => { api<typeof config>('/ingestion/config').then(setConfig).catch(() => undefined); }, []);
  useEffect(() => {
    if (!config?.enabled) return;
    let alive = true;
    const refresh = () => api<{ jobs: Job[] }>('/ingestion/jobs').then(result => {
      if (alive) { setJobs(result.jobs); setStatusError(''); }
    }).catch(() => { if (alive) setStatusError('暂时无法读取解析状态，请稍后刷新。'); });
    void refresh();
    const timer = window.setInterval(refresh, 2500);
    return () => { alive = false; window.clearInterval(timer); };
  }, [config?.enabled]);
  if (!config?.enabled) return null;
  async function submit() {
    if (!files.length || busy) return;
    setBusy(true); setNotice(''); setFileStates([]); setPreview(null);
    const receipts: string[] = [], messages: string[] = [];
    try {
      for (const file of files) {
        try {
          const response = await fetch('/api/ingestion/files?filename=' + encodeURIComponent(file.name), {
            method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
          });
          const body = await response.json();
          if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '上传失败');
          receipts.push(body.id);
          messages.push(file.name + '：上传成功');
        } catch (error) {
          messages.push(file.name + '：' + (error instanceof Error ? error.message : '上传失败'));
        }
        setFileStates([...messages]);
      }
      if (receipts.length) {
        const job = await api<Job>('/ingestion/jobs', { method: 'POST', body: JSON.stringify({ receipt_ids: receipts }) });
        setJobs(previous => [job, ...previous.filter(row => row.id !== job.id)]);
        setNotice('已提交解析。完成入库验收前，文件不会用于正式回答。');
        setFiles([]);
      }
    } catch (error) { setNotice(error instanceof Error ? error.message : '任务提交失败，请刷新检查记录。'); }
    finally { setBusy(false); }
  }
  return <section className="upload-panel" aria-label="上传资料">
    <h2>上传资料</h2>
    <p>支持 PDF、Word、PPT、Excel、文本、网页和图片。每个文件最多 16 MiB，一次最多 20 个。</p>
    <div className="upload-actions">
      <input type="file" multiple aria-label="选择待解析文件" accept={config.formats.map(format => '.' + format).join(',')}
        disabled={busy} onChange={event => { setFiles(Array.from(event.target.files || []).slice(0, 20)); setNotice(''); }} />
      <button className="primary-button" disabled={busy || !files.length} onClick={submit}>{busy ? '正在上传…' : '上传并解析'}</button>
    </div>
    {files.length > 0 && <p>已选择 {files.length} 个文件</p>}
    {notice && <p role="status">{notice}</p>}
    {fileStates.length > 0 && <ul>{fileStates.map((text, index) => <li key={index}>{text}</li>)}</ul>}
    {statusError && <p role="alert">{statusError}</p>}
    <ReleasePanel jobs={jobs} refresh={() => api<{ jobs: Job[] }>('/ingestion/jobs').then(result => setJobs(result.jobs))} />
    {jobs.length > 0 && <div className="upload-jobs"><h3>解析任务</h3>{jobs.filter(job => job.stage === 'build').map(job => <article key={job.id} className="upload-job">
      <strong>候选版本 {job.release}</strong><span>{states[job.state] || job.state}</span>
      {job.purpose !== 'user_upload' && <p>历史解析记录，仅供查看；不能通过网页发布。</p>}
      {job.state === 'running' && job.progress.total != null && <span>{job.progress.completed || 0} / {job.progress.total} 份资料</span>}
      {job.error_code && <p role="alert">{errors[job.error_code] || '解析或来源校验失败，待维护者检查。'}</p>}
      {job.state === 'succeeded' && <>
        {Object.keys(job.result?.parsing_warnings || {}).length > 0 && <p>部分内容有解析提示，请核对预览与原件。</p>}
        <button className="outline-button" onClick={() => api<Preview>(`/ingestion/jobs/${job.id}/preview`).then(setPreview)
          .catch(error => setNotice(error instanceof Error ? error.message : '预览暂不可用'))}>查看解析结果</button>
      </>}
    </article>)}</div>}
    {preview && <div className="upload-preview"><h3>{preview.release} 解析预览</h3><p>{preview.notice}</p>
      <button className="outline-button" onClick={() => setPreview(null)}>收起预览</button>
      {preview.documents.map((document, index) => <details key={index} open><summary>{document.name} · {document.source_format.toUpperCase()}</summary>
        {document.warnings.map((warning, i) => <p key={i}>{warning}</p>)}
        <p>{[...new Set(document.locations.map(locatorLabel))].slice(0, 8).join('；')}</p><pre>{document.text}</pre>
      </details>)}
    </div>}
    <details><summary>查看支持的具体格式</summary><p>{config.formats.join('、')}</p></details>
  </section>;
}
