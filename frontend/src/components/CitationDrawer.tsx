import { useContext, useEffect, useRef, useState } from "react";
import { FileText, X, ExternalLink } from "lucide-react";
import { CatalogContext } from "../content";
import { api, pdfUrl, previewUrl, sourceUrl, citationLocation, type Citation, type Document } from "../api";
export function CitationDrawer({
  citation,
  onClose,
}: {
  citation: Citation | null;
  onClose: () => void;
}) {
  const catalog = useContext(CatalogContext);
  const closeRef = useRef<HTMLButtonElement>(null);
  const [archived, setArchived] = useState<Document | null>(null);
  useEffect(() => {
    let alive = true;
    setArchived(null);
    if (citation && !catalog.documents.some(doc => doc.source_file === citation.source_file)) {
      const identifier = citation.document_id ? Promise.resolve(citation.document_id)
        : api<{ document_id: string }>(`/sources/${encodeURIComponent(citation.chunk_id)}`).then(chunk => chunk.document_id);
      identifier.then(id => api<Document>(`/documents/${encodeURIComponent(id)}`)).then(doc => { if (alive) setArchived(doc); }).catch(() => undefined);
    }
    return () => { alive = false; };
  }, [citation, catalog.documents]);
  useEffect(() => {
    if (!citation) return;
    const previous = document.activeElement as HTMLElement;
    closeRef.current?.focus();
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      if (e.key === "Tab") {
        const list = document.querySelectorAll<HTMLElement>(
          ".citation-drawer button,.citation-drawer a",
        );
        const first = list[0],
          last = list[list.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last?.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first?.focus();
        }
      }
    };
    document.addEventListener("keydown", handler);
    return () => {
      document.removeEventListener("keydown", handler);
      previous?.focus();
    };
  }, [citation, onClose]);
  if (!citation) return null;
  const doc = catalog.documents.find(
    (d) => d.source_file === citation.source_file,
  ) || archived;
  const pages = citation.verified_pdf_pages?.length
    ? citation.verified_pdf_pages
    : citation.pdf_pages;
  const isPdf = !citation.source_format || citation.source_format === 'pdf';
  return (
    <div className="drawer-overlay" onClick={onClose}>
      <aside
        className="citation-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="原文证据详情"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="drawer-heading">
          <span>
            <FileText size={19} />
            原文证据
          </span>
          <button
            ref={closeRef}
            className="icon-button"
            onClick={onClose}
            aria-label="关闭引用详情"
          >
            <X size={20} />
          </button>
        </div>
        <div className="drawer-body">
          <span className="evidence-badge">
            {citation.evidence_id} · 原始资料
          </span>
          <h2>{citation.source_file}</h2>
          <dl>
            <div>
              <dt>{isPdf ? 'PDF 物理页' : '来源位置'}</dt>
              <dd>{isPdf ? `第 ${pages.join("、")} 页` : citationLocation(citation)}</dd>
            </div>
            <div>
              <dt>章节 / 条款</dt>
              <dd>
                {citation.article_id ||
                  citation.section ||
                  citation.chapter ||
                  "正文"}
              </dd>
            </div>
            <div>
              <dt>政策版本</dt>
              <dd>{citation.policy_version || "待核实"}</dd>
            </div>
          </dl>
          {citation.structured_table_row && (
            <div className="table-evidence">
              <strong>已核验表格关系</strong>
              <span>
                行：
                {citation.structured_table_row.row_header ||
                  citation.structured_table_row.row_name}
              </span>
              {citation.structured_table_row.cells?.map((cell, i) => (
                <div key={i}>
                  <span>
                    {citation.structured_table_row?.headers?.find(
                      (h) =>
                        h.column <= cell.column &&
                        h.column + (h.colspan || 1) > cell.column,
                    )?.label || "数据项"}
                  </span>
                  <b>{cell.text}</b>
                </div>
              ))}
              <small>
                结构化转录 · 物理页{" "}
                {citation.structured_table_row.physical_page || pages[0]}
                ；下方保留连续原文。
              </small>
            </div>
          )}
          <div className="quote-title">
            <span />
            原文摘录
          </div>
          <blockquote>{citation.quote}</blockquote>
          <p className="source-note">
            {isPdf ? '摘录由程序从原始资料提取。页码为本地 PDF 物理页码，不等同于文件内部印刷页码。'
              : '摘录来自文件的解析文本，位置对应原文件的段落、表格、幻灯片或文字区域。'}
          </p>
          {doc?.source_available === false && <p>完整原件仅供本机查看。</p>}
          {doc && doc.source_available !== false && (isPdf ? doc.pdf_available !== false : true) && (
            <a
              className="primary-button pdf-link"
              href={isPdf ? pdfUrl(doc, pages[0]) : previewUrl(doc)}
              target="_blank"
              rel="noreferrer"
            >
              {isPdf ? `打开 PDF 第 ${pages[0]} 页` : '查看解析文本与来源位置'}<ExternalLink size={16} />
            </a>
          )}
          {doc && !isPdf && doc.source_available !== false && <a className="outline-button" href={sourceUrl(doc)} target="_blank" rel="noreferrer">打开或下载原文件</a>}
          <details>
            <summary>证据标识</summary>
            <code>{citation.chunk_id}</code>
          </details>
        </div>
      </aside>
    </div>
  );
}
