"""Import every model module so Alembic autogenerate and tests see the full metadata."""

from app.db.base import Base
from app.modules.agents import models as agent_models
from app.modules.audit import models as audit_models
from app.modules.conversations import models as conversation_models
from app.modules.documents import models as document_models
from app.modules.gateway import models as gateway_models
from app.modules.tenants import models as tenant_models

__all__ = [
    "Base",
    "agent_models",
    "audit_models",
    "conversation_models",
    "document_models",
    "gateway_models",
    "tenant_models",
]
