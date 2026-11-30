"""Source-bound connections; their narrative conditions are read by agents."""
from typing import Annotated, Literal
from pydantic import Field, model_validator
from .contracts import Contract, DefinitionID, Text
from src_test.domain.scenario.preparation import Digest


class SceneConnection(Contract):
    origin: DefinitionID
    destination: DefinitionID
    condition: Annotated[Text, Field(max_length=700)]
    source_refs: Annotated[tuple[DefinitionID, ...], Field(min_length=1, max_length=12)]


class SceneConnections(Contract):
    schema_version: Literal["scene-connections-1"] = "scene-connections-1"
    bundle_hash: Digest
    connections: Annotated[tuple[SceneConnection, ...], Field(max_length=1000)]

    @model_validator(mode="after")
    def unique_edges(self):
        pairs=[(edge.origin,edge.destination) for edge in self.connections]
        if len(set(pairs)) != len(pairs) or any(a==b for a,b in pairs):
            raise ValueError("scene connections must be unique directed edges without self loops")
        return self
