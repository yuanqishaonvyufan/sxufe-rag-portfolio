import { useId, useState } from "react";
import Markdown from "react-markdown";
import {
  ShieldCheck,
  AlertCircle,
  ChevronDown,
  FileText,
  ChevronRight,
} from "lucide-react";
import type { Result, Citation } from "../api";
import { citationLocation } from "../api";

const conciseNotices: Readonly<Record<string, string>> = {
  "现有资料不足以确认这个问题，暂时无法给出有依据的答案。": "这项要求请向学院确认。",
  "现有资料不足，无法确认相关结论。": "这项要求请向学院确认。",
  "现有资料暂时无法确认该项信息。": "这项信息请向学院确认。",
  "本次检索到的资料未给出可确认这个具体问题的依据，暂时无法作答。": "这项要求请向学院确认。",
  "模型已完成生成，但没有内容通过本次事实核验，无法提供可靠结论。": "这次没能核对出答案。",
  "现有材料还能进一步说明以下方面，但不能据此认定已经列全你所在年级的所有办理要求。": "还可以补充这几点。",
  "当前已入库通知无法确认个人提交截止日期，请向学院进一步核实。": "个人提交截止日期请向学院确认。",
  "当前已入库通知无法确认实际到账日期。": "到账日期待确认。",
  "现有资料无法确认是否延期或补报，请向学院进一步核实。": "延期和补报安排请向学院确认。",
  "当前已入库通知所列附件中有正文缺失，无法核对相应表单内容。": "部分附件未收录。",
  "现有通知适用于相应历史批次，当前能否办理尚未确认。": "当前能否办理，请向学院确认。",
};

function conciseNotice(text: string) {
  return Object.hasOwn(conciseNotices, text) ? conciseNotices[text] : text;
}

function ReferenceCards({
  citations,
  onCite,
  prefix,
  retrievedOnly = false,
}: {
  citations: Citation[];
  onCite: (c: Citation) => void;
  prefix: string;
  retrievedOnly?: boolean;
}) {
  const groups = new Map<string, Citation[]>();
  for (const c of citations) {
    const list = groups.get(c.evidence_id) || [];
    if (!list.some((x) => x.chunk_id === c.chunk_id && x.quote === c.quote))
      list.push(c);
    groups.set(c.evidence_id, list);
  }
  return (
    <section className="references">
      <h3>{retrievedOnly ? "可查原文" : "参考依据"}</h3>
      {[...groups].map(([eid, items]) => {
        items.sort(
          (a, b) =>
            Number(!!b.structured_table_row?.total_row) -
            Number(!!a.structured_table_row?.total_row),
        );
        const first = items[0];
        const pages = [
          ...new Set(
            items.flatMap((c) =>
              c.verified_pdf_pages?.length ? c.verified_pdf_pages : c.pdf_pages,
            ),
          ),
        ].sort((a, b) => a - b);
        return (
          <details className="reference-card" id={prefix + "-" + eid} key={eid}>
            <summary>
              <span className="evidence-badge">{eid}</span>
              <div>
                <strong>{first.source_file}</strong>
                <span>
                  {first.article_id || first.section || first.chapter || "正文"}{" "}
                  · {first.source_format && first.source_format !== 'pdf'
                    ? [...new Set(items.map(citationLocation))].join('；') : `PDF 物理页 ${pages.join("、")}`}
                </span>
              </div>
              <ChevronDown size={15} />
            </summary>
            <div className="reference-quotes">
              {items.map((cite, i) => (
                <div key={i}>
                  {cite.structured_table_row && (
                    <p className="table-row-label">
                      已核验表格行：
                      {cite.structured_table_row.row_header ||
                        cite.structured_table_row.row_name}
                    </p>
                  )}
                  <blockquote>{cite.quote}</blockquote>
                  <button
                    className="citation-chip"
                    onClick={() => onCite(cite)}
                    aria-label={
                      "查看引用 " +
                      eid +
                      (cite.source_format && cite.source_format !== 'pdf'
                        ? " " + citationLocation(cite) : " 第" + cite.pdf_pages.join("、") + "页")
                    }
                  >
                    <FileText size={12} />
                    {eid}
                    <span>{cite.source_format && cite.source_format !== 'pdf' ? '原文及来源位置' : '原文及 PDF 详情'}</span>
                    <ChevronRight size={12} />
                  </button>
                </div>
              ))}
            </div>
          </details>
        );
      })}
    </section>
  );
}

