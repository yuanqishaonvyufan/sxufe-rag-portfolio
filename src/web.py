"""Local Web application: python -m src.web (127.0.0.1:8000)."""

import json
import os
import sqlite3
from hashlib import sha256
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlsplit, parse_qs
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from .generation_config import DEFAULT_PROFILE
from .qa_display import build_display_response
from .web_rag import LiveRAG, RetrievalFailure
from .web_observability import request_id as trace_request_id
from .web_store import ConversationStore, RequestConflict
from .postgres_store import conversation_store as make_store, StorageError
from .web_trial import (
    CONCURRENT_QUESTIONS,
    COOKIE,
    DAY_GENERATION_TOKENS,
    DAY_REQUEST_LIMIT,
    MIN_SESSION_INTERVAL,
    QUESTION_LIMIT,
    TrialAccess,
    TrialLimit,
    unauthenticated,
)
from .web_trial_login import login_page
from .web_corpus import WebCorpus, active_web_corpus

ROOT = Path(__file__).resolve().parents[1]


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=1200)
    request_id: UUID


def create_app(root=ROOT, *, engine=None, data_dir=None, trial=None, corpus=None, production=False, upload_store=None, follow_active=False):
    root = Path(root)
    corpus = corpus or WebCorpus.baseline(root)
    output = Path(data_dir or os.environ.get("SXUFE_WEB_DATA", root / "outputs/task06/runtime"))
    store = make_store(output / "conversations.sqlite3") if trial is None else None
    from .web_runtime import RuntimeSnapshot, RuntimeRegistry
    initial = RuntimeSnapshot(root, output, corpus, engine=engine, trial=trial, production=production)
    registry = RuntimeRegistry(root, output, initial, follow_active=follow_active, trial=trial, production=production)
    development = trial is None and not production
    app = FastAPI(title="山财统计学院研究生办事助手 · 本机工程版", version="0.3.0",
                  docs_url="/docs" if development else None, redoc_url="/redoc" if development else None,
                  openapi_url="/openapi.json" if development else None)
    app.state.store = store
    from .document_uploads import UploadService, install_upload_routes
    service = None
    if trial is None and (upload_store is not None or os.environ.get('SXUFE_ENABLE_UPLOADS') == '1'):
        if upload_store is None:
            from .ingestion_store import PostgresIngestionStore
            from .postgres_store import configured_dsn
            from .document_uploads import UPLOAD_NAMESPACE
            upload_store = PostgresIngestionStore(configured_dsn(), UPLOAD_NAMESPACE)
        service = UploadService(root, corpus, upload_store)
    app.state.upload_service = service
    install_upload_routes(app, service)
    from .operations import AdmissionSlots
    production_slots = AdmissionSlots(CONCURRENT_QUESTIONS) if production else None
    app.state.generation_slots = production_slots
    from .generation_budget import configured_budget, budgeted_answer, BudgetExceeded
    generation_budget = configured_budget() if production and trial is None else None
    app.state.generation_budget = generation_budget

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        host_header = request.headers.get("host", "")
        try:
            host = urlsplit("//" + host_header).hostname
        except ValueError:
            return JSONResponse({"detail": "无效访问地址。"}, status_code=403)
        local_hosts = {"127.0.0.1", "localhost", "::1"}
        if not production:
            local_hosts.add("testserver")
        allowed = trial.approve_host(host) if trial else host in local_hosts
        if not allowed:
            return JSONResponse({"detail": "访问地址不允许。"}, status_code=403)
        allowed_origins = ({"https://" + host_header, "http://" + host_header}
                           if trial and host in {"localhost", "127.0.0.1", "testserver"}
                           else {"https://" + host_header} if trial else {
                               "http://localhost:8000", "http://127.0.0.1:8000",
                               "http://localhost:5173", "http://127.0.0.1:5173"})
        if production:
            allowed_origins = {"http://" + host_header}
        origin = request.headers.get("origin")
        if request.method not in {"GET", "HEAD", "OPTIONS"} and origin and origin not in allowed_origins:
            return JSONResponse({"detail": "不接受其他站点发起的写入请求。"}, status_code=403)
        if trial:
            try:
                if request.url.path != "/trial/login" and not trial.authorize(request):
                    return unauthenticated()
            except TrialLimit as error:
                return JSONResponse({"detail": error.detail}, status_code=error.status)
        if trial or production:
            if request.method in {"POST", "PUT", "PATCH"}:
                body = bytearray()
                async for chunk in request.stream():
                    body.extend(chunk)
                    is_upload = request.url.path == '/api/ingestion/files' and service is not None
                    from .document_formats import MAX_FILE_BYTES
                    if len(body) > (MAX_FILE_BYTES if is_upload else 8192):
                        return JSONResponse({"detail": "请求过大，请缩短内容。"}, status_code=413)
                request._body = bytes(body)
        browser_cookie = None
        if trial and request.url.path != "/trial/login" and (request.url.path.startswith("/api/sessions") or
                      (request.method == "GET" and "text/html" in request.headers.get("accept", ""))):
            identity, browser_cookie = trial.identity(request.cookies.get(COOKIE))
        if trial and request.url.path.startswith("/api/sessions"):
            if browser_cookie and request.url.path != "/api/sessions":
                return JSONResponse({"detail": "会话不存在，请打开试用首页。"}, status_code=404)
            request.state.store = await run_in_threadpool(trial.store, identity)
        if not development and request.url.path.rstrip("/") in {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}:
            return JSONResponse({"detail": "页面不存在。"}, status_code=404)
        try:
            request.state.runtime = await run_in_threadpool(registry.current)
        except (ValueError, OSError):
            return JSONResponse({'detail': '当前资料版本校验失败，请联系维护者。'}, status_code=503)
        response = await call_next(request)
        if production and request.url.path.startswith("/api/sessions"):
            response.headers["Cache-Control"] = "no-store"
        if trial:
            response.headers["Cache-Control"] = "private, no-store"
            if browser_cookie:
                response.set_cookie(COOKIE, browser_cookie, httponly=True, samesite="strict",
                                    secure=host not in {"127.0.0.1", "localhost", "testserver"},
                                    max_age=7 * 24 * 3600)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    if production:
        @app.exception_handler(RequestValidationError)
        async def invalid_parameters(_request, _error):
            return JSONResponse({"detail": "请求格式不正确，请检查输入。"}, status_code=422)

    @app.exception_handler(sqlite3.Error)
    @app.exception_handler(StorageError)
    async def storage_error(_request, _error):
        return JSONResponse({"detail": "本机会话暂不可读写，请稍后刷新。"}, status_code=503)

    @app.get("/api/access")
    def access_state():
        return {"trial": trial is not None, "question_limit": QUESTION_LIMIT if trial else 1200}

    @app.get("/trial/login", include_in_schema=False)
    def login_form(request: Request):
        if trial is None:
            raise HTTPException(404, "页面不存在。")
        headers = {"Cache-Control": "no-store"}
        if trial.has_active_session(request.cookies.get(COOKIE)):
            return RedirectResponse("/", status_code=303, headers=headers)
        return HTMLResponse(login_page(), headers=headers)

    @app.post("/trial/login", include_in_schema=False)
    async def login(request: Request):
        if trial is None:
            raise HTTPException(404, "页面不存在。")
        current_cookie = request.cookies.get(COOKIE)
        try:
            fields = parse_qs((await request.body()).decode("utf8"))
            password = fields.get("password", [""])[0]
            cookie = trial.login(password, current_cookie)
        except (UnicodeError, ValueError):
            cookie = None
        except TrialLimit as error:
            return HTMLResponse(login_page(error.detail), status_code=error.status)
        if cookie is None:
            return HTMLResponse(login_page("口令不正确，请重新输入。"), status_code=401)
        response = RedirectResponse("/", status_code=303)
        if cookie != current_cookie:
            response.set_cookie(COOKIE, cookie, httponly=True, samesite="strict",
                                secure=request.url.hostname not in {"127.0.0.1", "localhost", "testserver"},
                                max_age=7 * 24 * 3600)
        return response

    @app.post("/trial/logout", include_in_schema=False)
    def logout(request: Request):
        if trial is None:
            raise HTTPException(404, "页面不存在。")
        trial.logout(request.cookies.get(COOKIE))
        return RedirectResponse("/trial/login", status_code=303)

    @app.get("/api/health")
    def health(request: Request):
        runtime = request.state.runtime
        documents, chunks = runtime.documents, runtime.chunks
        status = {"status": "ok", "mode": "live_rag", "document_count": len(documents), "chunk_count": len(chunks),
                  "active_release": runtime.corpus.directory.name, "generation_model": DEFAULT_PROFILE.model, "notice": "依赖在首次提问时检查；不发送探测模型请求。"}
        status['scope_first_review'] = getattr(runtime.rag, 'scope_first', False) is True
        status['quoted_truth'] = getattr(runtime.rag, 'quoted_truth', False) is True
        status['generation_concurrency'] = CONCURRENT_QUESTIONS
        if trial:
            status.update(
                generation_concurrency=CONCURRENT_QUESTIONS,
                daily_request_limit=DAY_REQUEST_LIMIT,
                daily_generation_token_limit=DAY_GENERATION_TOKENS,
                min_session_interval_seconds=MIN_SESSION_INTERVAL,
            )
        return status

    @app.get("/api/documents")
    def catalog(request: Request):
        runtime = request.state.runtime
        documents, chunks, original_catalog = runtime.documents, runtime.chunks, runtime.original_catalog
        return {"documents": documents, "chunk_count": len(chunks),
                "scope_notice": "当前为试点知识库，尚未覆盖统计学院全部研究生事务。回答范围仅限实际收录资料。",
                "catalog_prepared_on": original_catalog.get("prepared_on")}

    @app.get("/api/documents/{document_id}/pdf")
    def pdf(document_id: str, request: Request):
        runtime = registry.document(request.state.runtime, document_id)
        by_id, paths = runtime.by_id, runtime.paths
        doc = by_id.get(document_id)
        if doc is None:
            raise HTTPException(404, "资料不存在。")
        if doc['source_format'] != 'pdf':
            raise HTTPException(415, '此文件不是 PDF，请查看原格式或文本预览。')
        if not doc["pdf_available"]:
            raise HTTPException(403, "此资料原件仅供本机查看，试用端可以查看已收录的正文引用。")
        path = paths[document_id]
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != doc["source_sha256"]:
            raise HTTPException(409, "原文件缺失或指纹不匹配，已停止提供文件。")
        return FileResponse(path, media_type="application/pdf", filename=doc["source_file"],
                            content_disposition_type="inline")

    def source_file(document_id, runtime):
        by_id, paths = runtime.by_id, runtime.paths
        doc = by_id.get(document_id)
        if doc is None:
            raise HTTPException(404, '资料不存在。')
        if not doc['source_available']:
            raise HTTPException(403, '此资料原件仅供本机查看。')
        path = paths[document_id]
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != doc['source_sha256']:
            raise HTTPException(409, '原文件缺失或指纹不匹配，已停止提供文件。')
        return doc, path

    @app.get('/api/documents/{document_id}/source')
    def original_source(document_id: str, request: Request):
        from .document_formats import MIME_TYPES, IMAGE_FORMATS
        doc, path = source_file(document_id, registry.document(request.state.runtime, document_id))
        kind = doc['source_format']
        return FileResponse(path, media_type=MIME_TYPES.get(kind, 'application/octet-stream'),
            filename=doc['source_file'], content_disposition_type='inline' if kind == 'pdf' or kind in IMAGE_FORMATS else 'attachment')

    @app.get('/api/documents/{document_id}/preview', response_class=HTMLResponse)
    def source_preview(document_id: str, request: Request):
        from html import escape
        from .source_locations import source_location_label
        runtime = registry.document(request.state.runtime, document_id)
        chunks = runtime.chunks
        doc, _ = source_file(document_id, runtime)
        content = ''.join('<section><h2>' + escape(source_location_label(chunk)) + '</h2><pre>'
            + escape(chunk['text']) + '</pre></section>' for chunk in chunks if chunk['document_id'] == document_id)
        return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>资料解析预览</title><style>body{max-width:1000px;margin:40px auto;padding:0 24px;font:16px/1.7 sans-serif}pre{white-space:pre-wrap;overflow-wrap:anywhere}section{border-bottom:1px solid #ddd}</style><h1>' + escape(doc['document_title']) + '</h1><p>以下为提取文本；位置对应原文件结构，不代表 PDF 页码。</p>' + content + '</html>'

    @app.get('/api/documents/{document_id}')
    def document_metadata(document_id: str, request: Request):
        runtime = registry.document(request.state.runtime, document_id)
        if document_id not in runtime.by_id:
            raise HTTPException(404, '资料不存在。')
        return runtime.by_id[document_id]

    @app.get("/api/sources/{chunk_id}")
    def source(chunk_id: str, request: Request):
        by_chunk = registry.chunk(request.state.runtime, chunk_id).by_chunk
        if chunk_id not in by_chunk:
            raise HTTPException(404, "证据不存在。")
        return by_chunk[chunk_id]

    def conversation_store(request):
        return request.state.store if trial else store

    @app.get("/api/sessions")
    def sessions(request: Request):
        return {"sessions": conversation_store(request).list()}

    @app.post("/api/sessions", status_code=201)
    def new_session(request: Request):
        return conversation_store(request).create()

    @app.delete("/api/sessions/{sid}", status_code=204)
    def delete_session(sid: str, request: Request):
        try:
            conversation_store(request).delete(sid)
        except KeyError:
            raise HTTPException(404, "会话不存在。") from None
        except RequestConflict as error:
            raise HTTPException(409, str(error)) from None

    @app.get("/api/sessions/{sid}")
    def session(sid: str, request: Request):
        try:
            return conversation_store(request).get(sid)
        except KeyError:
            raise HTTPException(404, "会话不存在。") from None

    @app.post("/api/sessions/{sid}/messages")
    async def ask(sid: str, body: AskRequest, request: Request):
        store = conversation_store(request)
        rag = request.state.runtime.rag
        question = body.question.strip()
        if not question:
            raise HTTPException(422, "请先输入问题。")
        if trial and len(question) > QUESTION_LIMIT:
            raise HTTPException(422, f"试用提问最多 {QUESTION_LIMIT} 字。")
        request_id = str(body.request_id)
        try:
            cached = store.reserve(sid, request_id, question)
        except KeyError:
            raise HTTPException(404, "会话不存在。") from None
        except RequestConflict as error:
            raise HTTPException(409, str(error)) from None
        if cached is not None:
            return {"request_id": request_id, "result": cached, "replayed": True}
        token = trace_request_id.set(request_id)
        try:
            previous = [message for message in store.get(sid)["messages"] if message["id"] != request_id]
            if trial:
                result = await run_in_threadpool(trial.answer, rag, sid, request_id, question, previous)
            else:
                if production_slots and not production_slots.acquire(blocking=False):
                    detail = "当前提问较多，请稍后再试。"
                    store.finish(request_id, error=detail)
                    raise HTTPException(429, detail)
                try:
                    result = await run_in_threadpool(budgeted_answer, generation_budget, request_id, rag, question, previous)
                finally:
                    if production_slots:
                        production_slots.release()
            if result.get("failure"):
                detail = result.get("failure_message") or "这次没能生成可靠回答，请稍后重新提问。"
                safe_result = build_display_response(failure=result["failure"])
                for field in ("answer_mode", "answer_origin", "model", "schema_version", "usage", "latency_ms",
                              "generation_state", "evidence_status", "retrieved_references", "reference_citations"):
                    if field in result:
                        safe_result[field] = result[field]
                safe_result["failure_message"] = detail
                store.finish(request_id, result=safe_result, error=detail)
                status = {"provider_http_429": 429, "timeout": 504}.get(result["failure"].get("kind"), 502)
                return JSONResponse({"detail": detail, "result": safe_result}, status_code=status)
            store.finish(request_id, result)
            return {"request_id": request_id, "result": result, "replayed": False}
        except HTTPException:
            raise
        except BudgetExceeded as error:
            store.finish(request_id,error=str(error))
            raise HTTPException(429,str(error)) from None
        except (sqlite3.Error, StorageError):
            try:
                store.finish(request_id, error="会话存储暂不可用，本次结果未能确认，请恢复后刷新记录。")
            except (sqlite3.Error, StorageError):
                pass
            raise
        except TrialLimit as error:
            trial.ledger.note_rejection(error.status)
            store.finish(request_id, error=error.detail)
            raise HTTPException(error.status, error.detail) from None
        except RetrievalFailure as error:
            store.finish(request_id, error=str(error))
            raise HTTPException(503, str(error)) from None
        except Exception:
            # Provider exceptions can contain request details. Never expose or log them.
            message = "检索或模型服务暂不可用。请检查本机 Milvus、网络和 API 配置；本次不会自动重试。"
            store.finish(request_id, error=message)
            raise HTTPException(503, message) from None
        finally:
            trace_request_id.reset(token)

    from .operations import install_operations
    install_operations(app,root,store,service,output,enabled=trial is None,
                       budget=generation_budget,concurrency=CONCURRENT_QUESTIONS)
    dist = root / "frontend/dist"
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    if (dist / "brand").is_dir():
        app.mount("/brand", StaticFiles(directory=dist / "brand"), name="brand")

    @app.get("/{path:path}", include_in_schema=False)
    def website(path: str):
        if path.startswith(("api/", "assets/", "brand/", "outputs/", "data/", "knowledge_base/", ".")):
            raise HTTPException(404, "页面不存在。")
        entry = dist / "index.html"
        if not entry.is_file():
            raise HTTPException(503, "请先在 frontend 目录运行 npm run build。")
        return FileResponse(entry)

    return app


if __name__ == "__main__":
    import uvicorn

    app = create_app(corpus=active_web_corpus(ROOT), follow_active=True)
    app.state.store.recover_interrupted()
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="info", proxy_headers=False)
