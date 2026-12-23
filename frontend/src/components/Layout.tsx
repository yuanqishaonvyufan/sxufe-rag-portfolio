import { Link, NavLink } from "react-router-dom";
import { useEffect, useState } from "react";
import { api } from "../api";
import {
  ArrowUpRight,
  ArrowRight,
  ShieldCheck,
  ChevronRight,
} from "lucide-react";
export function Header() {
  const [trial, setTrial] = useState(false);
  const [exitError, setExitError] = useState("");
  useEffect(() => {
    api<{ trial: boolean }>("/access").then((value) => setTrial(value.trial)).catch(() => undefined);
  }, []);
  async function exitTrial() {
    try {
      const response = await fetch("/trial/logout", { method: "POST", redirect: "manual" });
      if (!response.ok && response.type !== "opaqueredirect") throw new Error("退出失败，请重试。");
      localStorage.removeItem("sxufe-last-session");
      location.assign("/trial/login");
    } catch {
      setExitError("退出失败，请重试。");
    }
  }
  return (
    <>
      <div className="utility">
        <div className="wrap">
          <span>个人项目 · 非官方</span>
          <span>独立开发 · 本机部署</span>
          {trial && <button className="trial-exit" onClick={exitTrial}>退出试用</button>}
          {exitError && <span role="alert">{exitError}</span>}
        </div>
      </div>
      <header className="site-header">
        <div className="wrap header-inner">
          <Link to="/" className="brand" aria-label="个人 RAG 项目 首页">
            <img
              src="/brand/portfolio-logo.svg"
              alt="个人 RAG 作品"
              width="543"
              height="66"
            />
          </Link>
          <div className="header-purpose">
            研究生办事助手<small>Graduate Academic Service Assistant</small>
          </div>
          <a
            className="official-link"
            href="https://tj.sxufe.edu.cn/"
            target="_blank"
            rel="noreferrer"
          >
            学院官网 <ArrowUpRight size={15} />
          </a>
        </div>
      </header>
      <nav className="main-nav" aria-label="主导航">
        <div className="wrap nav-inner">
          <NavLink end to="/">
            首页
          </NavLink>
          <NavLink to="/chat">智能问答</NavLink>
          <NavLink to="/knowledge">知识库资料</NavLink>
          <NavLink to="/guide">使用说明</NavLink>
          <span className="nav-note">
            <ShieldCheck size={14} />
            依据原文 · 来源可查
          </span>
        </div>
      </nav>
    </>
  );
}

export function Footer() {
  return (
    <footer>
      <div className="wrap footer-inner">
        <div>
          <strong>研究生办事助手 · 个人 RAG 项目</strong>
          <p>独立开发，本机部署。政策以学校最新正式通知及办理渠道为准。</p>
        </div>
        <span className="motto">个人项目 · 非官方</span>
      </div>
    </footer>
  );
}

export function SectionTitle({
  en,
  title,
  link,
  linkText,
}: {
  en: string;
  title: string;
  link?: string;
  linkText?: string;
}) {
  return (
    <div className="section-heading">
      <div>
        <span>{en}</span>
        <h2>{title}</h2>
      </div>
      {link && (
        <Link to={link}>
          {linkText}
          <ArrowRight size={16} />
        </Link>
      )}
    </div>
  );
}

export function PageIntro({
  en,
  title,
  description,
}: {
  en: string;
  title: string;
  description: string;
}) {
  return (
    <div className="page-intro">
      <div className="wrap">
        <div className="breadcrumb">
          <Link to="/">首页</Link>
          <ChevronRight size={13} />
          {title}
        </div>
        <span className="eyebrow">{en}</span>
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
    </div>
  );
}
