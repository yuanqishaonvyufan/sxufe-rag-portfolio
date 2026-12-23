export interface Citation {
  document_id?: string;
  source_format?: string;
  source_locators?: SourceLocator[];
  location_label?: string;
  evidence_id: string;
  chunk_id: string;
  source_file: string;
  pdf_pages: number[];
  verified_pdf_pages?: number[] | null;
  section?: string | null;
  chapter?: string | null;
  article_id?: string | null;
  policy_version?: string | null;
  quote: string;
  semantic_status: string;
  validation_status: string;
  structured_table_row?: {
    row_name?: string;
    row_header?: string;
    physical_page?: number;
    total_row?: boolean;
    headers?: { label: string; column: number; colspan?: number }[];
    cells?: { text: string; column: number }[];
  } | null;
}
export interface Result {
  scope_status?: "IN_SCOPE" | "OUT_OF_SCOPE" | "UNCERTAIN" | null;
  evidence_status?: string | null;
  answer_mode?: string;
  answer_origin?: string;
  schema_version?: string;
  generation_state?: string;
  review_mode?: string;
  failure_message?: string;
  reference_citations?: Citation[];
  retrieved_references?: Citation[];
  validation_summary?: {
    generated: number;
    accepted: number;
    rejected: number;
  };
  answer: string;
  status: string;
  displayable: boolean;
  claims: { text: string; citations: Citation[]; fact_id: string }[];
  citations: Citation[];
  warnings: string[];
  missing_information: string[];
  model: string;
  usage: { input_tokens: number; output_tokens: number };
  latency_ms: { end_to_end: number };
  conversation_context_used?: boolean;
}
export interface Message {
  id: string;
  question: string;
  state: "complete" | "failed" | "in_flight";
  result: Result | null;
  error: string | null;
  created_at: string;
}
export interface Session {
  id: string;
  title: string;
  updated_at: string;
  messages?: Message[];
}
export interface Document {
  document_id: string;
  source_file: string;
  document_title: string;
  document_type: string;
  policy_version: string | null;
  issue_date: string | null;
  effective_status_note: string | null;
  applicable_cohort: string | null;
  page_count: number | null;
  unit_count?: number;
  source_format?: string;
  source_available?: boolean;
  chunk_count: number;
  file_type: string;
  ingestion_status: string;
  pdf_available?: boolean;
  last_recorded_update?: string | null;
  update_basis?: string | null;
  issues: string[];
  attachment_status: { status: string; missing: string[] };
}
export interface Catalog {
  scope_notice?: string;
  catalog_prepared_on?: string | null;
  documents: Document[];
  chunk_count: number;
}
export class ApiError extends Error {
  constructor(message: string, public readonly result?: Result) {
    super(message);
  }
}

export async function api<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  let response: Response;
  try {
    response = await fetch("/api" + path, {
      ...options,
      headers: { "Content-Type": "application/json", ...options.headers },
    });
  } catch {
    throw new Error("网络连接中断。恢复网络后请刷新查看记录，本次不会自动重发。");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      typeof body?.detail === "string"
        ? body.detail
        : "服务暂时不可用，请稍后重试。",
      body?.result?.displayable === false ? body.result : undefined,
    );
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}
export const docType = (type: string) =>
  ({
    uploaded_document: "上传资料",
    training_plan: "培养方案",
    management_regulation: "培养管理",
    training_regulations: "培养管理",
    job_subsidy_notice: "就业通知",
    school_notice: "学校通知",
  })[type] || "培养管理";
export const pdfUrl = (doc: Document, page = 1) =>
  "/api/documents/" + doc.document_id + "/pdf#page=" + page;

export interface SourceLocator {
  kind: string;
  paragraph?: number;
  table?: number;
  row?: number;
  sheet?: string;
  range?: string;
  slide?: number;
  frame?: number;
  block?: number;
  line_start?: number;
  line_end?: number;
  part?: string;
}
export function locatorLabel(l: SourceLocator): string {
  switch (l.kind) {
    case "paragraph": return `${l.part === "footer" ? "页脚 · " : l.part === "header" ? "页眉 · " : ""}段落 ${l.paragraph}`;
    case "word_table": return `表格 ${l.table} · 第 ${l.row} 行`;
    case "sheet": case "table_row": return `${l.sheet} · ${l.range}`;
    case "slide": case "slide_note": return `幻灯片 ${l.slide}${l.kind === "slide_note" ? " · 备注" : ""}`;
    case "lines": return `第 ${l.line_start}–${l.line_end} 行`;
    case "html": return `HTML 第 ${l.line_start} 行附近`;
    case "image": return `图片帧 ${l.frame} · 区域 ${l.block}`;
    default: return `解析文本块 ${l.block}（非原始页码）`;
  }
}
export function citationLocation(c: Citation): string {
  if (c.source_format && c.source_format !== "pdf")
    return c.location_label || [...new Set((c.source_locators || []).map(locatorLabel))].join("；");
  return `PDF 物理页 ${(c.verified_pdf_pages?.length ? c.verified_pdf_pages : c.pdf_pages).join("、")}`;
}
export const sourceUrl = (doc: Document) => `/api/documents/${doc.document_id}/source`;
export const previewUrl = (doc: Document) => `/api/documents/${doc.document_id}/preview`;
