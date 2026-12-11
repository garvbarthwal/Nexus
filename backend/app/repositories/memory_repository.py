import re
from uuid import UUID

from sqlalchemy import delete, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from app.db.base import utcnow
from app.models import Conversation, MemoryEdge, MemoryNode, Message, User
from app.schemas.memory import MemoryEdgeResponse, MemoryFact, MemoryGraphResponse, MemoryNodeResponse

SINGLE_VALUE_RELATIONS = {"name", "lives_in", "studies_at", "works_at"}


class MemoryRepository:
    def __init__(self, session: Session):
        self.session = session
        self.subject = aliased(MemoryNode)
        self.object = aliased(MemoryNode)

    def _query(self, user_id: UUID):
        return (select(MemoryEdge, self.subject.label, self.object.label)
                .join(self.subject, (self.subject.id == MemoryEdge.subject_id) & (self.subject.user_id == user_id))
                .join(self.object, (self.object.id == MemoryEdge.object_id) & (self.object.user_id == user_id))
                .where(MemoryEdge.user_id == user_id, MemoryEdge.active.is_(True)))

    @staticmethod
    def _view(row) -> MemoryEdgeResponse:
        edge, subject, object_label = row
        return MemoryEdgeResponse(id=edge.id, subject_id=edge.subject_id, subject=subject,
                                  relation=edge.relation, object_id=edge.object_id, object=object_label,
                                  source_message_id=edge.source_message_id, evidence=edge.evidence,
                                  updated_at=edge.updated_at)

    def count(self, user_id: UUID) -> int:
        return self.session.scalar(select(func.count()).select_from(MemoryEdge).where(
            MemoryEdge.user_id == user_id, MemoryEdge.active.is_(True))) or 0

    def graph(self, user_id: UUID, limit: int, offset: int) -> MemoryGraphResponse:
        rows = self.session.execute(self._query(user_id).order_by(MemoryEdge.updated_at.desc(), MemoryEdge.id)
                                    .limit(limit).offset(offset)).all()
        edges = [self._view(row) for row in rows]
        nodes = {}
        for edge in edges:
            nodes[edge.subject_id] = MemoryNodeResponse(id=edge.subject_id, label=edge.subject)
            nodes[edge.object_id] = MemoryNodeResponse(id=edge.object_id, label=edge.object)
        return MemoryGraphResponse(nodes=list(nodes.values()), edges=edges, total=self.count(user_id), limit=limit, offset=offset)

    def context(self, user_id: UUID, query: str, limit: int) -> list[MemoryEdgeResponse]:
        base = self._query(user_id)
        core = self.session.execute(base.where(self.subject.key == "self", MemoryEdge.relation.in_(SINGLE_VALUE_RELATIONS))
                                    .order_by(MemoryEdge.updated_at.desc()).limit(min(4, limit))).all()
        # Full-text lookup uses PostgreSQL's GIN index; terms contain only letters/digits.
        terms = list(dict.fromkeys(re.findall(r"[^\W_]+", query.casefold(), re.UNICODE)))[:12]
        matches = []
        if terms:
            tsquery = func.to_tsquery("simple", " | ".join(terms))
            vector = func.to_tsvector(literal_column("'simple'"), MemoryEdge.search_text)
            matches = self.session.execute(base.where(vector.op("@@")(tsquery))
                .order_by(func.ts_rank(vector, tsquery).desc(), MemoryEdge.updated_at.desc()).limit(limit)).all()
        selected = {row[0].id: row for row in [*core, *matches]}
        # Traverse one adjacent edge from matched entities; exclude the universal user hub.
        seed_ids = {node for row in matches[:6] for node in (row[0].subject_id, row[0].object_id)}
        root = self.session.scalar(select(MemoryNode.id).where(MemoryNode.user_id == user_id, MemoryNode.key == "self"))
        seed_ids.discard(root)
        if seed_ids and len(selected) < limit:
            neighbors = self.session.execute(base.where(
                or_(MemoryEdge.subject_id.in_(seed_ids), MemoryEdge.object_id.in_(seed_ids)),
                MemoryEdge.id.not_in(list(selected)),
            ).order_by(MemoryEdge.updated_at.desc()).limit(limit - len(selected))).all()
            selected.update({row[0].id: row for row in neighbors})
        if len(selected) < limit:
            recent = self.session.execute(base.where(MemoryEdge.id.not_in(list(selected)))
                .order_by(MemoryEdge.updated_at.desc(), MemoryEdge.id).limit(limit - len(selected))).all()
            selected.update({row[0].id: row for row in recent})
        return [self._view(row) for row in list(selected.values())[:limit]]

    def _node(self, user_id: UUID, label: str, *, is_subject: bool = False) -> MemoryNode:
        label = " ".join(label.split())
        is_self = is_subject and label.casefold() in {"user", "you", "self", "i", "me"}
        key = "self" if is_self else "entity:" + label.casefold()
        self.session.execute(insert(MemoryNode).values(user_id=user_id, key=key, label="You" if is_self else label)
                             .on_conflict_do_nothing(constraint="uq_memory_nodes_user_key"))
        return self.session.scalars(select(MemoryNode).where(MemoryNode.user_id == user_id, MemoryNode.key == key)).one()

    def apply(self, user_id: UUID, facts: list[MemoryFact], allowed_sources: set[UUID]) -> int:
        validated = []
        user = self.session.get(User, user_id)
        for fact in facts:
            if fact.source_message_id not in allowed_sources:
                continue
            source = self.session.scalar(select(Message).join(Conversation).where(
                Message.id == fact.source_message_id, Conversation.user_id == user_id, Message.role == "user"))
            if source is None:
                continue
            body = source.content or source.caption or ""
            if body.lstrip().startswith("/") or fact.evidence not in body:
                continue
            if (any(key.startswith("forward_") for key in source.message_metadata)
                    or source.message_metadata.get("kind") == "registration_input"
                    or source.content_type != "text"):
                continue
            is_name = fact.relation == "name" and fact.subject.casefold() in {"user", "you", "self", "i", "me"}
            if is_name and user and user.profile_name_updated_at and (source.created_at, source.telegram_message_id or 0) <= (user.profile_name_updated_at, user.profile_name_message_id or 0):
                continue
            validated.append((source, fact))
        applied = 0
        for source, fact in sorted(validated, key=lambda pair: (pair[0].created_at, pair[0].telegram_message_id or 0)):
            applied += self._apply_fact(user_id, source, fact)
        return applied

    def clear_name(self, user_id: UUID) -> None:
        rows = self.session.execute(self._query(user_id).where(self.subject.key == "self", MemoryEdge.relation == "name")).all()
        for edge, _, _ in rows:
            edge.active = False

    def current_name(self, user_id: UUID) -> tuple[str, Message] | None:
        row = self.session.execute(self._query(user_id).where(self.subject.key == "self", MemoryEdge.relation == "name")
                                   .order_by(MemoryEdge.updated_at.desc()).limit(1)).first()
        if row is None:
            return None
        source = self.session.get(Message, row[0].source_message_id)
        return row[2], source

    def _apply_fact(self, user_id: UUID, source: Message, fact: MemoryFact) -> int:
        subject = self._node(user_id, fact.subject, is_subject=True)
        target = self._node(user_id, fact.object)
        opposite = {"likes": "dislikes", "dislikes": "likes"}.get(fact.relation)
        statement = select(MemoryEdge, Message).join(Message, Message.id == MemoryEdge.source_message_id).where(
            MemoryEdge.user_id == user_id, MemoryEdge.subject_id == subject.id)
        if fact.relation in SINGLE_VALUE_RELATIONS:
            statement = statement.where(MemoryEdge.relation == fact.relation)
        else:
            statement = statement.where(MemoryEdge.object_id == target.id, MemoryEdge.relation.in_([fact.relation, opposite or fact.relation]))
        previous = self.session.execute(statement).all()
        order = (source.created_at, source.telegram_message_id or 0)
        if any((message.created_at, message.telegram_message_id or 0) > order for _, message in previous):
            return 0
        existing = next((edge for edge, _ in previous if edge.object_id == target.id and edge.relation == fact.relation), None)
        if existing and existing.source_message_id == source.id:
            return 0
        for edge, _ in previous:
            edge.active = False
        if existing is None:
            existing = MemoryEdge(user_id=user_id, subject_id=subject.id, object_id=target.id, relation=fact.relation)
            self.session.add(existing)
        existing.source_message_id = source.id
        existing.evidence = fact.evidence
        existing.search_text = f"{subject.label} {fact.relation.replace('_', ' ')} {target.label}"
        existing.active = True
        existing.updated_at = utcnow()
        self.session.flush()
        return 1

    def clear(self, user_id: UUID) -> None:
        self.session.execute(delete(MemoryNode).where(MemoryNode.user_id == user_id))
