import { useState, useRef, useEffect } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  X,
  Plus,
  History,
  MessageSquare,
  Menu,
  BookOpen,
  GraduationCap,
  ArrowUpRight,
  AlertCircle,
  LoaderCircle,
  Trash2,
} from "lucide-react";
import { api, ApiError, type Session, type Message, type Result, type Citation } from "../api";
import { faqs } from "../content";
import { QuestionBox } from "../components/QuestionBox";
import { Answer } from "../components/Answer";
import { CitationDrawer } from "../components/CitationDrawer";
export function Chat() {
  const { sid } = useParams();
  const nav = useNavigate();
  const visibleSession = useRef(sid);
  visibleSession.current = sid;
  const [sessions, setSessions] = useState<Session[]>([]);
  const [messages, setMessages] = useState<Message[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [citation, setCitation] = useState<Citation | null>(null);
  const [mobileHistory, setMobileHistory] = useState(false);
  const [optimistic, setOptimistic] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<Session | null>(null);
  const [deleting, setDeleting] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);
  const sendGuard = useRef(false);
  const initGuard = useRef(false);
  const resultRevision = useRef(0);
  const loadHistory = () =>
    api<{ sessions: Session[] }>("/sessions").then((x) =>
      setSessions(x.sessions),
    );
  useEffect(() => {
    loadHistory().catch(() => setError("会话列表暂时无法加载。"));
  }, []);
  useEffect(() => {
    setError("");
    if (!sendGuard.current) setOptimistic("");
    let ignore = false;
    setMessages([]);
    setCitation(null);
    const revisionAtStart = resultRevision.current;
    async function refresh() {
      try {
        const session = await api<Session>("/sessions/" + sid);
        if (ignore || visibleSession.current !== sid || resultRevision.current !== revisionAtStart) return;
        setMessages(session.messages || []);
        localStorage.setItem("sxufe-last-session", session.id);
      } catch (error) {
        if (!ignore && resultRevision.current === revisionAtStart)
          setError(error instanceof Error ? error.message : "无法读取会话。");
      }
    }
    if (sid) void refresh();
    setMobileHistory(false);
    return () => {
      ignore = true;
    };
  }, [sid]);
  useEffect(() => {
    if (!sid || busy || !messages.some((message) => message.state === "in_flight")) return;
    let ignore = false;
    const timer = setTimeout(() => {
      api<Session>("/sessions/" + sid).then((session) => {
        if (!ignore && visibleSession.current === sid) setMessages(session.messages || []);
      }).catch(() => {
        if (!ignore) setError("暂时无法读取处理结果，请恢复网络后刷新。");
      });
    }, 1500);
    return () => { ignore = true; clearTimeout(timer); };
  }, [sid, busy, messages]);
  useEffect(() => {
    const restore = () => {
      if (!sid) return;
      api<Session>("/sessions/" + sid).then((session) => {
        if (visibleSession.current === sid) {
          setMessages(session.messages || []);
          setError("");
        }
      }).catch(() => undefined);
    };
    window.addEventListener("online", restore);
    return () => window.removeEventListener("online", restore);
  }, [sid]);
  async function send(question: string) {
    if (sendGuard.current) return;
    sendGuard.current = true;
    setBusy(true);
    setError("");
    setOptimistic(question);
    let id = sid;
    const requestId = crypto.randomUUID();
    function showResult(result: Result, error: string | null = null) {
      if (visibleSession.current !== id) return;
      resultRevision.current++;
      const message: Message = {
        id: requestId, question, result, error,
        state: error ? "failed" : "complete",
        created_at: new Date().toISOString(),
      };
      setMessages((previous) => [...previous.filter((item) => item.id !== requestId), message]);
    }
    try {
      if (!id) {
        const s = await api<Session>("/sessions", { method: "POST" });
        id = s.id;
        if (visibleSession.current !== sid) return;
        visibleSession.current = id;
        nav("/chat/" + id, { replace: true });
      }
      const reply = await api<{ result: Result }>("/sessions/" + id + "/messages", {
        method: "POST",
        body: JSON.stringify({ question, request_id: requestId }),
      });
      showResult(reply.result);
    } catch (e) {
      if (e instanceof ApiError && e.result) {
        showResult(e.result, e.message);
      } else if (visibleSession.current === id) {
        const session = id
          ? await api<Session>("/sessions/" + id).catch(() => null)
          : null;
        if (visibleSession.current === id) {
          if (session) setMessages(session.messages || []);
          if (
            !session?.messages?.some(
              (m) => m.id === requestId && (m.state === "failed" || m.state === "complete"),
            )
          )
            setError(e instanceof Error ? e.message : "请求失败。");
        }
      }
    } finally {
      setOptimistic("");
      setBusy(false);
      sendGuard.current = false;
      void loadHistory().catch(() => undefined);
    }
  }
  useEffect(() => {
    const state = window.history.state?.usr;
    if (state?.question && !initGuard.current && !sid) {
      initGuard.current = true;
      const q = state.question;
      window.history.replaceState({ ...window.history.state, usr: null }, "");
      void send(q);
    }
  }, []);
  useEffect(() => {
    if (busy)
      bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [busy, optimistic]);
  async function deleteSession() {
    if (!deleteTarget || deleting) return;
    setDeleting(true);
    try {
      await api("/sessions/" + deleteTarget.id, { method: "DELETE" });
      await loadHistory();
      if (deleteTarget.id === sid) {
        localStorage.removeItem("sxufe-last-session");
        nav("/chat");
        setMessages([]);
        setCitation(null);
      }
      setDeleteTarget(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "删除失败，请稍后重试。");
    } finally {
      setDeleting(false);
    }
  }
  function newChat() {
    if (!busy) {
      nav("/chat");
      setMessages([]);
      setCitation(null);
    }
  }
  return (
    <main className="chat-shell">
      {deleteTarget && (
        <div className="confirm-overlay">
          <div
            className="confirm-dialog"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="delete-title"
          >
            <h2 id="delete-title">删除这条会话？</h2>
            <p>
              “{deleteTarget.title}
              ”及其消息将从本机会话记录中删除，无法恢复。知识库资料保持不变。
            </p>
            <div>
              <button
                className="outline-button"
                autoFocus
                disabled={deleting}
                onClick={() => setDeleteTarget(null)}
              >
                取消
              </button>
              <button
                className="primary-button"
                disabled={deleting}
                onClick={deleteSession}
              >
                {deleting ? "正在删除…" : "确认删除"}
              </button>
            </div>
          </div>
        </div>
      )}
      <aside className={"chat-sidebar " + (mobileHistory ? "mobile-open" : "")}>
        <div className="sidebar-title">
          <span>我的咨询</span>
          <button
            className="icon-button mobile-only"
            onClick={() => setMobileHistory(false)}
            aria-label="关闭历史会话"
          >
            <X size={18} />
          </button>
        </div>
        <button className="new-chat" onClick={newChat} disabled={busy}>
          <Plus size={18} />
          新建会话
        </button>
        <div className="history-label">
          <History size={13} />
          历史会话
        </div>
        <div className="session-list">
          {sessions.map((s) => (
            <div className="session-item" key={s.id}>
              <Link
                className={s.id === sid ? "active" : ""}
                to={"/chat/" + s.id}
                key={s.id}
                onClick={(e) => {
                  if (busy) e.preventDefault();
                }}
              >
                <MessageSquare size={15} />
                <span>{s.title}</span>
              </Link>
              <button
                className="delete-session"
                disabled={busy}
                onClick={() => setDeleteTarget(s)}
                aria-label={"删除会话：" + s.title}
                title="删除会话"
              >
                <Trash2 size={14} />
              </button>
            </div>
          ))}
        </div>
      </aside>
      <div className="chat-main">
        <div className="chat-topline">
          <div>
            <button
              className="icon-button mobile-only"
              onClick={() => setMobileHistory(true)}
              aria-label="打开历史会话"
            >
              <Menu size={20} />
            </button>
            <strong>智能问答</strong>
            <span>有据可循，问有所答</span>
          </div>
          <Link to="/knowledge">
            <BookOpen size={15} />
            资料范围
          </Link>
        </div>
        <div className="conversation">
          {!messages.length && !busy && (
            <div className="chat-welcome">
              <div className="welcome-icon">
                <GraduationCap size={32} strokeWidth={1.3} />
              </div>
              <span className="eyebrow">YOUR ACADEMIC COMPANION</span>
              <h1>研究生事务，从这里问起</h1>
              <p>
                围绕培养、实践和学位论文提问。
                <br />
                每一段回答，均可展开查看来源。
              </p>
              <div className="welcome-questions">
                {faqs.map((q) => (
                  <button key={q} onClick={() => send(q)}>
                    {q}
                    <ArrowUpRight size={15} />
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m) => (
            <div className="exchange" key={m.id}>
              <div className="user-message">
                <span>你</span>
                <h2>{m.question}</h2>
              </div>
              {m.result && <Answer result={m.result} onCite={setCitation} />}{" "}
              {m.state === "failed" && !m.result && (
                <div className="error-box" role="alert">
                  <AlertCircle size={18} />
                  {m.error}
                </div>
              )}
              {m.state === "in_flight" && !busy && (
                <div className="error-box">
                  此问题仍在处理，消息会自动更新。
                </div>
              )}
            </div>
          ))}
          {busy && (
            <>
              <div className="user-message">
                <span>你</span>
                <h2>{optimistic || "正在提交问题…"}</h2>
              </div>
              <div className="loading-answer" role="status">
                <LoaderCircle className="spin" size={21} />
                <div>
                  正在查找相关规定…
                </div>
              </div>
            </>
          )}
          {error && (
            <div className="error-box" role="alert">
              <AlertCircle size={18} />
              {error}
            </div>
          )}
          <div ref={bottom} />
        </div>
        <div className="chat-composer">
          <QuestionBox compact onAsk={send} busy={busy} />
        </div>
      </div>
      <CitationDrawer citation={citation} onClose={() => setCitation(null)} />
    </main>
  );
}
