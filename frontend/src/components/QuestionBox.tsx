import { useEffect, useState } from "react";
import { api } from "../api";
import { BookOpen, ArrowUp, LoaderCircle } from "lucide-react";
export function QuestionBox({
  onAsk,
  busy = false,
  compact = false,
}: {
  onAsk: (q: string) => void;
  busy?: boolean;
  compact?: boolean;
}) {
  const [text, setText] = useState("");
  const [limit, setLimit] = useState(1200);
  useEffect(() => {
    api<{ question_limit: number }>("/access").then((value) => setLimit(value.question_limit)).catch(() => undefined);
  }, []);
  const send = () => {
    if (text.trim() && !busy) {
      onAsk(text.trim());
      setText("");
    }
  };
  return (
    <form
      className={"question-box " + (compact ? "compact" : "")}
      onSubmit={(e) => {
        e.preventDefault();
        send();
      }}
    >
      <label
        className="sr-only"
        htmlFor={compact ? "chat-question" : "home-question"}
      >
        输入您的问题
      </label>
      <textarea
        id={compact ? "chat-question" : "home-question"}
        maxLength={limit}
        value={text}
        onChange={(e) => setText(e.target.value)}
        disabled={busy}
        placeholder={
          compact
            ? "继续提问，可结合上一问追问…"
            : "请输入研究生培养、专业实践、学位论文等方面的问题…"
        }
        onKeyDown={(e) => {
          if (
            e.key === "Enter" &&
            !e.shiftKey &&
            !e.nativeEvent.isComposing &&
            e.keyCode !== 229
          ) {
            e.preventDefault();
            send();
          }
        }}
        rows={compact ? 2 : 2}
      />
      <div className="question-tools">
        <span>
          <BookOpen size={14} />
          {compact
            ? "Enter 发送 · Shift + Enter 换行"
            : "从已收录政策中检索，并附上原文依据"}
        </span>
        <button
          type="submit"
          className="send-button"
          disabled={!text.trim() || busy}
          aria-label={compact ? "发送问题" : "开始提问"}
        >
          {busy ? (
            <LoaderCircle size={19} className="spin" />
          ) : (
            <ArrowUp size={20} />
          )}
          <span>{compact ? "发送" : "开始提问"}</span>
        </button>
      </div>
    </form>
  );
}
