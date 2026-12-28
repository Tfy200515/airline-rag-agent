"""RAG retrieval tool: search uploaded knowledge-base chunks by vector similarity."""

import logging

from langchain_core.tools import tool

from app.agents.context import get_current_user_id
from app.db.session import get_db_context
from app.repositories import document_chunk as chunk_repo
from app.services import embedding as embedding_service

logger = logging.getLogger(__name__)


@tool
async def search_documents(query: str) -> dict[str, object]:
    """Search documents and data the user uploaded to the workspace.

    Use this when the question depends on specific uploaded documents,
    policies, manuals, or records rather than general knowledge. Returns the
    most relevant text chunks and their source file name.

    Args:
        query: The question or keywords to search for.
    """
    user_id = get_current_user_id()
    if user_id is None:
        logger.warning("search_documents called without user context; refusing to search")
        return {"results": [], "message": "No user context; document search skipped."}

    try:
        query_embedding = await embedding_service.embed_query(query)
        async with get_db_context() as db:
            results = await chunk_repo.search_similar(
                db,
                query_embedding=query_embedding,
                user_id=user_id,
                top_k=5,
            )
    except Exception as e:  # noqa: BLE001 - tool must not crash the agent loop
        logger.warning("search_documents failed: %s", e)
        return {"results": [], "message": f"Search failed: {e}"}

    if not results:
        return {"results": [], "message": "No relevant documents found."}

    return {"results": results}
