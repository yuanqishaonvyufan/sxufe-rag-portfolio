import { useContext } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  Check,
  ArrowUpRight,
  ArrowRight,
  GraduationCap,
  Briefcase,
  FileText,
  ClipboardList,
  BookOpen,
  MessageSquare,
} from "lucide-react";
import { CatalogContext, faqs, official } from "../content";
import { docType } from "../api";
import { Footer, SectionTitle } from "../components/Layout";
import { QuestionBox } from "../components/QuestionBox";
export function Home() {
  const nav = useNavigate();
  const catalog = useContext(CatalogContext);
  const ask = (q: string) => nav("/chat", { state: { question: q } });
  const services = [
    {
      icon: GraduationCap,
      title: "培养方案与课程学分",
      description: "学制、课程设置与学分要求",
      query: faqs[0],
      ready: true,
    },
    {
      icon: Briefcase,
      title: "专业实践",
      description: "实践安排、实习材料与考核",
      query: faqs[1],
      ready: true,
    },
    {
      icon: FileText,
      title: "开题与学位论文",
      description: "开题报告、论文撰写与答辩",
      query: faqs[2],
      ready: true,
    },
    {
      icon: ClipboardList,
      title: "学籍与培养管理",
      description: "已收录培养管理办法相关条款",
      query: "专业学位研究生的培养管理有哪些要求？",
      ready: true,
    },
    {
      icon: BookOpen,
      title: "奖助与就业",
      description: "当前仅收录一次性求职补贴通知",
      query: faqs[3],
      ready: true,
    },
    {
      icon: MessageSquare,
      title: "其他研究生事务",
      description: "其他专项资料待收录",
      query: "",
      ready: false,
    },
  ];
  return (
    <>
      <main>
        <section className="home-hero">
          <div className="wrap hero-inner">
            <div className="hero-copy">
              <div className="eyebrow">
                <span />
                统计学院 · 研究生专题服务
              </div>
              <h1>
                研究生办事，
                <br />
                <em>有据可循。</em>
              </h1>
              <p>
                从培养方案到学位论文，
                <br className="mobile-break" />
                让每一个问题，都能找到原文依据。
              </p>
              <div className="hero-tags">
                <span>
                  <Check size={14} />
                  政策资料检索
                </span>
                <span>
                  <Check size={14} />
                  原文引用核查
                </span>
                <span>
                  <Check size={14} />
                  资料边界提示
                </span>
              </div>
            </div>
            <div className="hero-art" aria-hidden="true">
              <img src="/brand/portfolio-banner.svg" alt="" />
              <div className="data-field">
                {Array.from({ length: 42 }, (_, i) => (
                  <i
                    key={i}
                    style={{
                      height: 12 + (Math.sin(i * 0.25) + 1) * 42 + "px",
                    }}
                  />
                ))}
              </div>
              <span className="art-caption">以数据求真 · 以证据作答</span>
            </div>
          </div>
          <div className="wrap hero-search">
            <QuestionBox onAsk={ask} />
            <div className="hot-questions">
              <span>试着问问</span>
              {faqs.slice(0, 3).map((q, i) => (
                <button key={q} onClick={() => ask(q)}>
                  {["学制与学分", "专业实习要求", "开题报告要求"][i]}
                  <ArrowUpRight size={12} />
                </button>
              ))}
            </div>
          </div>
        </section>
        <section className="wrap service-section">
          <SectionTitle
            en="GRADUATE SERVICES"
            title="研究生事务 · 试点资料导航"
            link="/chat"
            linkText="进入智能问答"
          />
          <p className="scope-banner">
            {catalog.scope_notice ||
              "当前为试点知识库，尚未覆盖统计学院全部研究生事务。"}
            下列分类仅作导航，资料收录范围以知识库目录为准。
          </p>
          <div className="service-grid">
            {services.map((s, i) => (
              <button
                className={"service-card " + (!s.ready ? "muted" : "")}
                key={s.title}
                onClick={() => (s.ready ? ask(s.query) : nav("/guide"))}
              >
                <span className="service-number">0{i + 1}</span>
                <s.icon size={25} strokeWidth={1.5} />
                <h3>{s.title}</h3>
                <p>{s.description}</p>
                <span className="service-action">
                  {s.ready ? "查阅相关依据" : "查看能力范围"}
                  <ArrowRight size={15} />
                </span>
              </button>
            ))}
          </div>
        </section>
        <section className="knowledge-band">
          <div className="wrap knowledge-preview">
            <div className="knowledge-intro">
              <span className="eyebrow">有来源，才有答案</span>
              <h2>当前知识库</h2>
              <p>
                回答范围以实际收录资料为准。
                <br />
                版本、来源位置与原文，均可核查。
              </p>
              <Link className="text-link" to="/knowledge">
                查看全部 {catalog.documents.length || "—"} 份资料
                <ArrowRight size={16} />
              </Link>
            </div>
            <div className="document-list">
              {catalog.documents.map((d, i) => (
                <Link
                  to="/knowledge"
                  className="document-row"
                  key={d.document_id}
                >
                  <span className="doc-index">0{i + 1}</span>
                  <div>
                    <span className="document-kind">
                      {docType(d.document_type)} · {d.file_type}
                    </span>
                    <h3>{d.document_title}</h3>
                    <p>
                      {d.policy_version || "版本待核实"}
                      <span>·</span>
                      {d.page_count} 个物理页
                    </p>
                  </div>
                  <ArrowUpRight size={19} />
                </Link>
              ))}
            </div>
          </div>
        </section>
        <section className="wrap official-section">
          <SectionTitle
            en="OFFICIAL CHANNELS"
            title="重要信息，请认准官方渠道"
          />
          <div className="official-grid">
            {official.map(([name, desc, url]) => (
              <a href={url} key={url} target="_blank" rel="noreferrer">
                <div>
                  <h3>{name}</h3>
                  <p>{desc}</p>
                </div>
                <ArrowUpRight size={21} />
              </a>
            ))}
          </div>
        </section>
      </main>
      <Footer />
    </>
  );
}
