import { useState, useEffect } from "react";
import { Routes, Route, Link } from "react-router-dom";
import { api, type Catalog } from "./api";
import { CatalogContext } from "./content";
import { Header } from "./components/Layout";
import { Home } from "./pages/Home";
import { Chat } from "./pages/Chat";
import { Knowledge } from "./pages/Knowledge";
import { Guide } from "./pages/Guide";
export function App() {
  const [catalog, setCatalog] = useState<Catalog>({
    documents: [],
    chunk_count: 0,
  });
  const [error, setError] = useState(false);
  useEffect(() => {
    const refresh = () => api<Catalog>("/documents")
      .then(value => { setCatalog(value); setError(false); })
      .catch(() => setError(true));
    void refresh();
    window.addEventListener('corpus-changed', refresh);
    return () => window.removeEventListener('corpus-changed', refresh);
  }, []);
  return (
    <CatalogContext.Provider value={catalog}>
      <Header />
      {error && (
        <div className="global-error" role="alert">
          暂时无法读取知识库目录，请确认后端已启动并刷新页面。
        </div>
      )}
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/chat" element={<Chat />} />
        <Route path="/chat/:sid" element={<Chat />} />
        <Route path="/knowledge" element={<Knowledge />} />
        <Route path="/guide" element={<Guide />} />
        <Route
          path="*"
          element={
            <main className="not-found">
              <h1>页面未找到</h1>
              <Link to="/">返回首页</Link>
            </main>
          }
        />
      </Routes>
    </CatalogContext.Provider>
  );
}
