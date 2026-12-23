import { useState, useContext } from "react";
import {
  Search,
  FileText,
  Check,
  AlertCircle,
  ArrowUpRight,
  ShieldCheck,
} from "lucide-react";
import { CatalogContext } from "../content";
import { docType, pdfUrl, previewUrl, sourceUrl } from "../api";
import { UploadPanel } from "../components/UploadPanel";
import { OperationsPanel } from "../components/OperationsPanel";
import { PageIntro, Footer } from "../components/Layout";
export function Knowledge() {
  const { documents, chunk_count, scope_notice, catalog_prepared_on } =
    useContext(CatalogContext);
  const [filter, setFilter] = useState("");
  const shown = documents.filter((d) => d.document_title.includes(filter));
  return (
    <>
      <main>
        <PageIntro
          en="POLICY LIBRARY"
          title="知识库资料"
          description="每一份回答，都有出处。查阅实际收录的政策文件及其版本边界。"
        />
        <div className="wrap library-body">
          <div className="scope-banner">
            <AlertCircle size={17} />
            <div>
              {scope_notice ||
                "当前为试点知识库，尚未覆盖统计学院全部研究生事务。"}
              {catalog_prepared_on && (
                <small>
                  目录整理日期：{catalog_prepared_on}；不等于政策修订日期。
                </small>
              )}
            </div>
          </div>
          <div className="library-toolbar">
            <div>
              <strong>{documents.length}</strong> 份资料<span>·</span>
              <strong>{chunk_count}</strong> 个知识片段
            </div>
            <label className="library-search">
              <Search size={16} />
              <input
                aria-label="搜索资料"
                placeholder="搜索资料名称"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            </label>
          </div>
          <UploadPanel />
          <OperationsPanel />
          <div className="library-documents">
            {shown.map((d) => (
              <article className="library-card" key={d.document_id}>
                <div className="pdf-symbol">
                  <FileText size={27} strokeWidth={1.3} />
                  <small>{d.file_type}</small>
                </div>
                <div className="library-details">
                  <div className="doc-badges">
                    <span>{docType(d.document_type)}</span>
                    <span className="ingested">
                      <Check size={12} />
                      {d.ingestion_status}
                    </span>
                  </div>
                  <h2>{d.document_title}</h2>
                  <dl>
                    <div>
                      <dt>政策版本</dt>
                      <dd>{d.policy_version || "尚未确认"}</dd>
                    </div>
                    <div>
                      <dt>发布日期</dt>
                      <dd>{d.issue_date || "尚未确认"}</dd>
                    </div>
                    <div>
                      <dt>适用范围</dt>
                      <dd>{d.applicable_cohort || "适用年级待核实"}</dd>
                    </div>
                    <div>
                      <dt>资料规模</dt>
                      <dd>
                        {d.page_count != null ? `${d.page_count} 个物理页` : `${d.unit_count || 0} 个来源单元`} · {d.chunk_count} 个片段
                      </dd>
                    </div>
                    <div>
                      <dt>保存日期</dt>
                      <dd>
                        {d.last_recorded_update
                          ? d.last_recorded_update +
                            "（" +
                            d.update_basis +
                            "）"
                          : "未记录可靠日期"}
                      </dd>
                    </div>
                  </dl>
                  <div className="library-boundary">
                    <AlertCircle size={14} />
                    {d.effective_status_note || "当前有效性待核实"}
                    {d.attachment_status?.status === "missing"
                      ? "；通知附件正文未收录。"
                      : ""}
                  </div>
                  <details>
                    <summary>查看资料质量说明</summary>
                    <ul>
                      {(d.issues || []).map((x, i) => (
                        <li key={i}>{x}</li>
                      ))}
                    </ul>
                  </details>
                </div>
                {(d.source_available === false || (d.file_type === 'PDF' && d.pdf_available === false)) ? <span>完整原件仅供本机查看</span> : <div><a
                  className="outline-button"
                  href={d.file_type === 'PDF' ? pdfUrl(d) : previewUrl(d)}
                  target="_blank"
                  rel="noreferrer"
                >
                  {d.file_type === 'PDF' ? '查看 PDF' : '查看文本预览'}
                  <ArrowUpRight size={15} />
                </a>{d.file_type !== 'PDF' && <a className="outline-button" href={sourceUrl(d)} target="_blank" rel="noreferrer">原文件</a>}</div>}
              </article>
            ))}
          </div>
          {!shown.length && <p className="empty-list">没有找到匹配的资料。</p>}
          <div className="library-bottom">
            <ShieldCheck size={19} />
            <p>
              目录来自本地知识库元数据，启动服务时加载。收录文件不代表已确认其现行有效性；未收录资料不会作为回答依据。
            </p>
          </div>
        </div>
      </main>
      <Footer />
    </>
  );
}
