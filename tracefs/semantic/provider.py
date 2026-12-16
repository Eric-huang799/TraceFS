"""Local providers are optional. The core accepts a deterministic offline test double."""
from dataclasses import dataclass
from typing import Protocol, Sequence


@dataclass(frozen=True)
class ModelKey:
    model_id: str
    revision: str
    preprocessing: str
    dimension: int

    def __post_init__(self):
        if self.dimension <= 0 or not all(x.strip() for x in (self.model_id,self.revision,self.preprocessing)):
            raise ValueError("模型标识、版本、预处理和维度不能为空")


class EmbeddingProvider(Protocol):
    key: ModelKey
    def encode_text(self, text:str) -> Sequence[float]: ...
    def encode_image(self, data:bytes) -> tuple[str,Sequence[float]]: ...


class SemanticUnavailable(ValueError):
    pass
