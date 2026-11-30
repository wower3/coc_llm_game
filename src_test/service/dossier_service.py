"""One locked, bounded read snapshot, never notes-as-facts or delivery ACKs."""
from src_test.domain.game.dossier import CurrentScene, DossierView, HeldItem, InventoryPage
from src_test.domain.game.memory import KnowledgePage, MemoryConflict
from src_test.domain.game.room_state import ItemState
from src_test.domain.game.storage import VersionConflict
from .knowledge_projection import projection_for, public_information
from .memory_service import MemoryReader
from .room_state_service import RoomStateEditor
from .runtime_history import rebuild_history
from .session_service import SessionService


class DossierService:
    def __init__(self, work_factory, *, max_records=4000):
        if type(max_records) is not int or not 1 <= max_records <= 20000:
            raise ValueError("invalid dossier read budget")
        self.work_factory, self.max_records = work_factory, max_records

    def _rows(self, work, room):
        history, states, cursor = [], [], 0
        while True:
            rows = work.events.list(room, after_sequence=cursor, limit=1000)
            history.extend(rows)
            if len(history) > self.max_records:
                raise MemoryConflict("dossier read budget exceeded")
            if len(rows) < 1000: break
            cursor = rows[-1].sequence
        for namespace in ("character", "inventory", "knowledge"):
            cursor = ""
            while True:
                rows = work.states.list(room, namespace, after_entity_id=cursor, limit=1000)
                states.extend(rows)
                if len(history) + len(states) > self.max_records:
                    raise MemoryConflict("dossier read budget exceeded")
                if len(rows) < 1000: break
                cursor = rows[-1].entity_id
        return tuple(history), tuple(states)

    @staticmethod
    def _page(items, cursor, limit, key):
        # Both missing and invisible cursor IDs have the same public conflict.
        if cursor and not any(key(item) == cursor for item in items):
            raise VersionConflict("visible dossier cursor changed")
        selected = [item for item in items if key(item) > cursor][:limit+1]
        return tuple(selected[:limit]), key(selected[limit-1]) if len(selected) > limit else None

    def get(self, actor, session_id, character_id, *, inventory_after="", knowledge_after="",
            expected_state_version=None, limit=6):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("invalid dossier page size")
        for cursor in (inventory_after, knowledge_after):
            if not isinstance(cursor, str) or len(cursor) > 128:
                raise ValueError("invalid dossier cursor")
        if (inventory_after or knowledge_after) and expected_state_version is None:
            raise ValueError("dossier pagination requires a snapshot version")
        if expected_state_version is not None and (type(expected_state_version) is not int or expected_state_version < 0):
            raise ValueError("invalid dossier version")
        with self.work_factory() as work:
            SessionService.require_actor(work, actor, session_id, character_id)
            session = work.sessions.lock(session_id)
            if expected_state_version is not None and expected_state_version != session.state_version:
                raise VersionConflict("dossier snapshot changed")
            character = RoomStateEditor(work, session_id, session.state_version).character(character_id)
            history, states = self._rows(work, session_id)
            reader = MemoryReader(work, session)
            location = character.value.current.location_id
            scene = None
            if location is not None:
                entity = next((item for item in reader.definition.entities
                               if item.id == location and item.kind == "location"), None)
                # The current confirmed location only; never send the scenario's map or GM guidance.
                scene = CurrentScene(location_id=location, name=entity.name if entity else "未命名场景")
            rebuild_history(reader, history, state_version=session.state_version)
            grants = projection_for(reader, history, states, state_version=session.state_version)
            known = [public_information(grant) for grant in grants if character_id in grant.value.character_ids]
            held = []
            for row in states:
                if row.session_id != session_id:
                    raise MemoryConflict("dossier state scope changed")
                if row.namespace != "inventory": continue
                item = ItemState.model_validate(row.payload)
                if item.holder.kind == "character" and item.holder.id == character_id:
                    held.append(HeldItem(item_id=row.entity_id, record_version=row.version,
                        name=item.name, quantity=item.quantity))
            held.sort(key=lambda item: item.item_id)
            items, next_item = self._page(held, inventory_after, limit, lambda item: item.item_id)
            notes, next_note = self._page(known, knowledge_after, limit, lambda item: item.knowledge_id)
            return DossierView(session_id=session_id, character_id=character_id,
                state_version=session.state_version, record_version=character.version,
                sheet=character.value.current.sheet.model_copy(deep=True),
                current_scene=scene,
                inventory=InventoryPage(items=items, next_cursor=next_item),
                knowledge=KnowledgePage(session_id=session_id, character_id=character_id,
                    state_version=session.state_version, items=notes, next_cursor=next_note))
