import { useContext } from "react";
import { Link } from "react-router-dom";
import { ChevronRight, ArrowRight, FileText, ExternalLink } from "lucide-react";
import { CatalogContext, official } from "../content";
import { PageIntro, Footer } from "../components/Layout";
export function Guide() {
  const catalog = useContext(CatalogContext);
  const topics = [
    [
      "01",
      "可以问什么",
      "当前支持已收录材料中的培养目标、学制学分、专业实践、开题报告、论文管理和一次性求职补贴等问题。学籍、奖助等分类中的其他专项事务，资料尚未完整收录。",
    ],
    [
      "02",
      "怎样使用引用",
      "回答下方的 E 编号是本次回答的证据标识。点击可查看文件名称、章节和原文摘录。PDF 使用从 1 开始的物理页，可能与印刷页码不同；Word、PPT、Excel 和文本等使用段落、幻灯片、单元格范围或行号定位，也可查看文本预览和原文件。",
    ],
    [
      "03",
      "资料不足怎么办",
      "助手会展示能够从原文确认的部分，并说明无法确定的信息。没有依据的金额、日期、资格和学位要求不会补写。仅检索到相关文字，不代表已经找到完整答案。",
    ],
    [
      "04",
      "政策版本如何确认",
      "培养方案的适用年级尚未确认，2019 年培养管理办法的现行有效性仍需核实。2027 届求职补贴通知落款为 2026 年，其中学院报送节点不能当作个人截止日期，通知附件正文也未收录。请通过学院或学校正式渠道确认最新要求。",
    ],
    [
      "05",
      "会话如何保存",
      "会话保存在本机 PostgreSQL 数据库，刷新页面后可以从“历史会话”恢复。简短追问会结合此前用户问题；切换话题时建议新建会话。本原型不提供账号与跨设备同步，请不要输入身份证号、银行卡号等敏感信息。",
    ],
    [
      "06",
      "独立原型与使用边界",
      "本项目为独立开发、本机部署的资料问答工具，不代表学校或学院提供正式办理意见。问答时，问题及相关证据会发送至阿里云北京地域模型服务。正式政策、通知和业务办理请以学校官方渠道为准。",
    ],
    [
      "07",
      "怎样上传资料",
      "本机知识库资料页支持 PDF、Word、PPT、Excel、文本、HTML 和图片等格式，每个文件最多16 MiB，一次最多20个。上传后可查看后台解析状态与预览。文件先进入候选版本，完成索引和验收后才用于正式回答；加密、损坏、不支持或部分内容未转录时会给出提示。",
    ],
    [
      "08",
      "怎样控制回答范围",
      "想了解完整流程时，可明确说“概述该条规定”或“完整办理程序”；只需要一个字段时，可说“只回答时长”或“只回答这一项”。助手会先确定范围，再生成并核对回答，复杂问题可能需要更长时间。引用可帮助核对来源，仍需留意是否遗漏要求。",
    ],
  ];
  return (
    <>
      <main>
        <PageIntro
          en="USER GUIDE"
          title="使用说明"
          description="先了解资料范围，再提出问题；先核对原文，再办理事务。"
        />
        <div className="wrap guide-layout">
          <aside>
            <p>使用指南</p>
            {topics.map(([num, title]) => (
              <a key={num} href={"#guide-" + num}>
                {num}
                <span>{title}</span>
                <ChevronRight size={13} />
              </a>
            ))}
            <Link className="primary-button" to="/chat">
              开始问答
              <ArrowRight size={15} />
            </Link>
          </aside>
          <div className="guide-content">
            {topics.map(([num, title, body]) => (
              <section key={num} id={"guide-" + num}>
                <span>{num}</span>
                <div>
                  <h2>{title}</h2>
                  <p>{body}</p>
                  {num === "01" && (
                    <div className="guide-docs">
                      {catalog.documents.map((d) => (
                        <Link to="/knowledge" key={d.document_id}>
                          <FileText size={15} />
                          {d.document_title}
                        </Link>
                      ))}
                    </div>
                  )}
                </div>
              </section>
            ))}
            <div className="guide-official">
              <h3>官方信息入口</h3>
              {official.map(([name, , url]) => (
                <a href={url} target="_blank" rel="noreferrer" key={url}>
                  {name}
                  <ExternalLink size={14} />
                </a>
              ))}
            </div>
          </div>
        </div>
      </main>
      <Footer />
    </>
  );
}
