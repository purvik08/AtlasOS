"""RAG subsystem routes for Atlas OS API (hardened N-01, N-02, N-05)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from atlas.api.auth import require_admin_access, require_auth
from atlas.rag.service import RAGService
from atlas.runtime.application import AtlasApplication

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/rag", tags=["rag"])

_ALLOWED_UPLOAD_EXTENSIONS = frozenset({".txt", ".md", ".json", ".csv", ".yaml", ".yml", ".log"})
_MAX_INGEST_FILE_BYTES = 5 * 1024 * 1024


class RAGIngestRequest(BaseModel):
    """Request to ingest an uploaded file (inside data/uploads) or raw text."""

    file_path: str | None = None
    text: str | None = None
    title: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RAGQueryRequest(BaseModel):
    """Semantic query request for RAG retrieval."""

    query: str
    top_k: int = Field(default=3, ge=1, le=20)
    threshold: float = Field(default=0.0, ge=0.0, le=1.0)


def get_app(request: Request) -> AtlasApplication:
    return request.app.state.atlas_app


def get_rag_service(app: AtlasApplication = Depends(get_app)) -> RAGService:
    if "rag_service" in app.container:
        return app.container.resolve("rag_service")
    rag_svc = RAGService(data_dir=getattr(app.config, "data_dir", "./data"))
    app.container.register_instance("rag_service", rag_svc)
    return rag_svc


def _validate_upload_path(raw_path: str, app: AtlasApplication) -> Path:
    """Restrict RAG file_path ingestion to {data_dir}/uploads only (N-02)."""
    data_dir = Path(getattr(getattr(app, "config", None), "data_dir", "./data"))
    uploads_root = (data_dir / "uploads").resolve()
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = (uploads_root / candidate).resolve()
    else:
        candidate = candidate.resolve()

    if not candidate.is_relative_to(uploads_root):
        raise HTTPException(
            status_code=403,
            detail="file_path must reside inside the allowed uploads directory",
        )
    if candidate.is_symlink():
        raise HTTPException(status_code=403, detail="Symlinks are not permitted for ingestion")
    if candidate.suffix.lower() not in _ALLOWED_UPLOAD_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported file extension: {candidate.suffix}")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Uploaded file not found")
    if candidate.stat().st_size > _MAX_INGEST_FILE_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds maximum ingestion size")
    return candidate


@router.post("/ingest")
async def ingest_document(
    request: RAGIngestRequest,
    _auth: Any = Depends(require_auth),
    app: AtlasApplication = Depends(get_app),
    rag_svc: RAGService = Depends(get_rag_service),
) -> dict[str, Any]:
    """Ingest a validated upload file or text snippet into the RAG knowledge base."""
    if request.file_path:
        safe_path = _validate_upload_path(request.file_path, app)
        res = rag_svc.ingest_file(
            file_path=str(safe_path),
            title=request.title,
            metadata=request.metadata,
        )
    elif request.text:
        res = rag_svc.ingest_text(
            text=request.text,
            title=request.title or "Text Snippet",
            metadata=request.metadata,
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="Either 'file_path' or 'text' must be provided for ingestion.",
        )

    if not res.success:
        raise HTTPException(status_code=400, detail=res.error or "Ingestion failed.")

    return res.to_dict()


@router.post("/query")
async def query_knowledge(
    request: RAGQueryRequest,
    _auth: Any = Depends(require_auth),
    rag_svc: RAGService = Depends(get_rag_service),
) -> dict[str, Any]:
    """Search knowledge chunks by query and return formatted citations."""
    results = rag_svc.search(
        query=request.query,
        top_k=request.top_k,
        threshold=request.threshold,
    )
    context_text = rag_svc.build_rag_context(
        query=request.query,
        top_k=request.top_k,
        threshold=request.threshold,
    )
    return {
        "query": request.query,
        "results_count": len(results),
        "results": [r.to_dict() for r in results],
        "context": context_text,
    }


@router.get("/documents")
async def list_documents(
    _auth: Any = Depends(require_auth),
    rag_svc: RAGService = Depends(get_rag_service),
) -> dict[str, Any]:
    """List all indexed documents in the RAG knowledge base."""
    docs = rag_svc.list_documents()
    return {
        "count": len(docs),
        "documents": [d.to_dict() for d in docs],
    }


@router.get("/documents/{doc_id}")
async def get_document_details(
    doc_id: str,
    _auth: Any = Depends(require_auth),
    rag_svc: RAGService = Depends(get_rag_service),
) -> dict[str, Any]:
    """Get metadata for a specific indexed document."""
    doc = rag_svc.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
    return doc.to_dict()


@router.delete("/documents/{doc_id}")
async def delete_document(
    doc_id: str,
    _admin: Any = Depends(require_admin_access),
    rag_svc: RAGService = Depends(get_rag_service),
) -> dict[str, Any]:
    """Remove a document and its embeddings from the RAG knowledge base (admin only)."""
    ok = rag_svc.delete_document(doc_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
    return {"success": True, "doc_id": doc_id, "message": "Document deleted."}


@router.post("/clear")
async def clear_rag_index(
    _admin: Any = Depends(require_admin_access),
    rag_svc: RAGService = Depends(get_rag_service),
) -> dict[str, Any]:
    """Clear all indexed documents and embeddings (admin only)."""
    rag_svc.clear()
    return {"success": True, "message": "RAG knowledge base cleared."}
