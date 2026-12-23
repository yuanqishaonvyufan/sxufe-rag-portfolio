import { useState } from 'react';
import { api } from '../api';

interface State {
  alerts: string[];
  http: { generation_requests: number; generation_p95_ms: number | null; generation_errors: number; overload_or_quota_rejections: number };
  models: { requests: number; tokens?: Record<string, number> };
  budget: { requests: number; request_limit: number; committed_tokens: number; token_limit: number; unresolved: number } | null;
  disk_free_gib: number;
  concurrency_limit: number;
  maintenance: Record<string, { ok: boolean; age_seconds?: number }>;
}
const labels: Record<string,string> = {
  conversation_storage_unavailable: '会话数据库不可用', milvus_unavailable: '检索服务不可用',
  ingestion_worker_unavailable: '资料处理进程离线', monitor_unhealthy: '本机巡检异常或停止',
  backup_unhealthy: '备份异常或超过30小时', disk_space_low: '剩余磁盘空间不足2GB',
  budget_storage_unavailable: '模型额度记录不可用',
};
export function OperationsPanel() {
  const [state,setState] = useState<State | null>(null);
  const [error,setError] = useState('');
  const [busy,setBusy] = useState(false);
  async function refresh() {
    setBusy(true);setError('');
    try {setState(await api<State>('/operations'));}
    catch(e) {setError(e instanceof Error ? e.message : '读取失败');}
    finally {setBusy(false);}
  }
  return <details className="operations-panel" onToggle={e => {if(e.currentTarget.open && !state && !busy) void refresh();}}>
    <summary>本机运行状态</summary>
    <p>查看依赖、备份和模型用量；刷新不会调用模型。应用运行期间每30秒巡检，每24小时备份。</p>
    <button className="outline-button" disabled={busy} onClick={refresh}>{busy ? '正在检查…' : '刷新状态'}</button>
    {error && <p role="alert">{error}</p>}
    {state && <>
      <p role="status">{state.alerts.length ? state.alerts.map(x => labels[x] || x).join('；') : '依赖与本机维护记录正常'}</p>
      <dl className="operations-grid">
        <div><dt>近10分钟提问</dt><dd>{state.http.generation_requests} 次 · P95 {state.http.generation_p95_ms == null ? '暂无' : `${(state.http.generation_p95_ms/1000).toFixed(1)}秒`}</dd></div>
        <div><dt>失败与限流</dt><dd>{state.http.generation_errors} 次失败 · {state.http.overload_or_quota_rejections} 次限流</dd></div>
        <div><dt>并发上限 / 磁盘</dt><dd>{state.concurrency_limit} 个 · 剩余 {state.disk_free_gib} GB</dd></div>
        <div><dt>巡检 / 备份</dt><dd>{state.maintenance.monitor?.ok ? '正常' : '异常'} / {state.maintenance.backup?.ok ? '正常' : '异常'}</dd></div>
        {state.budget && <div><dt>今日生成额度</dt><dd>{state.budget.requests}/{state.budget.request_limit} 次；{state.budget.committed_tokens.toLocaleString()}/{state.budget.token_limit.toLocaleString()} tokens；{state.budget.unresolved} 次结果未结清</dd></div>}
      </dl>
      <p>额度包含结果未知时保留的预留量；实际已知用量与请求状态分别记录，不等同于人民币账单。依赖可达不代表所有回答都正确。</p>
    </>}
  </details>;
}