export function Answer({
  result,
  onCite,
}: {
  result: Result;
  onCite: (c: Citation) => void;
}) {
  const prefix = useId();
  const [copyStatus, setCopyStatus] = useState("");
  const coveragePending = result.review_mode === "separate_entailment_and_coverage"
    && result.status === "partial" && result.missing_information?.length > 0;
  const displayAnswer = coveragePending ? result.answer.split("\n")
    .filter((line) => !line.startsWith("无法确认的部分：")
      && line !== "现有资料暂时无法确认该项信息。")
    .join("\n") : result.answer;
  const answer = displayAnswer
    .split("\n\n")
    .map((paragraph) => conciseNotice(paragraph))
    .join("\n\n");
  const missing = coveragePending
    ? ["以上内容已逐条核验；完整性检查仍有未通过项，回答可能有遗漏。"]
    : [...new Set((result.missing_information || []).map(conciseNotice))]
    .filter((item) => item !== answer);
  const warnings = [...new Set((result.warnings || []).map(conciseNotice))]
    .filter((item) => !/^模型生成的\d+条内容未通过事实核验，已剔除/.test(item) && !missing.includes(item) && item !== answer);
  async function copyAnswer() {
    const text = [answer, ...missing, ...warnings].join("\n\n");
    try {
      await navigator.clipboard.writeText(text);
      setCopyStatus("已复制");
    } catch {
      setCopyStatus("无法复制，请选中文字后复制");
    }
  }
  const citations = result.reference_citations?.length ? result.reference_citations : result.citations || [];
  const references = citations.length ? citations : result.retrieved_references || [];
  const retrievedOnly = !citations.length && references.length > 0;
  const prose = answer.replace(
    /\[(E\d{2,})\](?!\()/g,
    "[$1](#evidence-$1)",
  );
  const narrative = result.answer_mode === "narrative";
  const selectorArchive = narrative && result.schema_version === "qa-narrative-v2.1.0" && result.answer_origin !== "model_generated";
  const openReference = (eid: string) => {
    const card = document.getElementById(
      prefix + "-" + eid,
    ) as HTMLDetailsElement | null;
    if (card) {
      card.open = true;
      card.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  };
  if (
    result.scope_status === "OUT_OF_SCOPE" ||
    result.scope_status === "UNCERTAIN"
  )
    return (
      <div className="answer-content scope-response" role="status">
        <p>{answer}</p>
      </div>
    );
  if (!result.displayable)
    return (
      <div className="answer-content">
        <div className="error-box" role="alert">
          {result.failure_message ||
            "这次没能给出答案，请稍后再试。"}
        </div>
        {references.length > 0 && (
          <ReferenceCards
            citations={references}
            prefix={prefix}
            onCite={onCite}
            retrievedOnly={retrievedOnly}
          />
        )}
      </div>
    );
  return (
    <div className="answer-content">
      <div className="answer-meta">
        <span className="answer-symbol">
          <ShieldCheck size={18} />
        </span>
        <strong>
          {selectorArchive ? "历史资料整理" : !narrative ? "历史资料摘录"
            : result.answer_origin === "program_boundary" ? "答复" : "模型回答"}
        </strong>
        {result.status === "conflict" && <span className="status-badge">资料规定不同</span>}
      </div>
      <div className="markdown generated-answer" data-testid="generated-answer">
        <Markdown
          skipHtml
          components={{
            a: ({ href, children }) =>
              href?.startsWith("#evidence-") ? (
                <button
                  className="inline-citation"
                  onClick={() => openReference(href.slice(10))}
                >
                  {children}
                </button>
              ) : (
                <a href={href} target="_blank" rel="noreferrer">
                  {children}
                </a>
              ),
          }}
        >
          {prose || "这项要求请向学院确认。"}
        </Markdown>
      </div>
      <div className="answer-actions">
        <button type="button" className="outline-button" onClick={copyAnswer}>
          复制答案
        </button>
        <span role="status">{copyStatus}</span>
      </div>
      {missing.length > 0 && (
        <div className="answer-notice">
          <AlertCircle size={17} />
          <div>
            <strong>{coveragePending ? "完整性提示" : "待确认"}</strong>
            <ul>
              {missing.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        </div>
      )}
      {warnings.length > 0 && (
        <details className="answer-warnings">
          <summary>
            资料说明
            <ChevronDown size={14} />
          </summary>
          <ul>
            {warnings.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </details>
      )}
      {references.length > 0 && (
        <ReferenceCards
          citations={references}
          prefix={prefix}
          onCite={onCite}
          retrievedOnly={retrievedOnly}
        />
      )}
      <div className="answer-footer">
        {result.conversation_context_used && "已结合前一问"}
        <span>
          {result.model} · {(result.latency_ms.end_to_end / 1000).toFixed(1)} 秒
        </span>
      </div>
    </div>
  );
}
