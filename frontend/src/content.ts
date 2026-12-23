import { createContext } from "react";
import type { Catalog } from "./api";
export const CatalogContext = createContext<Catalog>({
  documents: [],
  chunk_count: 0,
});
export const faqs = [
  "应用统计硕士的学制和学分要求是什么？",
  "专业实习至少需要多久，要提交哪些材料？",
  "开题报告有哪些内容和时间要求？",
  "2027届求职补贴的条件和申请材料是什么？",
];
export const official = [
  ["山西财经大学", "学校官网", "https://www.sxufe.edu.cn/"],
  ["统计学院", "通知与教学动态", "https://tj.sxufe.edu.cn/"],
  ["研究生院", "培养与学位管理", "https://yjs.sxufe.edu.cn/"],
];
